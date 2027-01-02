"""The sign-up page, and the link it sends: no account is made until that is opened."""

import datetime
import re
import os
import sys
import threading
import time
from unittest import mock

from django.core.signals import got_request_exception
from django.db import connection
from django.test import Client
from django.utils import timezone
from django.utils.html import escape
from django.views.debug import ExceptionReporter

from core import ops
from core.models import Change
from core.policies import change, get
from core.save import SYSTEM, Delete, Purge, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from mail import queue
from mail.models import Email
from people import asking, links, sign_up
from people.models import FailedSignIn, Person, SecretLink
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    counting_hashes,
    emails_to,
    every_turn_taken,
    link_in,
    make_person,
    meanwhile,
    open_sign_up,
    set_up_email,
)

ADA, NEW = "ada@example.org", "new@example.org"
CHOSEN = "a made up passphrase"
THEIRS = "somebody elses passphrase"
ANSWER = "We've sent an email to the address you gave."
MADE = "Your account has been made."
HAS_ACCOUNT = "There is already an account with this email address"
CLOSED = "Sign-up is closed just now, so no account was made."
NO_GOOD = "This link doesn't work."
NOT_THAT = "That isn&#x27;t the password chosen when this link was asked for."
WAIT = "Too many tries have come from here. Wait an hour, then try again."
LOCKED = "Too many wrong tries."
NEW_NAME = "That name can't be used any more."
TOO_SHORT = "This password is too short. It must contain at least 12 characters."
TOO_COMMON = "This password is too common."
CONTROL = "A name can't have tabs, line breaks or other control characters in it."
DIRECTION = "A name can't have characters that turn the direction of writing round."
UNSEEN = "A name needs at least one letter, number or symbol that can be seen."
HOUR = datetime.timedelta(hours=1)
SECOND = datetime.timedelta(seconds=1)


class SignUpTestCase(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA, name="Ada")

    def sign_up(self, email, password=CHOSEN, name="Cy", client=None, again=None, ip=None):
        """A new browser, unless one is given, sends the form. Each from its own internet
        address, unless told, so that the limit on one address is met only where tested.
        """
        client = client or self.client_class()
        data = {"name": name, "email": email, "password": password}
        data["password_again"] = password if again is None else again
        self.sent = getattr(self, "sent", 0) + 1
        ip = ip or f"192.0.2.{self.sent % 250}"
        return client.post("/sign-up/", data, REMOTE_ADDR=ip)

    def link_to(self, address):
        return link_in(emails_to(address)[-1])

    def press(self, path, password=CHOSEN, client=None):
        return (client or self.client_class()).post(path, {"password": password})

    def stored(self, person):
        return Person.all_objects.values_list("name", "email", "password").get(pk=person.pk)

    def assert_no_account_was_made(self):
        self.assertEqual(Person.all_objects.count(), 1)

    def assert_dead(self, response):
        self.assertContains(response, NO_GOOD, status_code=404)


