"""Making your own account.

Nothing here says whether an email already has an account.
"""

from django.conf import settings
from django.db import IntegrityError
from django.views.decorators.debug import sensitive_variables

from core.save import Actor, Create, save
from people.hashing import hash_password
from people.models import Person


def sign_up_is_open() -> bool:
    """Whether anyone may make their own account."""
    return settings.SIGN_UP_OPEN


@sensitive_variables()
def sign_up(name: str, email: str, password: str) -> None:
    """Make an account, unless one, deleted or not, already has this email.

    `email` is tidied already, and the password has been checked. Raises Busy.
    """
    hashed = hash_password(password)  # in both cases, so the time doesn't tell
    if Person.all_objects.filter(email=email).exists():
        return
    person = Person(name=name, email=email, password=hashed)
    try:
        save(Create(person), by=Actor(person.pk))  # in the new person's own name
    except IntegrityError:
        # Another sign-up with this email got there first. Anything else is a fault.
        if not Person.all_objects.filter(email=email).exists():
            raise
