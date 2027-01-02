"""Links sent by email: what is kept of them, what ends them, and keeping them out of logs."""

import datetime
import logging
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from core import tidy
from core.save import SYSTEM, Delete, Purge, Restore, Update, save, versions
from core.testing import BunnyTestCase
from mail import queue
from mail.models import Email
from operations import closed
from operations.tests.test_removals import Elsewhere
from people import links
from people.models import Person, SecretLink
from people.tests.helpers import at, make_person

ADA, BEA, NEW = "ada@example.org", "bea@example.org", "new@example.org"
DAY = datetime.timedelta(days=1)
SECOND = datetime.timedelta(seconds=1)


class LinkTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA, name="Ada")

    def test_the_secret_is_long_and_only_its_hash_is_kept(self):
        link, secret = links.make(links.CONFIRM, email=ADA, person=self.ada)
        self.assertGreaterEqual(len(secret), 43)  # 32 bytes
        stored = SecretLink.objects.values().get()
        self.assertNotIn(secret, str(stored))
        self.assertNotEqual(links.make(links.CONFIRM, email=ADA, person=self.ada)[1], secret)
        self.assertEqual(links.find(links.CONFIRM, secret), link)

    def test_each_purpose_lasts_as_long_as_it_says(self):
        self.assertEqual(
            links.LASTS,
            {
                links.CONFIRM: datetime.timedelta(days=7),
                links.SIGN_UP: datetime.timedelta(days=1),
                links.RESET: datetime.timedelta(hours=1),
            },
        )
        now = timezone.now()
        for purpose, lasts in links.LASTS.items():
            with self.subTest(purpose):
                with at(now):
                    link, secret = links.make(purpose, email=ADA)
                self.assertEqual(link.ends_at, now + lasts)
                with at(now + lasts - SECOND):
                    self.assertIsNotNone(links.find(purpose, secret))
                with at(now + lasts):
                    self.assertIsNone(links.find(purpose, secret))
                    self.assertFalse(links.use(link))

    def test_one_dated_far_ahead_by_a_wrong_clock_is_no_good(self):
        with at(timezone.now() + 400 * DAY):
            _, secret = links.make(links.SIGN_UP, email=ADA)
        self.assertIsNone(links.find(links.SIGN_UP, secret))

    def test_it_is_found_only_for_its_purpose_and_only_by_its_secret(self):
        _, secret = links.make(links.SIGN_UP, email=ADA)
        self.assertIsNone(links.find(links.CONFIRM, secret))
        for wrong in ("", "made-up", secret[:-1], secret + "a", secret.swapcase(), "\u00e9" * 500):
            with self.subTest(wrong[:20]):
                self.assertIsNone(links.find(links.SIGN_UP, wrong))

    def test_it_is_used_once(self):
        link, secret = links.make(
            links.SIGN_UP, email=NEW, name="Cy", password_hash="made-up-hash"
        )
        # As two requests that both found it before either used it.
        again = links.find(links.SIGN_UP, secret)
        self.assertTrue(links.use(link))
        self.assertFalse(links.use(again))
        self.assertIsNone(links.find(links.SIGN_UP, secret))
        # What is no longer needed isn't kept.
        self.assertEqual(SecretLink.objects.values_list("name", "password_hash").get(), ("", ""))


