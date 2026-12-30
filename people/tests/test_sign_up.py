"""The sign-up page."""

import re
import sys
import time
from unittest import mock

from django.core.signals import got_request_exception
from django.db import IntegrityError
from django.test import Client
from django.utils.html import escape
from django.views.debug import ExceptionReporter

from core.models import Change
from core.policies import change, get
from core.save import SYSTEM, Delete, save
from core.testing import BunnyTestCase
from people.models import FailedSignIn, Person
from people.sign_up import sign_up, sign_up_is_open
from people.tests.helpers import (
    RIGHT,
    counting_hashes,
    every_turn_taken,
    make_person,
    open_sign_up,
)

ADA, NEW = "ada@example.org", "new@example.org"
CHOSEN = "a made up passphrase"
ANSWER = "If this email is new here, your account is ready. Sign in to continue."
TOO_SHORT = "This password is too short. It must contain at least 12 characters."
TOO_COMMON = "This password is too common."
CONTROL = "A name can't have tabs, line breaks or other control characters in it."
DIRECTION = "A name can't have characters that turn the direction of writing round."
UNSEEN = "A name needs at least one letter, number or symbol that can be seen."


class SignUpTestCase(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA, name="Ada")

    def sign_up(self, email, password=CHOSEN, name="Cy", client=None, again=None):
        """A new browser, unless one is given, sends the form."""
        client = client or self.client_class()
        data = {"name": name, "email": email, "password": password}
        data["password_again"] = password if again is None else again
        return client.post("/sign-up/", data)

    def stored(self, person):
        return Person.all_objects.values_list("name", "email", "password").get(pk=person.pk)

    def assert_no_account_was_made(self):
        self.assertEqual(Person.all_objects.count(), 1)


