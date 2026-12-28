"""What the tests of accounts and sign-in share."""

from contextlib import contextmanager
from unittest import mock

from django.contrib.auth.hashers import MD5PasswordHasher, make_password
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


@contextmanager
def counting_hashes(during=lambda: None):
    """Lists one entry for each password hash the tests' hasher works out."""
    worked_out = []
    real = MD5PasswordHasher.encode

    def encode(hasher, password, salt):
        worked_out.append(1)
        during()
        return real(hasher, password, salt)

    with mock.patch.object(MD5PasswordHasher, "encode", encode):
        yield worked_out
