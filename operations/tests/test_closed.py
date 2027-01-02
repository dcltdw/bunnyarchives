"""While a restore is being checked, the site is closed to all but root mode (operations.closed)."""

import datetime
import os
import stat
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import get_resolver
from django.utils import timezone

from core import logo
from core.grants import give
from core.models import Role
from core.save import SYSTEM
from core.testing import BunnyTestCase
from core.tests.helpers import logo_address
from core.tests.test_pages import every_route
from operations import backup, closed
from people.models import Person
from people.sign_in import set_password
from people.tests.helpers import RIGHT, make_person
from people.tests.test_root_mode import ADA, ENTER, RootModeTestCase

CLOSED_PAGE = "<h1>Closed while it is restored</h1>"
BANNER = "The site is closed to everyone else"
DAN = "dan@example.org"
WHEN = datetime.datetime(2026, 3, 1, 12, tzinfo=datetime.UTC)

# All that anyone may open while the site is closed, without root mode: what it takes to get
# in and into root mode, and to see that the site is running. Adding one is a decision.
# change_password is open too, but only to someone who has a temporary password.
SIGNING_IN = {
    "sign_in",
    "sign_out",
    "enter_code",
    "set_up_code",
    "root_mode",
    "leave_root_mode",
    "up",
}


def addresses():
    """Every page of the site, as {route name: an address of it}."""
    made_up = "00000000-0000-4000-8000-000000000000"
    found = {}

    def walk(patterns):
        for route in every_route(patterns):
            path = "/" + str(route.pattern)
            for name in route.pattern.converters:
                values = (("uuid", made_up), ("slug", "audit-retention"), ("str", "made-up"))
                for kind, value in values:
                    path = path.replace(f"<{kind}:{name}>", value)
            assert "<" not in path, path
            found[route.name] = path

    walk(get_resolver("bunnyarchives.urls").url_patterns)
    return found


class DataFolder:
    """Each test keeps what says the site is closed in a folder of its own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-closed-")
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name).resolve()
        self.enterContext(override_settings(DATA_DIR=self.data))
        super().setUp()


class NoteTests(DataFolder, BunnyTestCase):
    """The files in the data folder, which a restored database can't change."""

    def test_a_note_that_cannot_be_read_still_means_unfinished(self):
        # As a disk that filled, a person with an editor, or "echo" leave one.
        for content, when in (
            (b"", None),
            (b"garbage\n", None),
            (b"\xff\xfe\x00", None),
            (b"2026-03-01T12:00:00\n", None),  # no time zone
            (b"2026-03-01T12:00:00+00:00\n", WHEN),
        ):
            with self.subTest(content=content):
                (self.data / "restore-unfinished").write_bytes(content)
                self.assertIs(closed.restore_unfinished(), True)
                self.assertEqual(closed.backup_time(), when)
                with self.assertRaises(closed.Unfinished):
                    closed.open_site()
                self.assertEqual(closed.end_restore(), when)
                self.assertIs(closed.restore_unfinished(), False)

    def test_closing_and_opening(self):
        self.assertIs(closed.is_closed(), False)
        closed.close()
        closed.close()  # again is fine
        self.assertIs(closed.is_closed(), True)
        note = self.data / "closed"
        self.assertEqual(stat.S_IMODE(note.stat().st_mode), 0o600)
        closed.open_site()
        self.assertIs(closed.is_closed(), False)
        closed.open_site()

    def test_an_unfinished_restore_keeps_it_closed(self):
        closed.begin_restore(WHEN)
        self.assertIs(closed.is_closed(), True)
        self.assertIs(closed.restore_unfinished(), True)
        self.assertEqual(closed.backup_time(), WHEN)
        with self.assertRaises(closed.Unfinished):
            closed.open_site()
        self.assertIs(closed.is_closed(), True)
        self.assertEqual(closed.end_restore(), WHEN)
        self.assertIs(closed.restore_unfinished(), False)
        self.assertIs(closed.is_closed(), True)  # until someone opens it
        closed.open_site()
        self.assertIs(closed.is_closed(), False)

    def test_when_it_cannot_be_told_the_site_is_closed(self):
        with mock.patch.object(os, "stat", side_effect=PermissionError):
            self.assertIs(closed.is_closed(), True)

    def test_no_backup_is_made_while_closed(self):
        with mock.patch.dict(os.environ, {"BUNNY_BACKUPS": str(self.data / "daily")}):
            closed.close()
            with self.assertRaises(backup.Closed):
                backup.back_up(WHEN)
            said = StringIO()
            call_command("backup", stdout=said)  # not a failure: the timer runs it
        self.assertIn("closed", said.getvalue())
        self.assertFalse((self.data / "daily").exists())


def assert_uploaded_logo_is_sent(test):
    """Signed out, the page a visitor gets shows the uploaded logo, and they are sent it."""
    address = logo_address(Client().get("/"))
    test.assertTrue(address.startswith("/logo/"), address)
    response = Client().get(address)
    test.assertEqual((response.status_code, response.content), (200, b"a made-up logo"))