class SignUpTests(SignUpTestCase):
    def setUp(self):
        super().setUp()
        open_sign_up(self)

    def test_signing_up_makes_no_account_until_the_link_is_opened(self):
        response = self.sign_up("  New@Example.org ", name=" Cy ")
        self.assertContains(response, ANSWER)
        self.assert_no_account_was_made()
        (email,) = emails_to(NEW)
        self.assertEqual((email.kind, email.person_id), ("sign-up", None))
        self.assertEqual(queue.kind_label(email.kind), "Finish signing up")
        link = SecretLink.objects.get()
        self.assertEqual(email.useless_after, link.ends_at)
        # Why it was sent, and what to do if it wasn't asked for. Nothing that was typed but
        # the address, as anyone can have an email sent to anyone.
        self.assertIn("asked to sign up to bunnyarchives", email.body)
        self.assertIn("didn't ask", email.body)
        self.assertNotIn("Cy", email.subject + email.body)
        secret = link_in(email).split("/")[2]
        self.assertNotIn(secret, email.subject + email.body + str(Change.objects.values()))

        path = self.link_to(NEW)
        scanner = Client()
        for method in (scanner.get, scanner.head, scanner.get, scanner.head):
            self.assertEqual(method(path).status_code, 200)
        self.assert_no_account_was_made()
        page = scanner.get(path)
        self.assertContains(page, NEW)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(page["Referrer-Policy"], "strict-origin")  # see test_confirming

        client = Client()
        made = self.press(path, client=client)
        self.assertContains(made, MADE)
        self.assertFalse(client.get("/").wsgi_request.user.is_authenticated)
        person = Person.objects.get(email=NEW)
        self.assertEqual(
            (person.name, person.email_unconfirmed, person.must_change_password),
            ("Cy", False, False),
        )
        signed_in = client.post("/sign-in/", {"email": NEW, "password": CHOSEN})
        self.assertRedirects(signed_in, "/", fetch_redirect_response=False)

    def test_the_log_has_it_in_the_new_persons_own_name_without_the_password(self):
        self.sign_up(NEW)
        self.press(self.link_to(NEW))
        person = Person.objects.get(email=NEW)
        lines = Change.objects.filter(record_id=person.pk)
        self.assertTrue(lines)
        self.assertEqual({line.actor_id for line in lines}, {person.pk})
        self.assertEqual(person.created_by, person.pk)
        log = str(list(Change.objects.values()))
        for secret in (CHOSEN, person.password, person.sign_in_stamp):
            self.assertNotIn(secret, log)
        # And nothing typed stays behind with the used link.
        self.assertEqual(SecretLink.objects.values_list("name", "password_hash").get(), ("", ""))

    def test_signing_up_says_the_same_for_a_known_address(self):
        # The Expires header is the time by this clock. Held still, every header can be compared.
        with mock.patch("time.time", return_value=time.time()):
            new, known = self.sign_up(NEW), self.sign_up(ADA)
        self.assertEqual((new.status_code, new.content), (known.status_code, known.content))
        self.assertEqual(dict(new.headers), dict(known.headers))
        self.assertEqual((new.cookies.output(), known.cookies.output()), ("", ""))
        self.assertContains(known, ANSWER)
        self.assertEqual((len(emails_to(NEW)), len(emails_to(ADA))), (1, 1))

    def test_and_does_the_same_work(self):
        from django.test.utils import CaptureQueriesContext

        done = {}
        for email in (NEW, ADA):
            with counting_hashes() as worked_out, CaptureQueriesContext(connection) as queries:
                self.sign_up(email)
            # The statements run, without the values in them.
            done[email] = (
                len(worked_out),
                [query["sql"].split()[0] + self.table(query["sql"]) for query in queries],
            )
        self.assertEqual(done[NEW], done[ADA])
        self.assertEqual(done[NEW][0], 1)

    def table(self, sql):
        found = re.search(r'(?:FROM|INTO|UPDATE) "(\w+)"', sql)
        return f" {found[1]}" if found else ""

    def test_a_known_address_is_told_it_has_an_account(self):
        before = self.stored(self.ada)
        self.sign_up(" ADA@example.org ", name="Not Ada")
        (email,) = emails_to(ADA)
        self.assertEqual(queue.kind_label(email.kind), "Already has an account")
        self.assertIn("already an account", email.body)
        self.assertIn("/sign-in/", email.body)
        self.assertIn("ignore this email", email.body)
        self.assertEqual(email.link, "")
        self.assertNotIn(queue.LINK, email.body)
        self.assertNotIn("Not Ada", email.body + email.subject)
        self.assertEqual(self.stored(self.ada), before)
        self.assert_no_account_was_made()
        # Nothing of what was typed is kept.
        self.assertEqual(SecretLink.objects.values_list("name", "password_hash").get(), ("", ""))

    def test_the_email_of_a_deleted_account_gets_the_same_answer(self):
        save(Delete(self.ada), by=SYSTEM)
        before = self.stored(self.ada)
        deleted, new = self.sign_up(ADA), self.sign_up(NEW)
        self.assertEqual((deleted.status_code, deleted.content), (new.status_code, new.content))
        self.assertEqual(self.stored(self.ada), before)
        self.assertEqual(emails_to(ADA)[0].link, "")

    def test_an_erased_address_is_a_new_one(self):
        save(Purge(self.ada, ("email",)), by=SYSTEM)
        self.sign_up(ADA)
        self.assertContains(self.press(self.link_to(ADA)), MADE)

    def test_two_sign_ups_with_one_address(self):
        """The first link opened, with the password typed for it, wins."""
        answers = [self.sign_up(NEW), self.sign_up(NEW, password=THEIRS, name="Dee")]
        self.assertEqual(answers[0].content, answers[1].content)
        first, second = (link_in(email) for email in emails_to(NEW))
        self.assertContains(self.press(first), MADE)
        for response in (Client().get(second), self.press(second, THEIRS)):
            self.assertContains(response, HAS_ACCOUNT)
            self.assertContains(response, 'href="/sign-in/"')
            self.assertNotContains(response, "<button type=\"submit\">Make")
        person = Person.objects.get(email=NEW)
        self.assertEqual(person.name, "Cy")
        self.assertTrue(person.check_password(CHOSEN))

    def test_someone_elses_sign_up_cannot_be_finished_without_their_password(self):
        """Or whoever has an address could be made to open an account that another person
        holds the password of.
        """
        self.sign_up(NEW, password=THEIRS, name="Mallory")  # by someone else
        path = self.link_to(NEW)
        response = self.press(path, CHOSEN)
        self.assertContains(response, NOT_THAT)
        self.assertNotContains(response, CHOSEN)
        self.assert_no_account_was_made()
        self.assertContains(Client().post(path), "This field is required.")
        self.assert_no_account_was_made()
        # Their own, asked for since, works.
        self.sign_up(NEW)
        self.assertContains(self.press(self.link_to(NEW)), MADE)
        self.assertTrue(Person.objects.get(email=NEW).check_password(CHOSEN))

    def test_wrong_passwords_on_a_link_are_counted_like_sign_in_tries(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        for _ in range(5):
            self.assertContains(self.press(path, WRONG), NOT_THAT)
        self.assertContains(self.press(path), LOCKED)
        self.assert_no_account_was_made()
        with at(timezone.now() + datetime.timedelta(minutes=16)):
            self.assertContains(self.press(path), MADE)
        self.assertFalse(FailedSignIn.objects.filter(at__gt=timezone.now() + HOUR).exists())

    def test_a_link_works_once_and_not_after_it_ends(self):
        self.sign_up(NEW)
        self.sign_up("late@example.org")
        path, late = self.link_to(NEW), self.link_to("late@example.org")
        self.press(path)
        with at(timezone.now() + datetime.timedelta(days=1) + SECOND):
            answers = [
                Client().get(path),
                self.press(path),
                Client().get(late),
                self.press(late),
                Client().get("/sign-up/made-up-secret/"),
                self.press("/sign-up/made-up-secret/"),
            ]
        for response in answers:
            self.assert_dead(response)
        self.assertEqual(len({response.content for response in answers}), 1)
        self.assertEqual(Person.all_objects.count(), 2)

    def test_two_presses_at_once_make_one_account(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)

        def the_other():
            self.assertContains(self.press(path), MADE)

        # While the first press's password is being checked, before it writes anything.
        with meanwhile(sign_up, "_matches", the_other):
            response = self.press(path)
        self.assert_dead(response)
        self.assertEqual(Person.all_objects.filter(email=NEW).count(), 1)

    def test_a_link_opened_after_sign_up_is_closed_makes_none(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        change("new-registration", False, by=SYSTEM)
        for response in (Client().get(path), self.press(path)):
            self.assertContains(response, CLOSED)
        self.assert_no_account_was_made()
        change("new-registration", True, by=SYSTEM)  # which leaves the link as it was
        self.assertContains(self.press(path), MADE)

    def test_closed_while_the_password_is_checked(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        closing = lambda: change("new-registration", False, by=SYSTEM)
        with meanwhile(sign_up, "_matches", closing):
            self.assertContains(self.press(path), CLOSED)
        self.assert_no_account_was_made()

    def test_a_link_still_works_once_email_is_switched_off(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        ops.change("email-address", "", by=SYSTEM)
        self.assertEqual(Client().get("/sign-up/").status_code, 404)  # no more are sent
        self.assertContains(self.press(path), MADE)

    def test_the_address_got_an_account_before_the_link_was_opened(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        make_person(NEW, name="First")
        self.assertContains(Client().get(path), HAS_ACCOUNT)
        self.assertContains(self.press(path), HAS_ACCOUNT)
        self.assertEqual(Person.all_objects.get(email=NEW).name, "First")

    def test_it_got_one_while_the_password_was_checked(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        with meanwhile(sign_up, "_matches", lambda: make_person(NEW, name="First")):
            self.assertContains(self.press(path), HAS_ACCOUNT)
        self.assertEqual(Person.all_objects.get(email=NEW).name, "First")

    def test_the_name_is_checked_again_when_the_account_is_made(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        SecretLink.objects.update(name="a\tb")  # as if the rule had become stricter
        self.assertContains(self.press(path), NEW_NAME)
        self.assert_no_account_was_made()

    def test_while_signed_in_as_someone_else(self):
        self.sign_up(NEW)
        client = Client()
        client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        self.assertContains(self.press(self.link_to(NEW), client=client), MADE)
        self.assertEqual(client.get("/").wsgi_request.user.email, ADA)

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
        self.assertFalse(Email.objects.exists())
        self.assertFalse(SecretLink.objects.exists())

    def test_the_password_checked_is_the_one_that_will_be_stored(self):
        for password, reason in (
            ("e\u0301" * 11, TOO_SHORT),  # 22 characters as typed, 11 once tidied
            ("\uff51\uff57\uff45\uff52\uff54\uff59123456", TOO_COMMON),  # wide letters
            ("x" * 201, "A password can be 72 characters at the most."),
        ):
            with self.subTest(reason):
                self.assertContains(self.sign_up(NEW, password=password), reason)
        self.assertFalse(Email.objects.exists())

    def test_twelve_characters_are_enough(self):
        self.assertContains(self.sign_up(NEW, password="zq7 kv9 mx4 "), ANSWER)
        self.press(self.link_to(NEW), "zq7 kv9 mx4 ")
        person = Person.objects.get(email=NEW)
        self.assertTrue(person.check_password("zq7 kv9 mx4 "))  # spaces and all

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
                self.press(self.link_to(email))
                self.assertEqual(Person.objects.get(email=email).name, name)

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
        self.assertFalse(Email.objects.exists())
        # Nothing was sent, so nothing counts against either address.
        for email in (ADA, NEW):
            for _ in range(3):
                self.sign_up(email)
            self.assertEqual(len(emails_to(email)), 3)

    def test_a_busy_site_leaves_the_link_good(self):
        self.sign_up(NEW)
        path = self.link_to(NEW)
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            response = self.press(path)
        self.assertContains(response, "The site is busy just now.", status_code=503)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertContains(self.press(path), MADE)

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
        self.assertFalse(Email.objects.exists())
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
        self.assertContains(page, '<button type="submit">Sign up</button>')
        self.assertIn("no-store", page["Cache-Control"])
        self.sign_up(NEW)
        link_page = self.client.get(self.link_to(NEW))
        self.assertContains(link_page, 'autocomplete="username"')
        self.assertContains(link_page, 'autocomplete="current-password"')

    def test_the_forms_need_the_token_that_stops_other_sites_sending_them(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.sign_up(NEW, client=client).status_code, 403)
        self.assertFalse(Email.objects.exists())
        self.sign_up(NEW)
        path = self.link_to(NEW)
        self.assertEqual(self.press(path, client=client).status_code, 403)
        self.assert_no_account_was_made()
        # As a browser sends it: with the token, and saying where the page came from.
        token = client.get(path).context["csrf_token"]
        data = {"password": CHOSEN, "csrfmiddlewaretoken": str(token)}
        response = client.post(path, data, HTTP_ORIGIN="http://testserver")
        self.assertContains(response, MADE)

    def test_the_sign_in_page_links_to_it(self):
        self.assertContains(self.client.get("/sign-in/"), 'href="/sign-up/"')

    def test_an_error_report_shows_neither_password_nor_email(self):
        self.sign_up("other@example.org")
        path = self.link_to("other@example.org")
        secret = path.split("/")[2]
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        client = Client(raise_request_exception=False)
        # While the form is checked, while it is queued, and while the account is saved.
        for broken, send in (
            ("people.forms.validate_password", "form"),
            ("people.sign_up.queue.put", "form"),
            ("people.sign_up.save", "link"),
        ):
            with (
                self.subTest(broken),
                mock.patch(broken, side_effect=RuntimeError("broke")),
                self.assertLogs("django.request", "ERROR") as logged,
            ):
                if send == "form":
                    self.sign_up(NEW, password="a password to hide", client=client)
                    self.assertNotIn("a password to hide", reports[-1])
                    self.assertNotIn(NEW, reports[-1])
                else:
                    self.press(path, client=client)
                    self.assertNotIn(CHOSEN, reports[-1])
                    # The log holds no secret.
                    self.assertNotIn(secret, "\n".join(logged.output))
                self.assertIn("RuntimeError", reports[-1])
        self.assertEqual(len(reports), 3)


class AskingLimitTests(SignUpTestCase):
    def setUp(self):
        super().setUp()
        open_sign_up(self)

    def test_the_eleventh_from_one_internet_address_is_told_to_wait(self):
        start = timezone.now()
        with at(start):
            for number in range(10):
                response = self.sign_up(f"n{number}@example.org", ip="198.51.100.7")
                self.assertContains(response, ANSWER)
            with counting_hashes() as worked_out:
                refused = self.sign_up("n10@example.org", ip="198.51.100.7")
        self.assertContains(refused, WAIT, status_code=429)
        self.assertContains(refused, 'value="n10@example.org"', status_code=429)
        self.assertNotContains(refused, CHOSEN, status_code=429)
        self.assertEqual((worked_out, emails_to("n10@example.org")), ([], []))
        self.assertContains(self.sign_up("n10@example.org", ip="198.51.100.8"), ANSWER)
        with at(start + HOUR + SECOND):
            self.assertContains(self.sign_up("n11@example.org", ip="198.51.100.7"), ANSWER)

    def test_one_ipv6_household_is_one_address(self):
        for number in range(10):
            self.sign_up(f"n{number}@example.org", ip=f"2001:db8:1:2::{number + 1:x}")
        refused = self.sign_up("n10@example.org", ip="2001:db8:1:2:ffff::1")
        self.assertContains(refused, WAIT, status_code=429)
        self.assertContains(self.sign_up("n11@example.org", ip="2001:db8:1:3::1"), ANSWER)

    def test_the_fourth_for_one_email_gets_the_usual_page_and_no_email(self):
        with mock.patch("time.time", return_value=time.time()):
            pages = [
                self.sign_up(typed)
                for typed in (NEW, " NEW@example.org", "New@Example.ORG ", NEW)
            ]
        self.assertEqual({(page.status_code, page.content) for page in pages[:3]},
                         {(pages[3].status_code, pages[3].content)})  # fmt: skip
        self.assertContains(pages[3], ANSWER)
        self.assertEqual(len(emails_to(NEW)), 3)
        self.assertEqual(SecretLink.objects.count(), 3)
        with at(timezone.now() + HOUR + SECOND):
            self.sign_up(NEW)
        self.assertEqual(len(emails_to(NEW)), 4)

    def test_the_fourth_takes_the_same_work(self):
        # Or the time would tell a visitor that others have asked for that address.
        work = []
        for _ in range(4):
            with counting_hashes() as worked_out:
                self.sign_up(NEW)
            work.append(len(worked_out))
        self.assertEqual(work, [work[0]] * 4)
        self.assertGreater(work[0], 0)
        self.assertEqual(len(emails_to(NEW)), 3)

    def test_a_busy_site_gives_back_no_count_that_it_never_made(self):
        for _ in range(3):
            self.sign_up(NEW)
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            self.assertContains(
                self.sign_up(NEW), "The site is busy just now.", status_code=503
            )
        self.sign_up(NEW)
        self.assertEqual(len(emails_to(NEW)), 3)

    def test_each_kind_of_email_is_counted_by_itself(self):
        for purpose in (links.SIGN_UP, links.CONFIRM, links.RESET):
            with self.subTest(purpose):
                answers = [
                    asking.may_ask(NEW, f"198.51.100.{number}", purpose).name
                    for number in range(4)
                ]
                self.assertEqual(answers, ["YES"] * 3 + ["QUIETLY_NO"])

    def test_but_the_internet_address_is_counted_across_them(self):
        purposes = [links.SIGN_UP, links.CONFIRM, links.RESET]
        answers = [
            asking.may_ask(f"n{number}@example.org", "198.51.100.7", purposes[number % 3]).name
            for number in range(11)
        ]
        self.assertEqual(answers, ["YES"] * 10 + ["TOO_MANY_HERE"])

    def test_a_domain_written_in_look_alike_letters_is_the_same_one(self):
        # Mail goes to the domain as it is sent, which for each of these is example.org.
        wide = "".join(chr(ord(letter) + 0xFEE0) for letter in "example")
        written = [NEW, f"new@{wide}.org", "new@example\u3002org", f"NEW@{wide}\uff0eorg"]
        answers = [
            asking.may_ask(address, f"198.51.100.{number}", links.SIGN_UP).name
            for number, address in enumerate(written)
        ]
        self.assertEqual(answers, ["YES"] * 3 + ["QUIETLY_NO"])

    def test_a_form_that_was_refused_doesnt_count_against_the_email(self):
        for _ in range(5):
            self.sign_up(NEW, password="elevenchars")
        self.sign_up(NEW)
        self.assertEqual(len(emails_to(NEW)), 1)

    def test_but_it_does_against_the_internet_address(self):
        # So a flood of forms doesn't have the password check, which is slow, run and run.
        with mock.patch("people.forms.validate_password") as checked:
            for _ in range(12):
                self.sign_up(NEW, again="no match", ip="198.51.100.7")
        self.assertEqual(checked.call_count, 10)

    def test_the_counts_say_nothing_and_are_not_kept(self):
        self.sign_up(NEW, ip="198.51.100.7")
        stored = str(list(asking.Asked.objects.values()))
        self.assertNotIn(NEW, stored)
        self.assertNotIn("198.51.100.7", stored)
        with at(timezone.now() + HOUR + SECOND):
            self.assertEqual(asking.forget_old(timezone.now()), 2)
        self.assertFalse(asking.Asked.objects.exists())


class TogetherTests(BunnyTransactionTestCase):
    """Each in a thread, with its own connection to the database, as requests are."""

    def at_once(self, count, email, ip):
        start, answers, failed = threading.Barrier(count, timeout=30), [], []

        def ask(number):
            try:
                start.wait()
                answers.append(asking.may_ask(email(number), ip(number), links.SIGN_UP))
            except Exception as error:
                failed.append(error)
            finally:
                connection.close()

        threads = [threading.Thread(target=ask, args=[number]) for number in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(failed, [])
        return sorted(answer.name for answer in answers)

    def test_both_counts_hold_when_asked_at_the_same_moment(self):
        here = self.at_once(14, lambda n: f"n{n}@example.org", lambda n: "198.51.100.7")
        self.assertEqual(here, ["TOO_MANY_HERE"] * 4 + ["YES"] * 10)
        one = self.at_once(6, lambda n: NEW, lambda n: f"192.0.2.{n}")
        self.assertEqual(one, ["QUIETLY_NO"] * 3 + ["YES"] * 3)


class ClosedSignUpTests(SignUpTestCase):
    def test_sign_up_follows_p30(self):
        set_up_email(self)
        self.assertIs(get("new-registration"), False)
        self.assertFalse(sign_up.sign_up_is_open())
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        change("new-registration", True, by=SYSTEM)
        self.assertTrue(sign_up.sign_up_is_open())
        self.assertEqual(self.client.get("/sign-up/").status_code, 200)
        self.assertContains(self.client.get("/sign-in/"), 'href="/sign-up/"')
        change("new-registration", False, by=SYSTEM)
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        self.assertNotContains(self.client.get("/sign-in/"), "/sign-up/")

    def test_it_is_closed_where_the_site_may_not_send(self):
        open_sign_up(self)
        with mock.patch.dict(os.environ, {"BUNNY_PRACTICE": "1"}):
            self.assertEqual(self.client.get("/sign-up/").status_code, 404)
            self.assertEqual(self.sign_up(NEW).status_code, 404)
        self.assertFalse(Email.objects.exists())

    def test_sign_up_stays_closed_until_email_is_set_up(self):
        change("new-registration", True, by=SYSTEM)
        for mail, sender in (("", ""), ("ses:us-east-2", ""), ("", "post@example.org")):
            with self.subTest(mail=mail, sender=sender), self.settings(MAIL=mail):
                ops.change("email-address", sender, by=SYSTEM)
                self.assertFalse(sign_up.sign_up_is_open())
                self.assertEqual(self.client.get("/sign-up/").status_code, 404)
                self.assertEqual(self.sign_up(NEW).status_code, 404)
                self.assertNotContains(self.client.get("/sign-in/"), "/sign-up/")
                with self.assertRaises(sign_up.Closed):
                    sign_up.sign_up("Cy", NEW, CHOSEN)
        self.assertFalse(Email.objects.exists())

    def test_turned_off_while_a_password_is_being_hashed_queues_nothing(self):
        open_sign_up(self)

        def turned_off():
            change("new-registration", False, by=SYSTEM)

        with counting_hashes(during=turned_off):
            self.assertEqual(self.sign_up(NEW).status_code, 404)
        self.assertFalse(Email.objects.exists())
        self.assertFalse(SecretLink.objects.exists())

    def test_closed_sign_up_creates_nothing(self):
        set_up_email(self)
        self.assertEqual(self.client.get("/sign-up/").status_code, 404)
        with counting_hashes() as worked_out:
            for email in (NEW, ADA):
                self.assertEqual(self.sign_up(email).status_code, 404)
        self.assertEqual(len(worked_out), 0)
        self.assert_no_account_was_made()
        self.assertFalse(Email.objects.exists())
        self.assertFalse(asking.Asked.objects.exists())

    def test_nothing_links_to_it(self):
        set_up_email(self)
        signed_in = self.client_class()
        signed_in.post("/sign-in/", {"email": ADA, "password": RIGHT})
        for page in (
            self.client.get("/"),
            self.client.get("/sign-in/"),
            signed_in.get("/"),
            signed_in.get("/sign-in/"),
        ):
            self.assertNotContains(page, "sign-up")
