"""Signing in: passwords, how long a sign-in lasts, and whether it has entered a code.

No password or hash is put in a message here, and `sensitive_variables` keeps them out of
error reports.
"""

from collections.abc import Callable

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from core.grants import tags_of
from core.save import Actor, Refusal, Update, save
from core.tags import NEEDS_SECOND_STEP
from people import failures, root_mode
from people.hashing import (
    Busy,  # noqa: F401  (part of this module's interface)
    hash_password,
    tidy_password,
    turn,
)
from people.models import MAX_EMAIL_LENGTH, Person, new_stamp, tidy_email
from people.sessions import still_stored

# What a session holds about its sign-in, besides what Django puts there.
_SIGNED_IN_AT = "signed_in_at"
_STAMP = "sign_in_stamp"
_CODE_ENTERED = "code_entered"  # whether this sign-in has entered a code
# The secret of an authenticator app being set up, encrypted. See people/second_step.py.
WAITING_SECRET = "waiting_secret"


_CHANGED_ELSEWHERE = (
    "Your password was changed elsewhere in the meantime, so this change was not made."
)


class Locked(Exception):
    """Too many wrong tries for this account from this address."""


class SignedInPeople(BaseBackend):
    """How Django finds who a session belongs to.

    It checks no passwords, so Django's `authenticate` can't be used to get round the lock.
    """

    def get_user(self, user_id):
        return Person.objects.filter(pk=user_id).first()  # a deleted account is nobody


def visitor(request) -> str:
    """The visitor's internet address, as the server has it."""
    return request.META.get("REMOTE_ADDR", "")


@sensitive_variables()
def try_password(request, email: str, password: str) -> Person | None:
    """The person with this email, if this is their password.

    Raises Locked without looking, after too many wrong tries, and Busy if too many hashes
    are being worked out. This does not sign anyone in: finish_sign_in does. Call it outside
    any transaction (see failures.count_try).
    """
    # An address longer than any account's matches nothing, and isn't worth tidying.
    email = tidy_email(email) if len(email) <= MAX_EMAIL_LENGTH else ""
    # Counted as wrong before it is checked, so tries at the same moment can't get past the
    # lock. A try that turns out not to be wrong takes its count back.
    counted = failures.count_try(email, visitor(request))
    if counted is None:
        raise Locked
    try:
        person = _whose(email, password)
    except Exception:  # Busy, or something broke: nothing was found to be wrong
        failures.withdraw(counted)
        raise
    if person is not None:
        failures.withdraw(counted)
    return person


@sensitive_variables()
def _whose(email: str, password: str) -> Person | None:
    """The person with this tidied email, if this is their password."""
    try:
        password = tidy_password(password)
    except ValueError:
        return None
    person = Person.objects.filter(email=email).first() if email else None
    if person is None:
        with turn():
            make_password(password)  # takes as long as a check, so the time doesn't tell
        return None
    return person if person.check_password(password) else None


@sensitive_variables()
def set_password(
    person: Person,
    raw: str,
    by: Actor,
    must_change: bool = False,
    *,
    verified_hash: str | None = None,
    check: Callable[[], None] | None = None,
) -> None:
    """Give `person` a new password, which ends their sign-ins.

    `must_change` says it is a temporary one, to be changed at the next sign-in. That also
    gives them a new stamp, so their sign-ins end by that as well.

    When someone changes their own, give `verified_hash`: the hash their current password
    was checked against. If another one is stored by now, nothing is changed.

    `check()` is run in the transaction that makes the change, with the database locked, so
    what it finds still holds when the password is written. It may raise Refusal.

    Raises ValueError for an empty or over-long one, Busy, and Refusal if `verified_hash` or
    `check` says it mustn't be done, or a rule does. Whether it is a good enough password is
    for the caller to check.
    """
    hashed = hash_password(raw)  # before the database is locked
    store_password(person, hashed, by, must_change, verified_hash=verified_hash, check=check)


@sensitive_variables()
def store_password(
    person: Person,
    hashed: str,
    by: Actor,
    must_change: bool = False,
    *,
    verified_hash: str | None = None,
    check: Callable[[], None] | None = None,
) -> None:
    """The second half of set_password: store a hash that hash_password made.

    Call set_password, unless the password has to be stored in one transaction with something
    else: the hash is then worked out first, so the database isn't locked while it is.
    """
    try:
        # Takes the database's write lock as it starts, so what is read in here still
        # holds when it is written.
        with transaction.atomic():
            if verified_hash is not None:
                if Person.all_objects.get(pk=person.pk).password != verified_hash:
                    raise Refusal(_CHANGED_ELSEWHERE)
            if check is not None:
                check()
            values = {"password": hashed, "must_change_password": must_change}
            if must_change:
                values["sign_in_stamp"] = new_stamp()
            save(Update(person, values), by=by)
    except Refusal:
        # Whoever has the object is left with it as the database has it.
        person.refresh_from_db(fields=["password", "must_change_password", "sign_in_stamp"])
        raise


def finish_sign_in(request, person: Person) -> None:
    """Sign `person` in on this browser, once their password has passed.

    Those whose tags need it enter a code after this (see people/second_step.py), and only
    then are their wrong tries forgotten: clearing them here would allow endless guesses
    at codes by signing in again.
    """
    # Before login, which may empty the session. It belonged to the sign-in there was.
    root_mode.end(request)
    login(request, person)
    # login keeps what the session holds when the same person signs in again.
    request.session.pop(_CODE_ENTERED, None)
    request.session.pop(WAITING_SECRET, None)
    request.entered_code = False
    request.session[_SIGNED_IN_AT] = timezone.now().timestamp()
    request.session[_STAMP] = person.sign_in_stamp
    if not tags_of(person.pk) & NEEDS_SECOND_STEP:
        failures.clear(person.email, visitor(request))


def note_code_entered(request) -> None:
    """Mark this sign-in as having entered a code, which finishes it.

    Not if another request has ended it or moved it to a new key while the code was checked.
    """
    person = request.user
    with still_stored(request.session) as stored:
        if stored:
            request.session.pop(WAITING_SECRET, None)  # an app that was being set up is now
            request.session.cycle_key()  # it can now do more, so a copy of the old key must not
            request.session[_CODE_ENTERED] = True
            request.entered_code = True
    failures.clear(person.email, visitor(request))


def code_entered(request) -> bool:
    """Whether this sign-in has entered a code. Ask only about a sign-in that still stands."""
    return request.user.is_authenticated and request.session.get(_CODE_ENTERED) is True


def sign_in_stands(request, person: Person | None = None) -> bool:
    """Whether the sign-in of this signed-in request is still good.

    `person` is who to check it against, if not request.user, such as the account as the
    database has it now.
    """
    signed_in_at = request.session.get(_SIGNED_IN_AT)
    stamp = request.session.get(_STAMP)
    if signed_in_at is None or stamp is None:  # not made by finish_sign_in
        return False
    if timezone.now().timestamp() - signed_in_at >= settings.SIGN_IN_LASTS.total_seconds():
        return False
    return constant_time_compare(stamp, (person or request.user).sign_in_stamp)


def end_sign_ins(person: Person, by: Actor) -> None:
    """Sign `person` out everywhere."""
    save(Update(person, {"sign_in_stamp": new_stamp()}), by=by)
