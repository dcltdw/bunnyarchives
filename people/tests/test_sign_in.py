"""The sign-in page, and how long a sign-in lasts."""

import datetime
import io
import logging
import re
import sys
from unittest import mock

from django.conf import settings
from django.core.signals import got_request_exception
from django.test import Client, override_settings
from django.utils import timezone
from django.views.debug import ExceptionReporter

from core.models import Change
from core.save import SYSTEM, Delete, Update, save
from core.testing import BunnyTestCase
from people.models import FailedSignIn, Person
from people.sign_in import end_sign_ins, set_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    counting_hashes,
    every_turn_taken,
    make_person,
    ours,
    weaker,
)

ADA, BEA = "ada@example.org", "bea@example.org"
NO_MATCH = "That email and password don&#x27;t match."


class SignInTestCase(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA, name="Ada")
        self.bea = make_person(BEA)

    def sign_in(self, email, password, ip="192.0.2.1", client=None, **data):
        """A new browser, unless one is given, sends the form."""
        client = client or self.client_class()
        data = {"email": email, "password": password, **data}
        return client.post("/sign-in/", data, REMOTE_ADDR=ip)

    def device(self, email=ADA):
        """A browser signed in to this account."""
        response = self.sign_in(email, RIGHT)
        self.assertSignedIn(response)
        return response.client

    def signed_in_as(self, client):
        """Who the next page takes this browser to be, or None."""
        user = client.get("/").wsgi_request.user
        return user if user.is_authenticated else None

    def assertSignedIn(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(self.signed_in_as(response.client))

    def assertNotSignedIn(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.signed_in_as(response.client))


class SignInPageTests(SignInTestCase):
    def test_the_right_password_signs_in(self):
        response = self.sign_in(ADA, RIGHT)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.signed_in_as(response.client), self.ada)

    def test_a_wrong_one_does_not_and_says_so(self):
        response = self.sign_in(ADA, WRONG)
        self.assertNotSignedIn(response)
        self.assertContains(response, NO_MATCH)
        self.assertNotContains(response, WRONG)

    def test_the_form_works_from_a_keyboard_and_a_password_manager(self):
        page = self.client.get("/sign-in/")
        self.assertContains(page, "<title>Sign in – bunnyarchives</title>")
        self.assertContains(page, '<label for="email">Email</label>')
        self.assertContains(page, '<label for="password">Password</label>')
        self.assertContains(page, 'autocomplete="username"')
        self.assertContains(page, 'autocomplete="current-password"')
        self.assertContains(page, '<button type="submit">Sign in</button>')
        self.assertIn("no-store", page["Cache-Control"])

    def test_the_password_is_taken_exactly_as_typed(self):
        set_password(self.ada, "  spaces round a password  ", by=SYSTEM)
        self.assertNotSignedIn(self.sign_in(ADA, "spaces round a password"))
        self.assertSignedIn(self.sign_in(ADA, "  spaces round a password  "))

    def test_five_wrong_tries_lock_this_account_from_this_address(self):
        for _ in range(5):
            self.sign_in("ada@example.org", "wrong", ip="192.0.2.1")
        self.assertContains(self.sign_in("ada@example.org", RIGHT, ip="192.0.2.1"), "15 minutes")
        self.assertSignedIn(self.sign_in("ada@example.org", RIGHT, ip="192.0.2.2"))
        self.assertSignedIn(self.sign_in("bea@example.org", RIGHT, ip="192.0.2.1"))

    def test_a_forwarded_address_is_not_believed(self):
        for last in range(5):
            self.client.post(
                "/sign-in/",
                {"email": ADA, "password": WRONG},
                REMOTE_ADDR="192.0.2.1",
                HTTP_X_FORWARDED_FOR=f"198.51.100.{last}",
            )
        self.assertContains(self.sign_in(ADA, RIGHT), "15 minutes")

    def test_the_lock_ends_after_15_minutes(self):
        start = timezone.now()
        with at(start):
            for _ in range(5):
                self.sign_in(ADA, WRONG)
        with at(start + datetime.timedelta(minutes=14, seconds=59)):
            response = self.sign_in(ADA, RIGHT)
            self.assertNotSignedIn(response)
            self.assertContains(response, "15 minutes")
        with at(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assertSignedIn(self.sign_in(ADA, RIGHT))

    def test_unknown_email_looks_the_same(self):
        def look(email):
            """What six wrong tries show, with what differs for every request taken out."""
            seen = []
            for _ in range(6):
                with counting_hashes() as worked_out:
                    response = self.sign_in(email, WRONG)
                page = response.content.decode().replace(email, "EMAIL")
                page = re.sub(r'name="csrfmiddlewaretoken" value="\w+"', "TOKEN", page)
                seen.append((response.status_code, page, len(worked_out)))
            return seen

        known, unknown = look(ADA), look("nobody@example.org")
        self.assertEqual(known, unknown)
        self.assertEqual([hashes for _, _, hashes in known], [1, 1, 1, 1, 1, 0])
        self.assertIn("15 minutes", known[-1][1])

    def test_capitals_and_spaces_reach_the_same_account_and_count(self):
        self.assertSignedIn(self.sign_in(" Ada@Example.org ", RIGHT))
        for email in (ADA, "ADA@example.org", " ada@example.org", "Ada@Example.org ", ADA):
            self.sign_in(email, WRONG)
        self.assertContains(self.sign_in(" Ada@Example.org ", RIGHT), "15 minutes")

    def test_ipv6_neighbours_count_as_one_address(self):
        for last in range(1, 6):
            self.sign_in(ADA, WRONG, ip=f"2001:db8:1:2::{last}")
        self.assertContains(self.sign_in(ADA, RIGHT, ip="2001:db8:1:2:ffff::1"), "15 minutes")
        self.assertSignedIn(self.sign_in(ADA, RIGHT, ip="2001:db8:1:3::1"))

    def test_finishing_a_sign_in_clears_the_count(self):
        for _ in range(4):
            self.sign_in(ADA, WRONG)
        self.assertSignedIn(self.sign_in(ADA, RIGHT))
        self.assertFalse(FailedSignIn.objects.exists())

    def test_deleted_account_cannot_sign_in(self):
        device = self.device()
        save(Delete(self.ada), by=SYSTEM)
        self.assertIsNone(self.signed_in_as(device))  # at once
        response = self.sign_in(ADA, RIGHT)
        self.assertNotSignedIn(response)
        self.assertContains(response, NO_MATCH)

    def test_next_address_must_be_ours(self):
        for elsewhere in (
            "https://example.com",
            "//example.com/",
            "/\\example.com",
            "https:example.com",
            "javascript:alert(1)",
            "http://testserver.example.com/",
        ):
            with self.subTest(elsewhere):
                response = self.sign_in(ADA, RIGHT, next=elsewhere)
                self.assertRedirects(response, "/", fetch_redirect_response=False)
                asked = self.client.post(
                    f"/sign-in/?next={elsewhere}", {"email": ADA, "password": RIGHT}
                )
                self.assertRedirects(asked, "/", fetch_redirect_response=False)
                self.assertNotContains(
                    self.client.get("/sign-in/", {"next": elsewhere}), "example.com"
                )

    def test_our_own_next_address_is_followed_even_after_a_wrong_try(self):
        self.assertContains(
            self.client.get("/sign-in/?next=/somewhere/"),
            '<input type="hidden" name="next" value="/somewhere/">',
        )
        self.assertContains(
            self.sign_in(ADA, WRONG, next="/somewhere/"),
            '<input type="hidden" name="next" value="/somewhere/">',
        )
        response = self.sign_in(ADA, RIGHT, next="/somewhere/")
        self.assertRedirects(response, "/somewhere/", fetch_redirect_response=False)

    def test_the_forms_need_the_token_that_stops_other_sites_sending_them(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.sign_in(ADA, RIGHT, client=client).status_code, 403)
        self.assertEqual(client.post("/sign-out/").status_code, 403)

    def test_an_upgraded_hash_leaves_the_new_sign_in_standing(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
        with ours:
            device = self.device()
            self.assertEqual(self.signed_in_as(device), self.ada)
        self.assertIn("m=102400", Person.objects.get(pk=self.ada.pk).password)


class BusyTests(SignInTestCase):
    def test_busy_is_answered_the_same_whether_or_not_the_account_exists(self):
        def look(email, password):
            with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
                response = self.sign_in(email, password)
            page = response.content.decode().replace(email, "EMAIL")
            page = re.sub(r'name="csrfmiddlewaretoken" value="\w+"', "TOKEN", page)
            return response.status_code, page

        known = look(ADA, RIGHT)
        self.assertEqual(known, look("nobody@example.org", WRONG))
        self.assertEqual(known, look(ADA, WRONG))
        self.assertEqual(known[0], 503)
        self.assertIn("The site is busy just now. Wait a moment, then try again.", known[1])
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertSignedIn(self.sign_in(ADA, RIGHT))


class LongEmailPageTests(SignInTestCase):
    def test_an_over_long_email_is_not_sent_back(self):
        response = self.sign_in("x" * 400_000, WRONG)
        self.assertContains(response, NO_MATCH)
        self.assertNotContains(response, "x" * 255)
        self.assertLess(len(response.content), 5_000)
        self.assertEqual(FailedSignIn.objects.count(), 1)

    def test_the_box_takes_no_more_than_an_account_can_have(self):
        self.assertContains(self.client.get("/sign-in/"), 'maxlength="254"')


class NotKeptByTheBrowserTests(SignInTestCase):
    def assert_no_store(self, response):
        self.assertIn("no-store", response.get("Cache-Control", ""))

    def test_nothing_sent_to_a_signed_in_person_may_be_stored(self):
        device = self.device()
        self.assert_no_store(device.get("/"))
        self.assert_no_store(device.get("/no-such-page/"))
        self.assert_no_store(device.get("/sign-out/"))  # refused, still to a signed-in person
        self.assert_no_store(device.post("/sign-out/"))

    def test_nor_what_is_sent_as_someone_signs_in(self):
        self.assert_no_store(self.sign_in(ADA, RIGHT))

    def test_an_error_page_for_a_signed_in_person(self):
        device = self.device()
        device.raise_request_exception = False
        with (
            mock.patch("core.views.home.render", side_effect=RuntimeError("broke")),
            self.assertLogs("django.request", "ERROR"),
        ):
            response = device.get("/")
        self.assertEqual(response.status_code, 500)
        self.assert_no_store(response)

    def test_our_files_may_still_be_kept(self):
        response = self.device().get("/static/site.css")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("no-store", response.get("Cache-Control", ""))


class SignOutTests(SignInTestCase):
    def test_each_page_shows_who_is_signed_in_with_a_button_to_sign_out(self):
        self.assertContains(self.client.get("/"), '<a href="/sign-in/">Sign in</a>')
        page = self.device().get("/")
        self.assertContains(page, '<summary><span class="unseen">Signed in as </span>Ada</summary>')
        self.assertContains(page, '<form method="post" action="/sign-out/">')
        self.assertContains(page, '<button type="submit">Sign out</button>')
        summary = f'<summary><span class="unseen">Signed in as </span>{BEA}</summary>'
        self.assertContains(self.device(BEA).get("/"), summary)  # no name yet

    def test_sign_out(self):
        device, other = self.device(), self.device()
        response = device.post("/sign-out/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertIsNone(self.signed_in_as(device))
        self.assertEqual(self.signed_in_as(other), self.ada)

    def test_a_link_cannot_sign_you_out(self):
        device = self.device()
        self.assertEqual(device.get("/sign-out/").status_code, 405)
        self.assertEqual(self.signed_in_as(device), self.ada)


class HowLongTests(SignInTestCase):
    # Each page renews the session, so only our own limit can end it.
    @override_settings(SESSION_SAVE_EVERY_REQUEST=True)
    def test_sign_in_ends_after_28_days_even_if_used_daily(self):
        day = datetime.timedelta(days=1)
        start = timezone.now()
        with at(start):
            device = self.device()
        for days in range(1, 28):
            with at(start + days * day):
                self.assertEqual(self.signed_in_as(device), self.ada, days)
        with at(start + 28 * day - datetime.timedelta(minutes=1)):
            self.assertEqual(self.signed_in_as(device), self.ada)
        with at(start + 28 * day + datetime.timedelta(minutes=1)):
            self.assertIsNone(self.signed_in_as(device))

    def test_the_browser_keeps_the_sign_in_for_28_days(self):
        self.assertEqual(settings.SIGN_IN_LASTS, datetime.timedelta(days=28))
        cookie = self.sign_in(ADA, RIGHT).cookies["sessionid"]
        self.assertEqual(cookie["max-age"], 28 * 24 * 60 * 60)

    def test_end_sign_ins_signs_out_every_device_at_once(self):
        first, second, hers = self.device(), self.device(), self.device(BEA)
        end_sign_ins(self.ada, by=SYSTEM)
        self.assertIsNone(self.signed_in_as(first))
        self.assertIsNone(self.signed_in_as(second))
        self.assertEqual(self.signed_in_as(hers), self.bea)
        self.assertEqual(self.signed_in_as(self.device()), self.ada)  # signing in again works
        line = Change.objects.filter(record_id=self.ada.pk, part="sign_in_stamp").last()
        self.assertEqual((line.before, line.after), (None, None))

    def test_they_end_over_a_change_dated_days_ahead(self):
        with at(timezone.now() + datetime.timedelta(days=3)):  # as when the clock was wrong
            save(Update(self.ada, {"sign_in_stamp": "as made then"}), by=SYSTEM)
        browser = self.device()
        end_sign_ins(self.ada, by=SYSTEM)
        self.assertNotEqual(Person.objects.get(pk=self.ada.pk).sign_in_stamp, "as made then")
        self.assertIsNone(self.signed_in_as(browser))

    def test_changed_password_ends_other_sign_ins(self):
        first, second, hers = self.device(), self.device(), self.device(BEA)
        set_password(self.ada, "a brand new password", by=SYSTEM)
        self.assertIsNone(self.signed_in_as(first))
        self.assertIsNone(self.signed_in_as(second))
        self.assertEqual(self.signed_in_as(hers), self.bea)

    def test_a_sign_in_that_skipped_finish_sign_in_does_not_count(self):
        self.client.force_login(self.ada)
        self.assertIsNone(self.signed_in_as(self.client))


class NothingSecretGetsOutTests(SignInTestCase):
    def test_log_never_holds_the_password_or_its_hash(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        for name in ("", "django"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.DEBUG)
            # In place of its own handlers, so the error made below isn't printed.
            self.enterContext(mock.patch.object(logger, "handlers", [handler]))
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
        secrets = [RIGHT, WRONG, ADA]
        secrets.append(Person.objects.get(pk=self.ada.pk).password)
        with ours:
            for _ in range(6):
                self.sign_in(ADA, WRONG, ip="192.0.2.9")
            self.device()
            client = Client(raise_request_exception=False)
            with mock.patch("people.sign_in.failures.withdraw", side_effect=RuntimeError("broke")):
                self.assertEqual(self.sign_in(ADA, RIGHT, client=client).status_code, 500)
        secrets.append(Person.objects.get(pk=self.ada.pk).password)
        secrets.append(self.ada.sign_in_stamp)
        self.assertIn("RuntimeError: broke", output.getvalue())  # so we are listening

        change_log = str(list(Change.objects.exclude(part="email").values()))
        tries = str(list(FailedSignIn.objects.values()))
        for where in (output.getvalue(), change_log, tries):
            for secret in secrets:
                self.assertNotIn(secret, where)

    def test_an_error_report_shows_neither_password_nor_email(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        client = Client(raise_request_exception=False)
        with (
            mock.patch(
                "django.contrib.auth.hashers.MD5PasswordHasher.verify",
                side_effect=RuntimeError("broke"),
            ),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.sign_in(ADA, "a password to hide", client=client)
        self.assertIn("RuntimeError", reports[0])
        self.assertNotIn("a password to hide", reports[0])
        self.assertNotIn(ADA, reports[0])
