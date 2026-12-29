"""Making your own account.

It is open only while policy P30 is on, which it isn't unless someone turns it on, and never
while the site is still being set up (§15).

The answer here says nothing about whether an email already has an account. Even so, this is
not ready to be opened on a real site:

* Anyone can still find out, by signing in afterwards with the password they chose. That
  lasts until an email address has to be confirmed (piece 12).
* The time taken gives it away too: about 62 ms for a new email and 52 ms for a known one,
  as only a new one is written to the database.
* Nothing limits the number of sign-ups from one address.
"""

from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from core import policies
from core.save import Actor, Create, save
from people.hashing import hash_password
from people.models import Person


class Closed(Exception):
    """Sign-up is closed, so no account was made."""


def sign_up_is_open() -> bool:
    """Whether anyone may make their own account: policy P30, once the site is set up."""
    return policies.setup_is_finished() and policies.get("new-registration")


@sensitive_variables()
def sign_up(name: str, email: str, password: str) -> None:
    """Make an account, unless one, deleted or not, already has this email.

    `email` is tidied already, and the password has been checked. Raises Busy, and Closed.
    """
    hashed = hash_password(password)  # in both cases, so the time doesn't tell
    # Takes the write lock as it starts, so sign-up can't be closed between the look and the
    # save, as it could while the password was being hashed.
    with transaction.atomic():
        if not sign_up_is_open():
            raise Closed
        if Person.all_objects.filter(email=email).exists():
            return
        person = Person(name=name, email=email, password=hashed)
        try:
            save(Create(person), by=Actor(person.pk))  # in the new person's own name
        except IntegrityError:
            # Another sign-up with this email got there first. Anything else is a fault.
            if not Person.all_objects.filter(email=email).exists():
                raise
