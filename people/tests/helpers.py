"""What the tests of accounts and sign-in share."""

import contextlib
from contextlib import contextmanager
from unittest import mock

from django.contrib.auth.hashers import (
    Argon2PasswordHasher,
    MD5PasswordHasher,
    make_password,
)
from django.test import override_settings
from django.utils import timezone

from bunnyarchives import settings as our_settings
from core.save import SYSTEM, Create, save
from people import hashing
from people.models import Person

RIGHT = "correct horse battery"
WRONG = "wrong horse battery"


class WeakArgon2(Argon2PasswordHasher):
    """Argon2id as an older, weaker setting might have left it."""

    time_cost = 1
    memory_cost = 8
    parallelism = 1


# The tests otherwise hash with MD5, which is fast. These two are used around a test or in it.
weaker = override_settings(PASSWORD_HASHERS=["people.tests.helpers.WeakArgon2"])
ours = override_settings(PASSWORD_HASHERS=our_settings.PASSWORD_HASHERS)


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
def every_turn_taken():
    """As many hashes are being worked out as may be, and nobody waits long for one to end."""
    with mock.patch.object(hashing, "WAIT_SECONDS", 0.01), contextlib.ExitStack() as turns:
        for _ in range(hashing.HASHES_AT_ONCE):
            turns.enter_context(hashing.turn())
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