class EndingTests(BunnyTestCase):
    """§15: a link stops working when what it was sent about is gone or has changed."""

    def setUp(self):
        self.ada = make_person(ADA, name="Ada", email_unconfirmed=True)
        self.bea = make_person(BEA, name="Bea")
        self.secrets = {
            "hers": links.make(links.CONFIRM, email=ADA, person=self.ada)[1],
            "to her address": links.make(links.SIGN_UP, email=ADA)[1],
            "someone else's": links.make(links.CONFIRM, email=BEA, person=self.bea)[1],
        }

    def working(self):
        return {
            what
            for what, secret in self.secrets.items()
            if any(links.find(purpose, secret) for purpose in links.LASTS)
        }

    def test_deleting_the_account_ends_them_and_restoring_revives_none(self):
        save(Delete(self.ada), by=SYSTEM)
        self.assertEqual(self.working(), {"someone else's"})
        save(Restore(self.ada), by=SYSTEM)
        self.assertEqual(self.working(), {"someone else's"})
        self.assertEqual(SecretLink.objects.count(), 1)

    def test_erasing_their_email_address_ends_them(self):
        # The sign-up link holds the name and password typed for that address, so it goes too.
        save(Purge(self.ada, ("email",)), by=SYSTEM)
        self.assertEqual(self.working(), {"someone else's"})
        self.assertEqual(SecretLink.objects.count(), 1)

    def test_erasing_other_details_ends_them(self):
        save(Purge(self.ada, ("name",)), by=SYSTEM)
        self.assertEqual(self.working(), {"someone else's"})

    def test_another_address_ends_them(self):
        save(Update(self.ada, {"email": NEW}, versions(self.ada)), by=SYSTEM)
        self.assertEqual(self.working(), {"someone else's"})

    def test_another_change_leaves_them(self):
        save(Update(self.ada, {"name": "Adah"}, versions(self.ada)), by=SYSTEM)
        save(Update(self.ada, {"email": ADA}, versions(self.ada)), by=SYSTEM)  # the same one
        self.assertEqual(self.working(), set(self.secrets))

    def test_what_was_waiting_to_go_to_the_old_address_is_not_sent(self):
        queue.add_kind("test_mail", "A test email")
        to_ada = queue.put(
            "test_mail", self.ada, "A subject", f"Open {queue.LINK}", link="made-up-secret"
        )
        to_bea = queue.put("test_mail", self.bea, "A subject", "A body")
        save(Update(self.ada, {"email": NEW}, versions(self.ada)), by=SYSTEM)
        found = Email.objects.get(pk=to_ada.pk)
        self.assertIsNotNone(found.given_up_at)
        self.assertEqual(found.link, "")
        self.assertIsNone(Email.objects.get(pk=to_bea.pk).given_up_at)


class RestoreTests(Elsewhere, BunnyTestCase):
    """A database put back from a backup must not bring used or waiting links back."""

    def setUp(self):
        super().setUp()
        data = self.folder / "data"
        data.mkdir()
        self.enterContext(override_settings(DATA_DIR=data))
        self.to_folder()
        self.secret = links.make(links.SIGN_UP, email=NEW)[1]
        link, _ = links.make(links.SIGN_UP, email=NEW)
        links.use(link)

    def repeat(self):
        said = StringIO()
        call_command("repeat_removals", stdout=said, stderr=StringIO())
        return said.getvalue()

    def test_a_restore_ends_every_link(self):
        closed.begin_restore(timezone.now())
        self.repeat()
        self.assertFalse(SecretLink.objects.exists())
        self.assertIsNone(links.find(links.SIGN_UP, self.secret))

    def test_run_at_any_other_time_it_ends_none(self):
        self.repeat()
        self.assertEqual(SecretLink.objects.count(), 2)


class TidyTests(BunnyTestCase):
    def test_links_go_a_day_after_they_end(self):
        now = timezone.now()
        with at(now - 2 * DAY - SECOND):
            links.make(links.SIGN_UP, email=ADA)  # ended a day ago, and a second more
        with at(now - 2 * DAY + datetime.timedelta(hours=1)):
            recent, _ = links.make(links.SIGN_UP, email=BEA)  # ended 23 hours ago
        live, _ = links.make(links.CONFIRM, email=NEW)
        cleared = tidy.run(now)
        self.assertEqual(set(SecretLink.objects.all()), {recent, live})
        self.assertIn(("Old links sent by email", 1), cleared)


