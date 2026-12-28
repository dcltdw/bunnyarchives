"""Signing in: passwords, and how long a sign-in lasts.

No password or hash is put in a message here, and `sensitive_variables` keeps them out of
error reports.
"""

import unicodedata

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from core.save import Actor, Refusal, Update, save
from people import failures
from people.models import Person, new_stamp, tidy_email

MAX_PASSWORD_LENGTH = 200
# No text longer than this can come down to MAX_PASSWORD_LENGTH in the standard form.
_MAX_TYPED_LENGTH = 4 * MAX_PASSWORD_LENGTH

# What a session holds about its sign-in, besides what Django puts there.
_SIGNED_IN_AT = "signed_in_at"
_STAMP = "sign_in_stamp"


class Locked(Exception):
    """Too many wrong tries for this account from this address."""


class SignedInPeople(BaseBackend):
    """How Django finds who a session belongs to.

    It checks no passwords, so Django's `authenticate` can't be used to get round the lock.
    """

    def get_user(self, user_id):
        return Person.objects.filter(pk=user_id).first()  # a deleted account is nobody


def _visitor(request) -> str:
    """The visitor's internet address, as the server has it."""
    return request.META.get("REMOTE_ADDR", "")


@sensitive_variables()
def tidy_password(text: str) -> str:
    """The one form a password is hashed in, so accents match between devices.

    Raises ValueError for one that is too long.
    """
    if len(text) <= _MAX_TYPED_LENGTH:
        text = unicodedata.normalize("NFKC", text)
    if len(text) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"A password can be {MAX_PASSWORD_LENGTH} characters at the most.")
    return text


@sensitive_variables()
def try_password(request, email: str, password: str) -> Person | None:
    """The person with this email, if this is their password.

    Raises Locked without looking, after too many wrong tries. This does not sign anyone in:
    finish_sign_in does. Call it outside any transaction (see failures.count_try).
    """
    email = tidy_email(email)
    # Counted as wrong before it is checked, so tries at the same moment can't get past the
    # lock. A right password takes its count back.
    counted = failures.count_try(email, _visitor(request))
    if counted is None:
        raise Locked
    try:
        password = tidy_password(password)
    except ValueError:
        return None
    person = Person.objects.filter(email=email).first() if email else None
    if person is None:
        make_password(password)  # takes as long as a check, so the time doesn't tell
        return None
    if not person.check_password(password):
        return None
    failures.withdraw(counted)
    return person


@sensitive_variables()
def set_password(person: Person, raw: str, by: Actor, must_change: bool = False) -> None:
    """Give `person` a new password, which ends their sign-ins.

    Raises ValueError for an empty or over-long one, and Refusal if it did not take effect.
    Whether it is a good enough password is for the caller to check.
    """
    if not raw:
        raise ValueError("A password can't be empty.")
    hashed = make_password(tidy_password(raw))  # before the database is locked
    with transaction.atomic():
        done = save(
            Update(person, {"password": hashed, "must_change_password": must_change}), by=by
        )
        if done.superseded:
            raise Refusal(
                "The password was not changed, because a later change is already stored. "
                "Check the clock of the computer it came from, then try again."
            )


def finish_sign_in(request, person: Person) -> None:
    """Sign `person` in on this browser, once every step of signing in has passed."""
    login(request, person)
    request.session[_SIGNED_IN_AT] = timezone.now().timestamp()
    request.session[_STAMP] = person.sign_in_stamp
    failures.clear(person.email, _visitor(request))


def sign_in_stands(request) -> bool:
    """Whether the sign-in of this signed-in request is still good."""
    signed_in_at = request.session.get(_SIGNED_IN_AT)
    stamp = request.session.get(_STAMP)
    if signed_in_at is None or stamp is None:  # not made by finish_sign_in
        return False
    if timezone.now().timestamp() - signed_in_at >= settings.SIGN_IN_LASTS.total_seconds():
        return False
    return constant_time_compare(stamp, request.user.sign_in_stamp)


def end_sign_ins(person: Person, by: Actor) -> None:
    """Sign `person` out everywhere. Raises Refusal if that did not take effect."""
    done = save(Update(person, {"sign_in_stamp": new_stamp()}), by=by)
    if done.superseded:
        raise Refusal(
            "They have not been signed out, because a later change is already stored. Check "
            "the clock of the computer it came from, then try again."
        )
