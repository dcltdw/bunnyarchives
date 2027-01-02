"""What the tests of accounts and sign-in share."""

import contextlib
import re
from contextlib import contextmanager
from unittest import mock

from django.conf import settings
from django.contrib.auth.hashers import (
    Argon2PasswordHasher,
    MD5PasswordHasher,
    make_password,
)
from django.test import Client, override_settings
from django.utils import timezone

from bunnyarchives import settings as our_settings
from core import ops
from core.policies import change
from core.save import SYSTEM, Create, save
from mail import queue
from mail.models import Email
from people import hashing
from people.models import Person

RIGHT = "correct horse battery"
WRONG = "wrong horse battery"
SENDER = "post@example.org"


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


def set_up_email(case):
    """Let the site send email, for the length of the test. Nothing is sent: it waits."""
    case.enterContext(override_settings(MAIL="ses:us-east-2"))
    ops.change("email-address", SENDER, by=SYSTEM)


def open_sign_up(case):
    """Turn P30 on, and set up email, which making your own account takes too."""
    set_up_email(case)
    change("new-registration", True, by=SYSTEM)


def emails_to(address):
    """What has been queued for this address, oldest first."""
    return list(Email.objects.filter(to=address).order_by("made_at"))


def link_in(email) -> str:
    """The path of the link in a queued email, as whoever is sent it would open it."""
    text = email.body.replace(queue.LINK, email.link)
    (path,) = re.findall(r"https?://[^/\s]+(/(?:confirm|sign-up|new-password)/\S+)", text)
    return path


def same_browser(client):
    """Another tab of it: the same session cookie, as it is now."""
    other = Client()
    other.cookies[settings.SESSION_COOKIE_NAME] = client.cookies[settings.SESSION_COOKIE_NAME].value
    return other


@contextmanager
def meanwhile(module, name, other):
    """Have `other()` happen, once, in the middle of whatever next calls module.name."""
    real, ran = getattr(module, name), []

    def interrupted(*args, **kwargs):
        if not ran:
            ran.append(True)
            other()
        return real(*args, **kwargs)

    with mock.patch.object(module, name, interrupted):
        yield
    assert ran, f"nothing called {name}"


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
