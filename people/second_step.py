"""The second step of signing in: a code from an authenticator app.

Holders of a tag in core.tags.NEEDS_SECOND_STEP enter one at each sign-in. Until they have,
people.middleware lets them reach only the pages for it, and core leaves those tags out of
what counts. Someone with no app yet sets one up, and it is saved only once a code from it
is right.

Importing this also sets who may make, change or remove an app, whoever calls save, so
people.apps imports it as the program starts.

The secret that the app and we share is kept encrypted with a key of its own, not the
database's. No secret or code is put in a message here, and `sensitive_variables` keeps them
out of error reports.
"""

import json
import re
from dataclasses import dataclass, field

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from django.contrib.auth import HASH_SESSION_KEY
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from bunnyarchives.keys import BadKey, get_key
from core.save import Actor, Create, Delete, Purge, Refusal, Restore, Update, after_save, save
from core.tags import NEEDS_SECOND_STEP
from people import failures
from people.models import Authenticator, Person, UsedCode
from people.sign_in import (
    WAITING_SECRET,
    Locked,
    end_sign_ins,
    note_code_entered,
    sign_in_stands,
    visitor,
)

_ISSUER = "bunnyarchives"  # what the app files the account under
_STEP_SECONDS = 30  # how long the app shows one code
# How long a used code is remembered. Far longer than any code is accepted, as the clock can
# move on between two looks at it, or be put back.
_STEPS_KEPT = 24 * 60 * 60 // _STEP_SECONDS

_ALREADY = (
    "An authenticator app is already set up for this account. Only someone with root can "
    "reset it."
)
_SIGNED_OUT = "You have been signed out meanwhile, so nothing was saved."
_NOT_YOURS = "Only the owner of an account can set up its authenticator app."
_NOT_ROOT = "An authenticator app is changed or removed only by resetting it from root mode."


class CodeUsed(Exception):
    """The code is a right one, but it has been used already."""


@dataclass(frozen=True)
class SetupSecret:
    """A secret for an app to hold, which is not saved yet."""

    secret: str = field(repr=False)  # to type into the app by hand
    qr_svg: str = field(repr=False)  # the same, to scan
    sealed: str = field(repr=False)  # encrypted, to hold until a code from the app is right
    new: bool  # not one this sign-in has been shown before


def code_is_due(request) -> bool:
    """Whether whoever sent this has a code to enter before they can do anything else.

    It goes by the tags they hold now, so a newly given one counts from the next page.
    """
    return bool(request.viewer.held & NEEDS_SECOND_STEP) and not request.entered_code


def _confirmed(person_id):
    """The app of this account, if it has one. A reset leaves an empty record, which isn't."""
    return Authenticator.objects.filter(
        person_id=person_id, confirmed_at__isnull=False
    ).exclude(secret="")


def has_authenticator(person_id) -> bool:
    return _confirmed(person_id).exists()


def account_name(person) -> str:
    """What an app files this account under, beside the site's name."""
    return person.email or person.name


def _refuse_a_second_app(ops):
    """Before anything is written, or the database would answer with an error of its own."""
    given = set()  # the accounts that these operations give an app
    for op in ops:
        if op.record.kind != "authenticator":
            continue
        if isinstance(op, Create):
            app = op.record
        elif isinstance(op, Restore):
            app = Authenticator.all_objects.filter(pk=op.record.pk).first()
        else:
            continue
        if app and app.secret:  # one that a reset has emptied gets in nobody's way
            others = Authenticator.objects.filter(person_id=app.person_id).exclude(pk=app.pk)
            if app.person_id in given or others.exclude(secret="").exists():
                raise Refusal(_ALREADY)
            given.add(app.person_id)


@after_save("authenticator", before=_refuse_a_second_app)
def _check_who(ops, by, stood):
    """Who may make, change or remove an app, however the change is made.

    Only the operations are looked at: deleting or restoring an account carries its app
    along with it, and that is for whoever may do that to the account.

    Changing one is for the program alone, and reset doesn't need to.
    """
    program = by.person_id is None
    for op in ops:
        if op.record.kind != "authenticator":
            continue
        if isinstance(op, Create):
            # Not even from root mode: whoever makes one for another account can get into it.
            if not (program or by.person_id == op.record.person_id):
                raise Refusal(_NOT_YOURS)
        elif isinstance(op, Update):
            # Nor this: it would put a secret of the changer's choosing on the account.
            if not program:
                raise Refusal(_NOT_ROOT)
        elif not (program or by.root_mode):
            raise Refusal(_NOT_ROOT)


