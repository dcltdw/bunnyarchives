"""Accounts that staff set up for other people, temporary passwords, correcting a mistyped
address, and resetting someone's sign-in (§15).

The first three need AccountManager. The pages ask before doing anything (people/views/people.py),
and it is asked again here, in the transaction that makes the change, as it may have been
taken away while the password was being hashed, when nothing was locked.

Whoever sets a temporary password knows it, so it is a way into that account. So, here and
not only on the page:

* nobody can set one for an account that holds root or TagAdmin, or could get one back,
  except in root mode, or the program itself;
* the same goes for an account that holds MedicalReader, or could get it back, and has no
  authenticator app set up. An app's code stops whoever set the password; with none, they
  could set one up themselves. This is stricter than §15;
* nobody can set one for their own account, which would get round needing the current
  password to change it;
* a deleted account gets none, as it would work once the account was restored.

Resetting a sign-in takes away someone's authenticator app and sets a temporary password in
one step, so that whoever knew the old password can't set up an app of their own. Only root
mode, or the program itself, may, and not for the account of whoever does it.

An account made while the site can send email has to confirm its address before it can be signed
in to (people/confirming.py), whatever is done with its password. Until then its address may be
corrected, by whoever may set it a temporary password: the link goes to the new address, so
this too would be a way into the account.

The password is returned to be shown once. It is stored only as its hash, and must never be
put in a message, a log or the session: `sensitive_variables` keeps it out of error reports.
"""

import secrets
from collections.abc import Callable

from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from core.access import NeedsTags, RootMode, Viewer, declare, may
from core.grants import tags_held_or_waiting, tags_of
from core.merge import Refused, save_or_keep
from core.save import Actor, Create, Refusal, Update, save, versions
from core.tags import NEEDS_SECOND_STEP
from mail import sending
from people import confirming
from people.forms import AccountForm
from people.hashing import hash_password
from people.models import Person
from people.second_step import has_authenticator, reset
from people.sign_in import set_password, store_password

declare("person.create", NeedsTags("AccountManager"), "add an account for someone")
declare(
    "person.set_temporary_password",
    NeedsTags("AccountManager"),
    "set a temporary password for someone",
)
declare("person.reset_sign_in", RootMode(), "reset someone's sign-in")
declare("person.correct_email", NeedsTags("AccountManager"), "correct someone's email address")

# Small letters and digits, without i, l, o, 0 and 1, which look like one another.
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_GROUPS, _GROUP_LENGTH = 4, 4  # about 79 bits
# Holding one of these, only someone in root mode may set a temporary password for them.
_ONLY_ROOT_MAY = frozenset({"root", "TagAdmin"})

# Also what a form sent twice gets, after the first answer and its password were lost, and
# what a deleted account's email gets. Whoever reads it may have no list of people.
_KNOWN = (
    "There is already an account with that email address, so no new one was made. If you "
    "have just added it and don't have its temporary password, another can be set from the "
    "list of people, by an account manager who also has the Staff tag. An account that "
    "isn't in that list has been deleted."
)
_KNOWN_ALREADY = (
    "There is already an account with that email address, so the address was not changed. An "
    "account that isn't in the list of people has been deleted."
)
_CONFIRMED = "Their email address has been confirmed, so it can't be changed here."
_SAME = "That is already their address, so nothing was changed."
_AS_FOR_A_PASSWORD = (
    "An address can be corrected only by someone who may set a temporary password for the "
    "account."
)
_NOT_ANY_MORE = "What you may do has changed since that page was opened, so nothing was done."
_DELETED = "That account has been deleted, so there is nothing to change."
_YOUR_OWN = "This is your own account. To change your password, use Change password."
_ONLY_ROOT = (
    "This person holds root or TagAdmin, so only someone in root mode can set a temporary "
    "password for them."
)
_WAITING = (
    "This person has a Role or tag that has been deleted, which could give them root or "
    "TagAdmin again if it were restored, so only someone in root mode can set a temporary "
    "password for them."
)
_NO_APP = (
    "This person can see medical data and has not set up an authenticator app. Whoever "
    "knows their password could set one up in their place, so only someone in root mode "
    "can set a temporary password for them."
)
_WAITING_NO_APP = (
    "This person has a Role or tag that has been deleted, which could let them see medical "
    "data again if it were restored, and has not set up an authenticator app. So only "
    "someone in root mode can set a temporary password for them."
)
_NO_EMAIL = "This account has no email address, so nobody can sign in to it."
_YOUR_OWN_SIGN_IN = (
    "This is your own account, so you can't reset its sign-in here. Another root holder can, "
    "or someone at the server."
)
_RESET_SINCE = (
    "Their password has been changed since that page was opened, so nothing was done this "
    "time. A temporary password is shown only once: if you pressed the button twice or "
    "reloaded, and don't have it, reset their sign-in again."
)
_CHANGED_SINCE = (
    "The password has been changed since that page was opened, so nothing was done this "
    "time. A temporary password is shown only once: if you pressed the button twice or "
    "reloaded, and don't have it, set another."
)


