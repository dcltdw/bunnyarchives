"""What the tests of setting a site up share."""

import re
import tempfile
import uuid
from contextlib import contextmanager
from io import StringIO
from pathlib import Path

import pyotp
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.db import transaction
from django.test import Client, override_settings
from django.utils import timezone

from core.grants import give
from core.policies import change
from core.save import SYSTEM, Create, save
from core.testing import BunnyTestCase
from people.models import Authenticator, Person

ADA, BEA, CAT = "ada@example.org", "bea@example.org", "cat@example.org"
PASSWORD = "a long passphrase of my own"

SITE, LIMITS, EDITION = "/setup/site/", "/setup/root-limits/", "/setup/rulebook/"
WAIVERS, HOLDERS, DONE = "/setup/waivers/", "/setup/root-holders/", "/setup/done/"
CLOSE = "/setup/close/"
# Every page of the wizard after the one that takes the code.
STEPS = (SITE, LIMITS, EDITION, WAIVERS, HOLDERS, DONE)

_CODE = re.compile(r"\b[a-z2-9]{4}(?:-[a-z2-9]{4}){3}\b")
_SHOWN = re.compile(r'<p class="temporary" translate="no" data-shown-once>([^<]+)</p>')


def reissue(person) -> str:
    return f"{HOLDERS}{person.pk}/password/"


def code_in(text: str) -> str | None:
    found = _CODE.search(text)
    return found and found[0]


@contextmanager
def undone_afterwards():
    """A part of a test whose changes don't stay, as a lifted lock can't be put back."""
    savepoint = transaction.savepoint()
    try:
        yield
    finally:
        transaction.savepoint_rollback(savepoint)


def shown_password(response) -> str | None:
    found = _SHOWN.search(response.content.decode())
    return found and found[1]


class NewSiteTestCase(BunnyTestCase):
    """A database nobody has set up, which is what a new site has."""

    set_up_site = False

    def start_setup(self) -> str:
        """Run the command, and return the code it printed."""
        out = StringIO()
        call_command("start_setup", stdout=out)
        code = code_in(out.getvalue())
        self.assertIsNotNone(code, f"no code in: {out.getvalue()!r}")
        return code

    def enter(self, code, client=None):
        return (client or self.client).post("/setup/", {"code": code})

    def wizard(self, client=None):
        """A browser that has been let into the wizard."""
        client = client or self.client
        response = self.enter(self.start_setup(), client)
        self.assertRedirects(response, SITE, fetch_redirect_response=False)
        return client

    def add_holder(self, name, email, client=None) -> str:
        """Add a root holder in the wizard, and return their temporary password."""
        response = (client or self.client).post(HOLDERS, {"name": name, "email": email})
        password = shown_password(response)
        self.assertIsNotNone(password, "no temporary password was shown")
        return password

    def sets_up_app(self, email, temporary) -> Client:
        """As a new root holder: sign in, choose a password and set up an authenticator app."""
        client = Client()
        response = client.post("/sign-in/", {"email": email, "password": temporary})
        self.assertEqual(response.status_code, 302, "the temporary password didn't sign in")
        changed = client.post(
            "/change-password/",
            {
                "current_password": temporary,
                "new_password": PASSWORD,
                "new_password_again": PASSWORD,
            },
        )
        self.assertEqual(changed.status_code, 302, "the password wasn't changed")
        secret = client.get("/code/set-up/").context["setup"].secret
        response = client.post("/code/set-up/", {"code": pyotp.TOTP(secret).now()})
        self.assertEqual(response.status_code, 302, "the app wasn't set up")
        return client

    def person(self, email, **values) -> Person:
        person = Person(email=email, password=make_password(PASSWORD), **values)
        save(Create(person), by=SYSTEM)
        return person

    def root_holder(self, email, app=True) -> Person:
        """Someone who holds root, given straight to the database, not through the wizard."""
        person = self.person(email)
        give(person.pk, tag="root", by=SYSTEM)
        if app:
            self.give_app(person)
        return person

    def give_app(self, person):
        app = Authenticator(person=person, secret="sealed", confirmed_at=timezone.now())
        save(Create(app), by=SYSTEM)

    def add_waiver(self, name="General waiver"):
        waiver = {"id": str(uuid.uuid4()), "name": name, "version": "1"}
        change("required-waivers", [waiver], by=SYSTEM)

    def set_edition(self):
        change("rulebook-edition", "First edition", by=SYSTEM)

    def setup_file(self, text) -> Path:
        """Have BUNNY_SETUP_FILE name a file holding `text`, for the rest of the test."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "setup.toml"
        path.write_text(text, encoding="utf-8")
        override = override_settings(SETUP_FILE=str(path))
        override.enable()
        self.addCleanup(override.disable)
        return path
