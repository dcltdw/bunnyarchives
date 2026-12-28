"""What the tests of accounts and sign-in share."""

from contextlib import contextmanager
from unittest import mock

from django.contrib.auth.hashers import make_password
from django.utils import timezone

from core.save import SYSTEM, Create, save
from people.models import Person

RIGHT = "correct horse battery"
WRONG = "wrong horse battery"


def make_person(email, password=RIGHT, **values):
    person = Person(email=email, password=make_password(password), **values)
    save(Create(person), by=SYSTEM)
    return person


@contextmanager
def at(moment):
    """The clock reads `moment`."""
    with mock.patch.object(timezone, "now", return_value=moment):
        yield