@sensitive_variables()
def make_temporary_password() -> str:
    """Four groups of four letters and digits, such as can be read out and typed."""
    return "-".join(
        "".join(secrets.choice(_ALPHABET) for _ in range(_GROUP_LENGTH)) for _ in range(_GROUPS)
    )


def _has_account(email: str) -> bool:
    """Whether an account, deleted or not, has this tidied email."""
    return Person.all_objects.filter(email=email).exists()


def _ask_again(by: Actor, action: str) -> None:
    """Refuse unless `by` may still do `action`, going by the tags they have now.

    Call it in the transaction that makes the change. The program itself may.
    """
    if by.person_id is None:
        return
    held = tags_of(by.person_id)
    # A change made in root mode takes root still being theirs, whatever else they hold.
    if by.root_mode and "root" not in held:
        raise Refusal(_NOT_ANY_MORE)
    viewer = Viewer(by.person_id, held, held - NEEDS_SECOND_STEP, by.root_mode)
    if not may(viewer, action).allowed:
        raise Refusal(_NOT_ANY_MORE)


@sensitive_variables()
def create_account(name: str, email: str, by: Actor) -> tuple[Person, str]:
    """Make an account for someone else. Returns it and its temporary password.

    The name and email are checked as at sign-up. If the site can send email, the account
    can't be signed in to until its address is confirmed, by the link that this queues.
    Raises Refusal, saying why, and Busy.
    """
    person, password = new_account(name, email)
    # Takes the write lock as it starts, so the answer to the look still holds at the save.
    with transaction.atomic():
        person.email_unconfirmed = sending.is_set_up()
        save_new_account(person, by)
        if person.email_unconfirmed:
            confirming.send(person)
    return person, password


@sensitive_variables()
def new_account(name: str, email: str) -> tuple[Person, str]:
    """The first half of create_account: an account, not yet saved, and its password.

    The password is hashed here, so call this before the database is locked, and then
    save_new_account in the transaction. Raises Refusal and Busy, as create_account does.
    """
    form = AccountForm({"name": name, "email": email})
    if not form.is_valid():
        told = [
            f"{form.fields[field].label}: {message}"
            for field, messages in form.errors.items()
            for message in messages
        ]
        raise Refusal(" ".join(told))
    password = make_temporary_password()
    hashed = hash_password(password)
    return Person(**form.cleaned_data, password=hashed, must_change_password=True), password


@sensitive_variables()
def save_new_account(person: Person, by: Actor) -> None:
    """Save what new_account made, if `by` may and the email is free.

    Call it in a transaction, so that what is looked at here still holds at the save.
    """
    _ask_again(by, "person.create")
    if _has_account(person.email):
        raise Refusal(_KNOWN)
    try:
        save(Create(person), by=by)
    except IntegrityError:
        # The database has the last word on an email. Anything else is a fault.
        if not _has_account(person.email):
            raise
        raise Refusal(_KNOWN) from None


def why_not_temporary(person: Person, by: Actor) -> str:
    """Why `by` may not set a temporary password for this account, or "" if they may.

    It goes by what is stored about the account now. It doesn't ask whether `by` holds
    AccountManager.
    """
    stored = Person.all_objects.get(pk=person.pk)
    if stored.deleted:
        return _DELETED
    if stored.pk == by.person_id:
        return _YOUR_OWN
    if not (by.root_mode or by.person_id is None):
        held, waiting = tags_of(stored.pk), tags_held_or_waiting(stored.pk)
        if held & _ONLY_ROOT_MAY:
            return _ONLY_ROOT
        if waiting & _ONLY_ROOT_MAY:
            return _WAITING
        if "MedicalReader" in waiting and not has_authenticator(stored.pk):
            return _NO_APP if "MedicalReader" in held else _WAITING_NO_APP
    if not stored.email:
        return _NO_EMAIL
    return ""