class AgreedTests(DataFolder, BunnyTestCase):
    def test_what_was_agreed_to_is_kept_until_the_restore_ends(self):
        self.assertEqual(closed.agreed(), set())
        closed.agree(["2026/01/a.json", "odd \udcff name"])
        self.assertEqual(closed.agreed(), {"2026/01/a.json", "odd \udcff name"})
        closed.begin_restore(timezone.now())
        self.assertEqual(len(closed.agreed()), 2)
        closed.end_restore()
        self.assertEqual(closed.agreed(), set())

    def test_a_note_that_cannot_be_understood_agrees_to_nothing(self):
        for garbage in (b"", b"not json", b'{"a": 1}', b"[1, 2]", b'"2026/01/a.json"', b"\xff"):
            with self.subTest(garbage):
                (self.data / "restore-agreed").write_bytes(garbage)
                self.assertEqual(closed.agreed(), set())


class PagesTests(DataFolder, RootModeTestCase):
    def setUp(self):
        super().setUp()
        self.dan = make_person(DAN, name="Dan")

    def get(self, client, path, post=False):
        return (client.post if post else client.get)(path)

    def assert_closed(self, response):
        self.assertContains(response, CLOSED_PAGE, status_code=403)
        self.assertIn("no-store", response["Cache-Control"])

    def assert_not_closed(self, response):
        self.assertNotIn(CLOSED_PAGE, response.content.decode())

    def test_while_closed_only_root_mode_gets_past_signing_in(self):
        pages = addresses()
        self.assertLess(SIGNING_IN | {"home", "change_password"}, set(pages))
        dan = Client()
        dan.post("/sign-in/", {"email": DAN, "password": RIGHT})
        holder = self.signed_in()  # holds root, not in root mode
        closed.close()
        browsers = {"signed out": Client(), "signed in": dan, "a root holder": holder}
        for who, client in browsers.items():
            for name, path in pages.items():
                if name in SIGNING_IN:
                    continue
                for post in (False, True):
                    with self.subTest(who, page=name, post=post):
                        self.assert_closed(self.get(client, path, post))
        for name in SIGNING_IN - {"sign_out", "leave_root_mode"}:  # which would end these
            for who, client in browsers.items():
                with self.subTest(who, page=name):
                    self.assert_not_closed(client.get(pages[name]))

    def test_root_mode_gets_everywhere_and_is_told_the_site_is_closed(self):
        closed.close()
        client = self.signed_in()
        self.assertRedirects(self.enter(client), "/", fetch_redirect_response=False)
        for name, path in addresses().items():
            with self.subTest(name):
                self.assert_not_closed(client.get(path))
        self.assertContains(client.get("/"), BANNER)
        self.assertContains(client.get("/"), "sudo bunny open")
        closed.open_site()
        self.assertNotContains(client.get("/"), BANNER)

    def test_a_root_holder_is_shown_the_way_in(self):
        closed.close()
        client = self.signed_in()
        response = client.get("/")
        self.assertContains(response, f'href="{ENTER}"', status_code=403)
        dan = Client()
        dan.post("/sign-in/", {"email": DAN, "password": RIGHT})
        self.assertNotContains(dan.get("/"), f'href="{ENTER}"', status_code=403)

    def test_a_temporary_password_can_still_be_replaced(self):
        set_password(self.dan, RIGHT, by=SYSTEM, must_change=True)
        closed.close()
        client = Client()
        client.post("/sign-in/", {"email": DAN, "password": RIGHT})
        self.assert_not_closed(client.get("/change-password/"))
        new = "another long made up password"
        data = {"current_password": RIGHT, "new_password": new, "new_password_again": new}
        response = client.post("/change-password/", data)
        self.assertRedirects(response, "/change-password/", fetch_redirect_response=False)
        self.assertTrue(Person.objects.get(pk=self.dan.pk).check_password(new))
        # Theirs is their own now, so the page is closed to them like the others.
        self.assert_closed(client.get("/change-password/"))

    def test_what_a_closed_page_would_do_is_not_done(self):
        give(Person.objects.get(email=ADA).pk, tag="TagAdmin", by=SYSTEM)
        client = self.signed_in()
        closed.close()
        self.assert_closed(client.post("/roles/new/", {"name": "Made Up", "tags": []}))
        self.assertFalse(Role.all_objects.filter(name="Made Up").exists())

    def test_an_uploaded_logo_is_sent_while_closed(self):
        logo.change(b"a made-up logo", by=SYSTEM)
        closed.close()
        self.assert_closed(Client().get("/"))
        assert_uploaded_logo_is_sent(self)

    def test_open_again_everything_answers_as_before(self):
        closed.close()
        closed.open_site()
        self.assert_not_closed(Client().get("/"))


class NewSiteTests(DataFolder, BunnyTestCase):
    """A restored database can be one that was never set up."""

    set_up_site = False

    def test_the_setup_pages_are_closed_too(self):
        closed.close()
        for post in (False, True):
            with self.subTest(post=post):
                response = (self.client.post if post else self.client.get)("/setup/")
                self.assertContains(response, CLOSED_PAGE, status_code=403)
        self.assertEqual(self.client.get("/up/").status_code, 200)

    def test_an_uploaded_logo_is_sent_while_being_set_up_and_while_closed(self):
        logo.change(b"a made-up logo", by=SYSTEM)
        with self.subTest("being set up"):
            self.assertContains(Client().get("/"), "<h1>Not open yet</h1>", status_code=403)
            assert_uploaded_logo_is_sent(self)
        closed.close()
        with self.subTest("closed too"):
            self.assertContains(Client().get("/"), CLOSED_PAGE, status_code=403)
            assert_uploaded_logo_is_sent(self)
