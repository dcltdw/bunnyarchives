"""Signing in: checking and changing passwords.

No password or hash is put in a message here, and `sensitive_variables` keeps them out of
error reports.
"""

import unicodedata

from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from core.save import Actor, Refusal, Update, save
from people import failures
from people.models import Person, tidy_email

MAX_PASSWORD_LENGTH = 200
# No text longer than this can come down to MAX_PASSWORD_LENGTH in the standard form.
_MAX_TYPED_LENGTH = 4 * MAX_PASSWORD_LENGTH


class Locked(Exception):
    """Too many wrong tries for this account from this address."""


class SignedInPeople(BaseBackend):
    """How Django finds who a session belongs to.

    It checks no passwords, so Django's `authenticate` can't be used to get round the lock.
    """

    def get_user(self, user_id):
        return Person.objects.filter(pk=user_id).first()  # a deleted account is nobody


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
    counted = failures.count_try(email, request.META.get("REMOTE_ADDR", ""))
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
