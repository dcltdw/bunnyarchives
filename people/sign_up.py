"""Making your own account.

It is open only while policy P30 is on, which it isn't unless someone turns it on, never while
the site is still being set up (§15), and not until the site can send email.

The form makes no account. It emails a link to the address, and opening that, typing the
password chosen on the form and pressing the button makes the account (§7a). The password is
asked for again so that nobody can have an email sent to someone else's address and have them
make an account that another person holds the password of.

An address that already has an account, deleted or not, is answered the same way, with the
same work done, and is emailed that it has one. So the pages don't say who has an account (§7):
only whoever reads the address's email learns it.
"""

from enum import Enum, auto

from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from core import ops, policies
from core.names import check_name
from core.save import Actor, Create, save
from mail import queue, sending
from people import failures, links
from people.hashing import hash_password, tidy_password, turn
from people.models import Person, SecretLink

KIND, KNOWN_KIND = "sign-up", "has-account"

queue.add_kind(KIND, "Finish signing up")
queue.add_kind(KNOWN_KIND, "Already has an account")


class Closed(Exception):
    """Sign-up is closed, so nothing was sent."""


class Outcome(Enum):
    """What came of pressing the button on a sign-up link's page."""

    MADE = auto()
    WRONG_PASSWORD = auto()
    LOCKED = auto()  # too many wrong ones
    CLOSED = auto()
    KNOWN = auto()  # the address has an account by now
    NO_GOOD = auto()  # the link was used, or ended, meanwhile
    BAD_NAME = auto()


def registration_is_on() -> bool:
    """Whether people may make their own accounts: policy P30, once the site is set up."""
    return policies.setup_is_finished() and policies.get("new-registration")


def sign_up_is_open() -> bool:
    """Whether the sign-up form is there: that takes email too, to send the link."""
    return registration_is_on() and sending.can_send()


def has_account(email: str) -> bool:
    """Whether an account, deleted or not, has this tidied address."""
    return Person.all_objects.filter(email=email).exists()


@sensitive_variables()
def sign_up(name: str, email: str, password: str, *, send: bool = True) -> None:
    """Email the link that will make the account, or, to an address that has one, say so.

    `email` is tidied already, and the name and password have been checked. Without `send`,
    for one past its limit, nothing is sent, after the same slow work. Raises Busy, and Closed.
    """
    hashed = hash_password(password)  # in every case, so the time doesn't tell
    if not send:
        return
    site = ops.get("site-name")
    # Takes the write lock as it starts, so sign-up can't be closed between the look and the
    # send, as it could while the password was being hashed.
    with transaction.atomic():
        if not sign_up_is_open():
            raise Closed
        known = has_account(email)
        # Made in both cases, and of nothing typed for an address that has an account, whose
        # secret is then sent to nobody.
        link, secret = links.make(
            links.SIGN_UP,
            email=email,
            name="" if known else name,
            password_hash="" if known else hashed,
        )
        if known:
            queue.put(
                KNOWN_KIND,
                email,
                f"You already have an account on {site}",
                f"Someone, perhaps you, asked to sign up to {site} with this email address. "
                "There is already an account with it, so no new one was made and nothing was "
                "changed.\n\n"
                "You can sign in here:\n"
                f"{sending.address(reverse('sign_in'))}\n\n"
                "If you can't, ask the staff. If you didn't ask for this, you can ignore "
                "this email.\n",
                useless_after=link.ends_at,
            )
        else:
            queue.put(
                KIND,
                email,
                f"Finish signing up to {site}",
                # Nothing typed on the form, which anyone can send to any address.
                f"Someone, most likely you, asked to sign up to {site} with this email "
                "address.\n\n"
                "To make the account, open this link, type the password that was chosen "
                "when signing up, and press the button. The link works once, for a day:\n"
                f"{links.page_address('sign_up_link')}\n\n"
                "If you didn't ask for this, do nothing: no account is made unless the "
                "button is pressed.\n",
                link=secret,
                useless_after=link.ends_at,
            )


@sensitive_variables()
def make_account(link: SecretLink, password: str, ip: str) -> Outcome:
    """Make the account that a sign-up link is for, if `password` is the one chosen with it.

    Wrong ones are counted as wrong tries at signing in. Raises Busy, and then the link is
    still good. Call it outside any transaction (see failures.count_try).
    """
    counted = failures.count_try(link.email, ip)
    if counted is None:
        return Outcome.LOCKED
    try:
        right = _matches(password, link.password_hash)
    except Exception:  # Busy, or something broke: nothing was found to be wrong
        failures.withdraw(counted)
        raise
    if not right:
        return Outcome.WRONG_PASSWORD
    failures.withdraw(counted)
    # Everything is looked at again here, with the database locked.
    with transaction.atomic():
        if not registration_is_on():
            return Outcome.CLOSED
        if not links.use(link):
            return Outcome.NO_GOOD
        if has_account(link.email):
            return Outcome.KNOWN
        try:
            check_name(link.name)
        except ValidationError:
            return Outcome.BAD_NAME
        person = Person(name=link.name, email=link.email, password=link.password_hash)
        save(Create(person), by=Actor(person.pk))  # in the new person's own name
    return Outcome.MADE


@sensitive_variables()
def _matches(raw: str, hashed: str) -> bool:
    try:
        raw = tidy_password(raw)
    except ValueError:
        return False
    with turn():
        return check_password(raw, hashed)