class SignUpTests(SignUpTestCase):
    def setUp(self):
        super().setUp()
        open_sign_up()

    def test_a_new_email_gets_an_account_it_can_sign_in_to(self):
        response = self.sign_up("  New@Example.org ", name=" Cy ")
        self.assertContains(response, ANSWER)
        person = Person.objects.get(email=NEW)
        self.assertEqual((person.name, person.must_change_password), ("Cy", False))
        signed_in = self.client.post("/sign-in/", {"email": NEW, "password": CHOSEN})
        self.assertRedirects(signed_in, "/", fetch_redirect_response=False)

    def test_the_log_has_it_in_the_new_persons_own_name_without_the_password(self):
        self.sign_up(NEW)
        person = Person.objects.get(email=NEW)
        lines = Change.objects.filter(record_id=person.pk)
        self.assertTrue(lines)
        self.assertEqual({line.actor_id for line in lines}, {person.pk})
        self.assertEqual(person.created_by, person.pk)
        log = str(list(Change.objects.values()))
        for secret in (CHOSEN, person.password, person.sign_in_stamp):
            self.assertNotIn(secret, log)

    def test_known_and_new_emails_get_the_same_answer(self):
        # The Expires header is the time by this clock. Held still, every header can be compared.
        with mock.patch("time.time", return_value=time.time()):
            new, known = self.sign_up(NEW), self.sign_up(ADA)
        self.assertEqual((new.status_code, new.content), (known.status_code, known.content))
        self.assertEqual(dict(new.headers), dict(known.headers))
        self.assertEqual((new.cookies.output(), known.cookies.output()), ("", ""))
        self.assertContains(known, ANSWER)
        self.assertEqual(Person.all_objects.filter(email=ADA).count(), 1)

    def test_a_hash_is_worked_out_in_both_cases(self):
        for email in (NEW, ADA):
            with self.subTest(email), counting_hashes() as worked_out:
                self.sign_up(email)
            self.assertEqual(len(worked_out), 1)

    def test_known_email_does_not_change_the_account(self):
        before = self.stored(self.ada)
        self.sign_up(" ADA@example.org ", name="Not Ada")
        self.assertEqual(self.stored(self.ada), before)
        self.assert_no_account_was_made()

    def test_email_of_a_deleted_account_gets_the_same_answer(self):
        save(Delete(self.ada), by=SYSTEM)
        before = self.stored(self.ada)
        deleted, new = self.sign_up(ADA), self.sign_up(NEW)
        self.assertEqual((deleted.status_code, deleted.content), (new.status_code, new.content))
        self.assertEqual(self.stored(self.ada), before)
        self.assertEqual(Person.all_objects.filter(email=ADA).count(), 1)

    def test_two_sign_ups_at_once_get_the_same_answer(self):
        def beaten_to_it(*ops, by):
            make_person(NEW, name="First")
            save(*ops, by=by)

        with mock.patch("people.sign_up.save", side_effect=beaten_to_it):
            response = self.sign_up(NEW)
        self.assertContains(response, ANSWER)
        self.assertEqual(Person.all_objects.get(email=NEW).name, "First")

    def test_another_database_fault_is_not_hidden(self):
        fault = mock.patch("people.sign_up.save", side_effect=IntegrityError("broke"))
        with fault, self.assertRaisesMessage(IntegrityError, "broke"):
            self.sign_up(NEW)

    def test_sign_up_does_not_sign_you_in(self):  # that would give the answer away
        response = self.sign_up(NEW)
        self.assertFalse(response.client.get("/").wsgi_request.user.is_authenticated)
        self.assertNotIn("sessionid", response.cookies)

    def test_short_and_common_passwords_are_refused_with_a_reason(self):
        for password, reason in (("elevenchars", TOO_SHORT), ("qwerty123456", TOO_COMMON)):
            for email in (NEW, ADA):
                with self.subTest(password=password, email=email):
                    with counting_hashes() as worked_out:
                        response = self.sign_up(email, password=password)
                    self.assertContains(response, reason)
                    self.assertNotContains(response, ANSWER)
                    self.assertNotContains(response, password)
                    self.assertEqual(len(worked_out), 0)
        self.assert_no_account_was_made()

    def test_the_password_checked_is_the_one_that_will_be_stored(self):
        for password, reason in (
            ("e\u0301" * 11, TOO_SHORT),  # 22 characters as typed, 11 once tidied
            ("\uff51\uff57\uff45\uff52\uff54\uff59123456", TOO_COMMON),  # wide letters
            ("x" * 201, "A password can be 200 characters at the most."),
        ):
            with self.subTest(reason):
                self.assertContains(self.sign_up(NEW, password=password), reason)
        self.assert_no_account_was_made()

    def test_twelve_characters_are_enough(self):
        self.assertContains(self.sign_up(NEW, password="zq7 zq7 zq7 "), ANSWER)
        person = Person.objects.get(email=NEW)
        self.assertTrue(person.check_password("zq7 zq7 zq7 "))  # spaces and all

    def assert_name_refused(self, name, reason):
        with self.subTest(ascii(name)):
            self.assertContains(self.sign_up(NEW, name=name), escape(reason))
            self.assert_no_account_was_made()

    def test_control_characters_in_a_name_are_refused(self):
        for name in (
            "a\r\nb",
            "a\rb",
            "a\nb",
            "a\tb",
            "a\x07b",
            "a\x85b",
            "a\x7fb",
            "a\u2028b",  # the two other characters that end a line
            "a\u2029b",
        ):
            self.assert_name_refused(name, CONTROL)
        for name in ("Cy\n", "\tCy", "Cy\x1c"):  # at an end they are not quietly trimmed
            self.assert_name_refused(name, CONTROL)

    def test_characters_that_turn_writing_round_are_refused(self):
        for number in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)):
            self.assert_name_refused(f"Cy{chr(number)}dy", DIRECTION)

    def test_a_name_with_nothing_to_see_is_refused(self):
        for name in (
            "\u200b",  # a zero-width space
            "\u200d\u200c\ufeff",
            "   ",
            "\u3164",  # a letter that shows as a blank
            "\u2800",  # a symbol that does
            "\u034f\ufe0f",  # marks with nothing to sit on
        ):
            self.assert_name_refused(name, UNSEEN)

    def test_other_characters_in_a_real_name_are_kept(self):
        names = [
            "\u0639\u0644\u06cc\u200c\u0631\u0636\u0627",  # with a zero-width non-joiner
            "Cy \U0001f469\u200d\U0001f680",  # with a zero-width joiner
            "Zo\u00eb O\u2019Brien-Lee",
            "\u200fCy",  # a mark of direction, which turns nothing round
            "7",
        ]
        for number, name in enumerate(names):
            with self.subTest(ascii(name)):
                email = f"n{number}@example.org"
                self.assertContains(self.sign_up(email, name=name), ANSWER)
                self.assertEqual(Person.objects.get(email=email).name, name)

    def test_an_email_no_account_could_have_is_refused(self):
        for email in (
            "not an address",
            "\u0130@example.org",  # passes as typed, but not in small letters
            "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 58, "org"]),  # 255
        ):
            with self.subTest(email[:20]):
                response = self.sign_up(email)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'class="errorlist"')
                self.assertNotContains(response, ANSWER)
        self.assert_no_account_was_made()

    def test_every_box_has_to_be_filled_in(self):
        for missing in ("name", "email", "password", "password_again"):
            data = {"name": "Cy", "email": NEW, "password": CHOSEN, "password_again": CHOSEN}
            data[missing] = ""
            with self.subTest(missing):
                response = self.client.post("/sign-up/", data)
                self.assertContains(response, "This field is required.")
        self.assert_no_account_was_made()

    def test_busy_is_answered_the_same_whether_or_not_the_account_exists(self):
        def look(email):
            with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
                response = self.sign_up(email)
            self.assertContains(response, "The site is busy just now.", status_code=503)
            page = response.content.decode().replace(email, "EMAIL")
            return re.sub(r'name="csrfmiddlewaretoken" value="\w+"', "TOKEN", page)

        self.assertEqual(look(ADA), look(NEW))
        self.assert_no_account_was_made()

    def test_the_password_is_typed_twice(self):
        mismatch = "The two passwords don&#x27;t match. Type the same one in both boxes."
        for email in (NEW, ADA):  # the answer mustn't tell which of them has an account
            for again in (CHOSEN + " ", CHOSEN.capitalize(), "x" * 900):
                with self.subTest(email=email, again=again[:30]), counting_hashes() as hashes:
                    response = self.sign_up(email, again=again)
                    self.assertContains(response, mismatch)
                    self.assertNotContains(response, ANSWER)
                    self.assertNotContains(response, CHOSEN)  # neither box is filled in again
                    self.assertEqual(hashes, [])
        self.assert_no_account_was_made()
        wide = CHOSEN.replace("m", "\uff4d")  # the same once tidied
        self.assertContains(self.sign_up(NEW, again=wide), ANSWER)

    def test_the_form_works_from_a_keyboard_and_a_password_manager(self):
        page = self.client.get("/sign-up/")
        self.assertContains(page, "<title>Sign up – bunnyarchives</title>")
        self.assertContains(page, 'autocomplete="new-password"', count=2)
        for name, label in (
            ("name", "Name"),
            ("email", "Email"),
            ("password", "Password"),
            ("password_again", "Password again"),
        ):
            self.assertContains(page, f'<label for="id_{name}">{label}</label>')
        self.assertContains(page, 'autocomplete="username"')
        self.assertContains(page, 'autocomplete="new-password"')
        self.assertContains(page, '<button type="submit">Sign up</button>')
        self.assertIn("no-store", page["Cache-Control"])

    def test_the_form_needs_the_token_that_stops_other_sites_sending_it(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.sign_up(NEW, client=client).status_code, 403)
        self.assert_no_account_was_made()

    def test_the_sign_in_page_links_to_it(self):
        self.assertContains(self.client.get("/sign-in/"), 'href="/sign-up/"')

    def test_an_error_report_shows_neither_password_nor_email(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        client = Client(raise_request_exception=False)
        # While the form is checked, and while the account is saved.
        for broken in ("people.forms.validate_password", "people.sign_up.save"):
            with (
                self.subTest(broken),
                mock.patch(broken, side_effect=RuntimeError("broke")),
                self.assertLogs("django.request", "ERROR"),
            ):
                self.sign_up(NEW, password="a password to hide", client=client)
                self.assertIn("RuntimeError", reports[-1])
                self.assertNotIn("a password to hide", reports[-1])
                self.assertNotIn(NEW, reports[-1])
        self.assertEqual(len(reports), 2)


class ClosedSignUpTests(SignUpTestCase):
    def test_sign_up_follows_p30(self):
        self.assertIs(get("new-registration"), False)
        self.assertFalse(sign_up_is_open())
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        change("new-registration", True, by=SYSTEM)
        self.assertTrue(sign_up_is_open())
        self.assertEqual(self.client.get("/sign-up/").status_code, 200)
        self.assertContains(self.client.get("/sign-in/"), 'href="/sign-up/"')
        change("new-registration", False, by=SYSTEM)
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        self.assertNotContains(self.client.get("/sign-in/"), "/sign-up/")

    def test_turned_off_while_a_password_is_being_hashed_makes_no_account(self):
        change("new-registration", True, by=SYSTEM)

        def turned_off():
            change("new-registration", False, by=SYSTEM)

        with counting_hashes(during=turned_off):
            self.assertEqual(self.sign_up(NEW).status_code, 404)
        self.assert_no_account_was_made()

    def test_closed_sign_up_creates_nothing(self):
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        with counting_hashes() as worked_out:
            for email in (NEW, ADA):
                self.assertEqual(self.sign_up(email).status_code, 404)
        self.assertEqual(len(worked_out), 0)
        self.assert_no_account_was_made()
        self.assertFalse(FailedSignIn.objects.exists())

    def test_nothing_links_to_it(self):
        signed_in = self.client_class()
        signed_in.post("/sign-in/", {"email": ADA, "password": RIGHT})
        for page in (
            self.client.get("/"),
            self.client.get("/sign-in/"),
            signed_in.get("/"),
            signed_in.get("/sign-in/"),
        ):
            self.assertNotContains(page, "sign-up")