def _refuse_if_set_up(person_id):
    if has_authenticator(person_id):
        raise Refusal(_ALREADY)


@sensitive_variables()
def _fernet() -> Fernet:
    return Fernet(get_key("authenticator"))


@sensitive_variables()
def _encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


@sensitive_variables()
def _shown(person, secret: str, *, new: bool) -> SetupSecret:
    """`secret` in the forms needed to get it into an app."""
    address = pyotp.TOTP(secret).provisioning_uri(
        name=account_name(person), issuer_name=_ISSUER
    )
    # Black on white with a margin, whatever the page's colours, or a phone may not read it.
    picture = segno.make_qr(address, error="m").svg_inline(
        dark="#000", light="#fff", border=4, omitsize=True
    )
    sealed = _encrypt(json.dumps([str(person.pk), secret]))
    return SetupSecret(secret, picture, sealed, new)


@sensitive_variables()
def start_setup(person) -> SetupSecret:
    """A new secret for `person` to put in an app. Nothing is saved.

    Raises Refusal if they have an app already.
    """
    _refuse_if_set_up(person.pk)
    return _shown(person, pyotp.random_base32(), new=True)


@sensitive_variables()
def _waiting(request) -> str | None:
    """The secret this sign-in is setting up, if it has one."""
    sealed = request.session.get(WAITING_SECRET)
    if sealed is None:
        return None
    try:
        person_id, secret = json.loads(_fernet().decrypt(sealed))
    except InvalidToken:  # the key has been changed since
        return None
    return secret if person_id == str(request.user.pk) else None


@sensitive_variables()
def setup_for(request) -> SetupSecret:
    """What to show on the set-up page: the secret this sign-in is setting up, or a new one.

    So that reloading, or a wrong code, leaves an app that has scanned it still right.
    Raises Refusal if they have an app already.
    """
    _refuse_if_set_up(request.user.pk)
    if secret := _waiting(request):
        return _shown(request.user, secret, new=False)
    setup = start_setup(request.user)
    request.session[WAITING_SECRET] = setup.sealed
    return setup


@sensitive_variables()
def _matching_steps(secret: str, code: str) -> list[int]:
    """The half-minutes, of the one now and one either side, for which this is the code."""
    code = code.replace(" ", "")  # apps show it as "123 456"
    if not re.fullmatch("[0-9]{6}", code):
        return []
    now = _current_step()
    app = pyotp.TOTP(secret)
    return [
        step
        for step in (now - 1, now, now + 1)
        if constant_time_compare(app.generate_otp(step), code)
    ]


def _now() -> float:
    """The time that codes go by, in seconds since 1970."""
    return timezone.now().timestamp()


def _current_step() -> int:
    """The half-minute it is now, counted from 1970."""
    return int(_now()) // _STEP_SECONDS


@sensitive_variables()
def _use_up(person_id, steps: list[int]) -> bool:
    """Note the half-minutes of a right code. False if there are none.

    Raises CodeUsed if one of them is noted already.
    """
    if not steps:
        return False
    try:
        with transaction.atomic():
            old = _current_step() - _STEPS_KEPT
            UsedCode.objects.filter(person_id=person_id, step__lt=old).delete()
            for step in steps:
                UsedCode.objects.create(person_id=person_id, step=step)
    except IntegrityError:
        raise CodeUsed from None
    return True


def forget_old_codes(now) -> int:
    """Clear the notes of codes used too long ago to be accepted again. Returns how many.

    It goes by the clock codes go by, whatever `now` is, as _use_up does. And by the newest
    code used where that is earlier, so that a clock set ahead while this runs doesn't clear
    a code that could be used again once the clock is put right.
    """
    newest = UsedCode.objects.aggregate(Max("step"))["step__max"]
    if newest is None:
        return 0
    old = min(_current_step(), newest) - _STEPS_KEPT
    return UsedCode.objects.filter(step__lt=old).delete()[0]


@sensitive_variables()
def check_code(person, code: str) -> bool:
    """Whether this is a code of `person`'s app that hasn't been used. It is used up if so.

    This takes no account of the lock: to check what someone typed, use enter_code.
    """
    try:
        return _use_code(person, code)
    except CodeUsed:
        return False