def why_not_correct(person: Person, by: Actor) -> str:
    """Why `by` may not correct the email address of this account, or "" if they may.

    It goes by what is stored about the account now. It doesn't ask whether `by` holds
    AccountManager.
    """
    stored = Person.all_objects.get(pk=person.pk)
    if stored.deleted:
        return _DELETED
    if not stored.email_unconfirmed:
        return _CONFIRMED
    if reason := why_not_temporary(person, by):
        return f"{_AS_FOR_A_PASSWORD} {reason}"
    return ""


@sensitive_variables()
def correct_email(person: Person, email: str, by: Actor, *, seen) -> bool | Refused:
    """Give an account that has yet to confirm its address another one, and send the link
    there. The old address is told nothing, and its links stop working (people/links.py).

    `email` is tidied and checked already, and `seen` is the version of the address that the
    change was made from: if it has been changed since, nothing is done, and what was typed is
    kept (Refused). Returns whether a link was sent. Raises Refusal, saying why.
    """
    with transaction.atomic():
        # In the transaction that makes the change, so that the address can't be confirmed,
        # nor anything given to the account or taken from `by`, in between.
        _ask_again(by, "person.correct_email")
        if reason := why_not_correct(person, by):
            raise Refusal(reason)
        account = Person.all_objects.get(pk=person.pk)
        if email == account.email:
            raise Refusal(_SAME)
        if _has_account(email):
            raise Refusal(_KNOWN_ALREADY)
        done = save_or_keep(Update(account, {"email": email}, {"email": seen}), by=by)
        if isinstance(done, Refused):
            return done
        if not sending.is_set_up():
            return False
        confirming.send(account)
    return True


def password_seen(person: Person) -> str:
    """Stands for the password this account has now. It says nothing of what it is.

    A page asking to set a temporary password sends it back, so that sending the same form
    again, as a reload does, doesn't set another.
    """
    return str(versions(person)["password"])


@sensitive_variables()
def set_temporary_password(
    person: Person,
    by: Actor,
    *,
    seen: str | None = None,
    check: Callable[[], None] | None = None,
) -> str:
    """Give an account a temporary password, ending its sign-ins. Returns the password.

    `seen` is what password_seen gave when this was asked for: if the password has been
    changed since, nothing is done. Raises Refusal, saying why, and Busy.

    `check()` is run with the database locked, before anything is written, so what it finds
    still holds when the password is. What it raises undoes nothing, as nothing is yet done.
    """

    def ask():
        # In the transaction that makes the change, so that nothing can be given to the
        # account, or done to it, or taken from `by`, in between.
        _ask_again(by, "person.set_temporary_password")
        if reason := why_not_temporary(person, by):
            raise Refusal(reason)
        if seen is not None and seen != password_seen(person):
            raise Refusal(_CHANGED_SINCE)
        if check is not None:
            check()

    password = make_temporary_password()
    set_password(person, password, by=by, must_change=True, check=ask)
    return password


def why_not_reset(person: Person, by: Actor) -> str:
    """Why `by` may not reset the sign-in of this account, or "" if they may.

    It goes by what is stored about the account now. It doesn't ask whether `by` is in root
    mode.
    """
    stored = Person.all_objects.get(pk=person.pk)
    if stored.deleted:
        return _DELETED
    if stored.pk == by.person_id:
        return _YOUR_OWN_SIGN_IN
    if not stored.email:
        return _NO_EMAIL
    return ""


@sensitive_variables()
def reset_sign_in(person: Person, by: Actor, *, seen: str | None = None) -> str:
    """Take away `person`'s authenticator app and give them a temporary password, in one
    step, ending their sign-ins and forgetting their wrong tries. Returns the password.

    `seen` is what password_seen gave when this was asked for: if the password has been
    changed since, nothing is done, so sending a form again doesn't reset again. Raises
    Refusal, saying why, and Busy. If anything fails, nothing is changed.
    """
    password = make_temporary_password()
    hashed = hash_password(password)  # before the database is locked
    # Takes the write lock as it starts, so what is looked at here still holds at the save,
    # and nobody can set up an app in between the two changes.
    with transaction.atomic():
        _ask_again(by, "person.reset_sign_in")
        if reason := why_not_reset(person, by):
            raise Refusal(reason)
        if seen is not None and seen != password_seen(person):
            raise Refusal(_RESET_SINCE)
        # A copy of our own: the caller's object is left alone if this is all undone.
        account = Person.all_objects.get(pk=person.pk)
        reset(account, by)
        store_password(account, hashed, by, must_change=True)
    person.refresh_from_db(fields=["password", "must_change_password", "sign_in_stamp"])
    return password