class RefererTests(BunnyTestCase):
    """Whatever answers at an address with a secret in it has the browser send, from that
    page, no more than which site it was on.
    """

    PATH = "/confirm/Made-Up_secret1234567890abcdefghijklmnopq/"

    def setUp(self):
        make_person(ADA, name="Ada")

    def assert_only_the_site(self, response, status):
        self.assertEqual(
            (response.status_code, response["Referrer-Policy"]), (status, "strict-origin")
        )

    def test_the_answer_to_a_form_sent_without_its_token(self):
        with self.assertLogs("django.security.csrf", "WARNING"):
            response = Client(enforce_csrf_checks=True).post(self.PATH)
        self.assert_only_the_site(response, 403)

    def test_the_page_that_says_something_broke(self):
        client = Client(raise_request_exception=False)
        with (
            mock.patch("people.confirming.find", side_effect=RuntimeError("broke")),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.assert_only_the_site(client.get(self.PATH), 500)

    def test_a_redirect_and_the_page_it_leads_to(self):
        temporary = make_person(BEA, must_change_password=True)
        self.client.force_login(temporary)
        session = self.client.session
        session["signed_in_at"] = timezone.now().timestamp()
        session["sign_in_stamp"] = temporary.sign_in_stamp
        session.save()
        self.assert_only_the_site(self.client.get(self.PATH), 302)
        # Where an address goes on into another, as after signing in.
        self.assert_only_the_site(Client().get(f"/sign-in/?next={self.PATH}"), 200)

    def test_other_pages_are_as_they_were(self):
        self.assertEqual(Client().get("/sign-in/")["Referrer-Policy"], "same-origin")


class LogTests(BunnyTestCase):
    """An address with a secret in it must not be written to a log."""

    SECRET = "Made-Up_secret1234567890abcdefghijklmnopq"

    def logged(self, name, level, message, *args):
        """What a handler would be given."""
        with self.assertLogs(name, level) as found:
            logging.getLogger(name).log(getattr(logging, level), message, *args)
        (record,) = found.records
        return record

    def test_uvicorns_line_for_each_request(self):
        for path in (
            f"/confirm/{self.SECRET}/",
            f"/sign-up/{self.SECRET}/",
            f"/new-password/{self.SECRET}/",
            f"/sign-up/{self.SECRET}",  # before a slash is added
            f"/SIGN-UP/{self.SECRET}/",
            f"//confirm//{self.SECRET}/",  # as a mail program might mangle it
            f"/code/?next=/confirm/{self.SECRET}/",
            f"/sign-in/?next=%2Fconfirm%2F{self.SECRET}%2F",
            f"/confirm/{self.SECRET[:10]}%0A{self.SECRET[10:]}/",
        ):
            with self.subTest(path):
                line = '%s - "%s %s HTTP/%s" %d'
                record = self.logged(
                    "uvicorn.access", "INFO", line, "127.0.0.1:5", "GET", path, "1.1", 200
                )
                self.assertNotIn(self.SECRET[:10], record.getMessage())
                self.assertNotIn(self.SECRET[10:], record.getMessage())
                # uvicorn's own formatter takes these five apart, so they stay five.
                self.assertEqual(len(record.args), 5)
                self.assertEqual(record.args[4], 200)

    def test_djangos_line_for_a_page_that_failed(self):
        record = self.logged(
            "django.request", "ERROR", "%s: %s", "Internal Server Error",
            f"/confirm/{self.SECRET}/",
        )  # fmt: skip
        self.assertEqual(record.getMessage(), "Internal Server Error: /confirm/[hidden]/")

    def test_the_developers_server_line_for_a_request(self):
        record = self.logged(
            "django.server", "INFO", '"%s" %s %s', f"GET /confirm/{self.SECRET}/ HTTP/1.1",
            "200", "512",
        )  # fmt: skip
        self.assertEqual(record.getMessage(), '"GET /confirm/[hidden]/ HTTP/1.1" 200 512')

    def test_other_addresses_are_left_alone(self):
        for path in ("/sign-up/", "/confirm/", "/people/new/", "/root-log/"):
            with self.subTest(path):
                record = self.logged("django.request", "ERROR", "%s: %s", "Not Found", path)
                self.assertEqual(record.getMessage(), f"Not Found: {path}")