@sensitive_variables()
def _use_code(person, code: str) -> bool:
    """As check_code, but raises CodeUsed for a right code that has been used."""
    # Takes the database's write lock as it starts, so the app read here is still theirs
    # when the code is used up.
    with transaction.atomic():
        sealed = _confirmed(person.pk).values_list("secret", flat=True).first()
        if sealed is None:
            return False
        try:
            secret = _fernet().decrypt(sealed).decode()
        except InvalidToken:
            raise BadKey("The 'authenticator' key doesn't open a stored secret.") from None
        return _use_up(person.pk, _matching_steps(secret, code))


@sensitive_variables()
def _counted(request, check) -> bool:
    """What `check()` says of a code, counted towards the locks if it says no.

    A code that was right once, such as one sent twice by a double click, is not counted.
    """
    person = request.user
    counted = failures.count_code_try(person.email, visitor(request), person.pk)
    if counted is None:
        raise Locked
    try:
        right = check()
    except Exception:  # CodeUsed, a refusal, or something broke: not a wrong guess
        for each in counted:
            failures.withdraw(each)
        raise
    if right:
        for each in counted:
            failures.withdraw(each)
    return right


@sensitive_variables()
def enter_code(request, code: str) -> bool:
    """Finish this sign-in if this is a code from their app.

    Raises Locked after too many wrong ones, and CodeUsed for a right one that has been
    used. Call it outside any transaction (see failures.count_try).
    """
    if not _counted(request, lambda: _use_code(request.user, code)):
        return False
    note_code_entered(request)
    return True


@sensitive_variables()
def confirm_setup(request, code: str) -> bool:
    """Save the app this sign-in is setting up, if this is a code from it, and finish it.

    Raises Locked after too many wrong codes, CodeUsed for a right one that has been used,
    and Refusal if there is an app already or the sign-in has ended meanwhile. Call it
    outside any transaction (see failures.count_try).
    """
    _refuse_if_set_up(request.user.pk)
    secret = _waiting(request)
    if secret is None:  # so there is nothing to have guessed at
        return False
    if not _counted(request, lambda: _save_if_right(request, secret, code)):
        return False
    note_code_entered(request)
    return True


@sensitive_variables()
def _save_if_right(request, secret: str, code: str) -> bool:
    # Takes the database's write lock as it starts, so of two confirmations at once, the
    # second sees what the first saved.
    with transaction.atomic():
        # The account as it is now: it may have been reset since this request came in.
        person = Person.objects.filter(pk=request.user.pk).first()
        if not (
            person
            and sign_in_stands(request, person)
            and constant_time_compare(
                request.session.get(HASH_SESSION_KEY, ""), person.get_session_auth_hash()
            )
        ):
            raise Refusal(_SIGNED_OUT)
        _refuse_if_set_up(person.pk)
        if not _use_up(person.pk, _matching_steps(secret, code)):
            return False
        app = Authenticator(person=person, secret=_encrypt(secret), confirmed_at=timezone.now())
        save(Create(app), by=request.viewer.actor())
    return True


def reset(person, by: Actor) -> None:
    """Take away `person`'s authenticator app, and sign them out everywhere.

    For someone who has lost theirs: they set up a new one when they next sign in. The
    secret is emptied, not only marked deleted, so nothing can bring the old codes back.
    Their wrong tries are forgotten, so whoever is being helped isn't still locked out.

    Raises Refusal unless `by` is in root mode or is the program itself.

    Whoever builds a page that calls this: set a new temporary password in the same step, or
    warn. Otherwise someone who took the password earlier can, once the app is reset, set up
    an app of their own and get the tags that need a code.
    """
    if not (by.root_mode or by.person_id is None):
        raise Refusal("Only someone in root mode can reset an authenticator app.")
    with transaction.atomic():
        # Deleted ones too: restoring an account brings back what was deleted along with it.
        apps = Authenticator.all_objects.filter(person_id=person.pk)
        ops = []
        for app in apps.exclude(deleted=True, secret=""):
            ops += [Purge(app, ("secret", "confirmed_at")), Delete(app)]
        if ops:
            save(*ops, by=by)
        # They were the old app's, and could get in the way of the new one's.
        UsedCode.objects.filter(person_id=person.pk).delete()
        failures.clear_account(person.email, person.pk)
        end_sign_ins(person, by)
