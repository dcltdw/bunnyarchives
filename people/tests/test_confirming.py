"""§7a: an account that staff make confirms its email address before its first sign-in."""

import datetime
import os
import re
import sys
import uuid
from io import StringIO
from unittest import mock

from django.core.management import call_command, load_command_class
from django.core.signals import got_request_exception
from django.test import Client
from django.utils import timezone
from django.views.debug import ExceptionReporter

from core import access, ops
from core.access import NeedsTags
from core.grants import give
from core.models import AwaitingMerge, Change
from core.save import SYSTEM, Actor, Delete, Purge, Refusal, Restore, Update, save, versions
from core.testing import BunnyTestCase
from first_run import setup
from mail import queue
from mail.models import Email
from people import asking, confirming, links, temporary
from people.models import FailedSignIn, Person, SecretLink
from people.tests.helpers import (
    RIGHT,
    SENDER,
    WRONG,
    at,
    emails_to,
    every_turn_taken,
    link_in,
    make_person,
    meanwhile,
    set_up_email,
)
from people.views import people as people_views

ADA, BEA, CAT = "ada@example.org", "bea@example.org", "cat@example.org"
TYPO, NEW = "nwe@example.org", "new@example.org"
CHOSEN = "a made up passphrase"
DAYS_7 = datetime.timedelta(days=7)
SECOND = datetime.timedelta(seconds=1)

NO_MATCH = "That email and password don&#x27;t match."
CONFIRM_FIRST = "Confirm your email address first."
SENT = "We've sent another link."
NO_MORE = "No more links can be sent to this address for now."
WAIT = "Too many tries have come from here. Wait an hour, then try again."
CANT_SEND = "This site can't send email just now"
NO_GOOD = "This link doesn't work."
CONFIRMED = "Your email address is confirmed."
NOT_YET = "email not confirmed yet"
NOT_THAT = "That isn&#x27;t the temporary password for this account."
LOCKED = "Too many wrong tries."
BUSY = "The site is busy just now."


class ConfirmingTestCase(BunnyTestCase):
    """Bea is Staff with AccountManager, and email is set up."""

    def setUp(self):
        set_up_email(self)
        self.bea = make_person(BEA, name="Bea")
        for tag in ("Staff", "AccountManager"):
            give(self.bea.pk, tag=tag, by=SYSTEM)
        self.staff = self.signed_in(BEA, RIGHT)

    def signed_in(self, email, password):
        client = Client()
        client.post("/sign-in/", {"email": email, "password": password})
        return client

    def add(self, email=NEW, name="Cy"):
        """An account that Bea makes. Returns it and its temporary password."""
        response = self.staff.post("/people/new/", {"name": name, "email": email})
        return Person.objects.get(email=email), response.context["password"]

    def sign_in(self, email, password, client=None, **more):
        client = client or Client()
        data = {"email": email, "password": password, **more}
        return client, client.post("/sign-in/", data)

    def signed_in_as(self, client):
        user = client.get("/").wsgi_request.user
        return user.email if user.is_authenticated else None

    def link_to(self, address):
        return link_in(emails_to(address)[-1])

    def confirmed(self, person):
        return not Person.all_objects.get(pk=person.pk).email_unconfirmed

    def press(self, path, password=None, client=None):
        """Press the button on a link's page, having typed the account's password."""
        password = self.password if password is None else password
        return (client or Client()).post(path, {"password": password})

    def assert_dead(self, response):
        self.assertContains(response, NO_GOOD, status_code=404)


class MadeByStaffTests(ConfirmingTestCase):
    def test_an_account_staff_make_has_to_be_confirmed(self):
        cy, password = self.add()
        self.assertFalse(self.confirmed(cy))
        (email,) = emails_to(NEW)
        self.assertEqual((email.kind, email.person_id), ("confirm-address", cy.pk))
        self.assertEqual(queue.kind_label(email.kind), "Confirm an email address")
        self.assertEqual(email.useless_after - email.made_at > DAYS_7 - SECOND, True)
        self.assertLessEqual(email.useless_after - email.made_at, DAYS_7)
        # Why it was sent, and what to do if it wasn't asked for. Nobody's name.
        self.assertIn("An account was made for you on bunnyarchives", email.body)
        self.assertIn("weren't expecting this", email.body)
        self.assertNotIn("Cy", email.subject + email.body)
        secret = link_in(email).split("/")[2]
        self.assertNotIn(secret, email.subject + email.body + str(Change.objects.values()))

        client, response = self.sign_in(NEW, password)
        self.assertContains(response, CONFIRM_FIRST)
        self.assertContains(response, "Send another link")
        self.assertNotContains(response, password)
        self.assertIsNone(self.signed_in_as(client))
        self.assertNotIn("sessionid", response.cookies)

        _, wrong = self.sign_in(NEW, WRONG)
        self.assertContains(wrong, NO_MATCH)
        self.assertNotContains(wrong, CONFIRM_FIRST)

    def test_the_link_then_a_new_password(self):
        """An account with a temporary password needs both, in this order."""
        cy, password = self.add()
        client = Client()
        confirmed = self.press(self.link_to(NEW), password, client)
        self.assertContains(confirmed, CONFIRMED)
        self.assertContains(confirmed, 'href="/sign-in/"')
        self.assertIsNone(self.signed_in_as(client))  # the link signs nobody in
        self.assertTrue(self.confirmed(cy))
        line = Change.objects.get(record_id=cy.pk, part="email_unconfirmed", op="update")
        self.assertEqual((line.actor_id, line.before, line.after), (cy.pk, True, False))

        _, response = self.sign_in(NEW, password, client)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertRedirects(
            client.get("/"), "/change-password/", fetch_redirect_response=False
        )
        data = {"current_password": password, "new_password": CHOSEN, "new_password_again": CHOSEN}
        client.post("/change-password/", data)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(self.signed_in_as(client), NEW)

    def test_the_page_says_what_they_have_to_do(self):
        response = self.staff.post("/people/new/", {"name": "Cy", "email": NEW})
        self.assertContains(response, "First they open the link")
        self.assertContains(response, "7 days")
        self.assertContains(self.staff.get("/people/new/"), "must open a link")

    def test_a_temporary_password_set_since_does_not_confirm_it(self):
        cy, _ = self.add()
        response = self.staff.get(f"/people/{cy.pk}/temporary-password/")
        seen = response.context["seen"]
        response = self.staff.post(f"/people/{cy.pk}/temporary-password/", {"seen": seen})
        self.assertContains(response, "First they open the link")
        self.assertFalse(self.confirmed(cy))
        _, answer = self.sign_in(NEW, response.context["password"])
        self.assertContains(answer, CONFIRM_FIRST)

    def test_if_making_the_account_fails_no_email_is_queued(self):
        with self.assertRaises(Refusal):
            temporary.create_account("Cy", BEA, by=Actor(self.bea.pk))
        self.assertFalse(Email.objects.exists())
        self.assertFalse(SecretLink.objects.exists())


class CountedAsConfirmedTests(BunnyTestCase):
    """Accounts made before the site could send email, and the first accounts of a new site."""

    def assert_signs_in(self, email, password):
        client = Client()
        response = client.post("/sign-in/", {"email": email, "password": password})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_made_by_staff_while_email_is_not_set_up(self):
        for mail, sender in (("", ""), ("ses:us-east-2", ""), ("", SENDER)):
            with self.subTest(mail=mail, sender=sender), self.settings(MAIL=mail):
                ops.change("email-address", sender, by=SYSTEM)
                email = f"n{len(mail)}-{len(sender)}@example.org"
                person, password = temporary.create_account("Cy", email, by=SYSTEM)
                self.assertFalse(person.email_unconfirmed)
                self.assert_signs_in(email, password)
        self.assertFalse(Email.objects.exists())

    def test_made_where_the_site_may_not_send(self):
        # A practice server has email set up, as the real one it was restored from, and
        # sends none of it: a link would never come.
        set_up_email(self)
        with mock.patch.dict(os.environ, {"BUNNY_PRACTICE": "1"}):
            person, password = temporary.create_account("Cy", NEW, by=SYSTEM)
            self.assertFalse(person.email_unconfirmed)
            self.assert_signs_in(NEW, password)
        self.assertFalse(Email.objects.exists())

    def test_made_before_email_was_set_up_and_already_signed_in(self):
        make_person(ADA, name="Ada")
        client = Client()
        client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        set_up_email(self)
        self.assertTrue(client.get("/").wsgi_request.user.is_authenticated)
        self.assert_signs_in(ADA, RIGHT)

    def test_made_by_the_setup_wizard_even_with_email_set_up(self):
        set_up_email(self)
        with mock.patch.object(setup, "_ask_still_in"):  # as a browser let into the wizard
            person, password = setup.add_root_holder(None, "Ada", ADA)
        self.assertFalse(Person.objects.get(pk=person.pk).email_unconfirmed)
        self.assert_signs_in(ADA, password)
        self.assertFalse(Email.objects.exists())


class SendAnotherTests(ConfirmingTestCase):
    def setUp(self):
        super().setUp()
        self.cy, self.password = self.add()
        Email.objects.all().delete()

    def send(self, password=None, **more):
        password = self.password if password is None else password
        return self.sign_in(NEW, password, send_link="1", **more)

    def test_it_is_sent_to_whoever_gives_the_password(self):
        client, response = self.send()
        self.assertContains(response, SENT)
        self.assertIsNone(self.signed_in_as(client))
        self.assertContains(self.press(self.link_to(NEW)), CONFIRMED)

    def test_without_the_password_nothing_is_sent(self):
        _, response = self.send(WRONG)
        self.assertContains(response, NO_MATCH)
        _, response = self.send("")
        self.assertContains(response, NO_MATCH)
        self.assertFalse(Email.objects.exists())

    def test_the_page_never_holds_the_password(self):
        _, response = self.sign_in(NEW, self.password)
        self.assertNotContains(response, self.password)
        self.assertIn("no-store", response["Cache-Control"])

    def test_three_an_hour_for_one_address(self):
        for _ in range(3):
            self.assertContains(self.send()[1], SENT)
        _, response = self.send()
        self.assertContains(response, NO_MORE)
        self.assertEqual(len(emails_to(NEW)), 3)
        with at(timezone.now() + datetime.timedelta(minutes=61)):
            self.assertContains(self.send()[1], SENT)

    def test_ten_an_hour_from_one_internet_address(self):
        for number in range(asking.HERE_LIMIT):
            asking.may_ask(f"n{number}@example.org", "127.0.0.1", links.SIGN_UP)
        _, response = self.send()
        self.assertContains(response, WAIT)
        self.assertFalse(Email.objects.exists())

    def test_not_while_email_is_switched_off(self):
        ops.change("email-address", "", by=SYSTEM)
        client, response = self.sign_in(NEW, self.password)
        self.assertContains(response, CANT_SEND)
        self.assertNotContains(response, "Send another link")
        self.assertContains(response, "A link you already have still works")
        self.assertContains(response, "whoever looks after the server")
        _, response = self.send()
        self.assertContains(response, CANT_SEND)
        self.assertFalse(Email.objects.exists())
        self.assertIsNone(self.signed_in_as(client))
        self.assertFalse(self.confirmed(self.cy))

    def test_nor_where_the_site_may_not_send(self):
        with mock.patch.dict(os.environ, {"BUNNY_PRACTICE": "1"}):
            self.assertContains(self.send()[1], CANT_SEND)
            self.assertFalse(confirming.send_again(self.cy))
            self.assertNotContains(self.staff.get("/people/new/"), "must open a link")
        self.assertFalse(Email.objects.exists())

    def test_sign_ups_with_their_address_dont_use_up_their_links(self):
        # Someone else can ask for those: they are counted by themselves.
        for number in range(asking.EMAIL_LIMIT + 1):
            asking.may_ask(NEW, f"198.51.100.{number}", links.SIGN_UP)
            asking.may_ask(NEW, f"198.51.100.{number}", links.RESET)
        self.assertContains(self.send()[1], SENT)

    def test_none_is_sent_if_it_is_no_longer_wanted_or_cannot_be(self):
        # Looked at again where it is queued, whatever the page found a moment before.
        ops.change("email-address", "", by=SYSTEM)
        self.assertFalse(confirming.send_again(self.cy))
        ops.change("email-address", SENDER, by=SYSTEM)
        save(Update(self.cy, {"email_unconfirmed": False}), by=SYSTEM)
        self.assertFalse(confirming.send_again(self.cy))
        self.assertFalse(Email.objects.exists())

    def test_confirmed_meanwhile_just_signs_in(self):
        save(Update(self.cy, {"email_unconfirmed": False}), by=SYSTEM)
        client, response = self.send()
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertFalse(Email.objects.exists())


class LinkTests(ConfirmingTestCase):
    def setUp(self):
        super().setUp()
        self.cy, self.password = self.add()
        self.path = self.link_to(NEW)

    def test_opening_a_link_changes_nothing_until_the_button_is_pressed(self):
        before = (Change.objects.count(), list(SecretLink.objects.values()))
        scanner = Client()
        for method in (scanner.get, scanner.head, scanner.get, scanner.head):
            self.assertEqual(method(self.path).status_code, 200)
        self.assertEqual((Change.objects.count(), list(SecretLink.objects.values())), before)
        self.assertFalse(self.confirmed(self.cy))
        page = scanner.get(self.path)
        self.assertContains(page, NEW)
        self.assertNotContains(page, ">Cy<")  # whoever has the address learns no name
        self.assertContains(page, '<button type="submit">')

    def test_the_button_needs_the_token_that_stops_other_sites_sending_it(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(self.path).status_code, 403)
        self.assertFalse(self.confirmed(self.cy))
        # As a browser sends it: with the token, and saying where the page came from.
        token = client.get(self.path).context["csrf_token"]
        data = {"csrfmiddlewaretoken": str(token), "password": self.password}
        response = client.post(self.path, data, HTTP_ORIGIN="http://testserver")
        self.assertContains(response, CONFIRMED)

    def test_a_link_works_once_and_not_after_it_ends(self):
        used = self.press(self.path)
        self.assertContains(used, CONFIRMED)
        old_person, _ = self.add("old@example.org")
        old = self.link_to("old@example.org")
        with at(timezone.now() + DAYS_7 + SECOND):
            answers = [
                Client().get(self.path),  # used
                Client().get(old),
                Client().post(old),
                Client().get("/confirm/made-up-secret/"),
                Client().post("/confirm/made-up-secret/"),
            ]
        self.assertFalse(self.confirmed(old_person))
        for response in answers:
            self.assert_dead(response)
        self.assertEqual(len({response.content for response in answers}), 1)

    def test_what_a_link_page_tells_the_browser(self):
        made_up = "/confirm/made-up-secret/"
        for response in (
            Client().get(self.path),
            Client().get(made_up),
            self.press(self.path),
        ):
            self.assertIn("no-store", response["Cache-Control"])
            # Never the address, with its secret. "no-referrer" would have the browser say
            # the button was pressed on no site at all, which is refused.
            self.assertEqual(response["Referrer-Policy"], "strict-origin")

    def test_the_other_links_sent_to_them_stop_once_it_is_confirmed(self):
        self.sign_in(NEW, self.password, send_link="1")
        second = self.link_to(NEW)
        self.assertNotEqual(second, self.path)
        self.press(second)
        self.assert_dead(Client().get(self.path))

    def test_deleted_erased_or_given_another_address(self):
        account = Person.objects.get(pk=self.cy.pk)
        for what, do in {
            "deleted": lambda: save(Delete(account), by=SYSTEM),
            "restored afterwards": lambda: save(Restore(account), by=SYSTEM),
            "another address": lambda: save(
                Update(account, {"email": CAT}, versions(account)), by=SYSTEM
            ),
            "the first address again": lambda: save(
                Update(account, {"email": NEW}, versions(account)), by=SYSTEM
            ),
            "erased": lambda: save(Purge(account, ("email", "name")), by=SYSTEM),
        }.items():
            with self.subTest(what):
                do()
                self.assert_dead(Client().get(self.path))
                self.assert_dead(self.press(self.path))
                self.assertFalse(self.confirmed(self.cy))

    def test_a_link_for_an_address_the_account_no_longer_has(self):
        # Should one ever outlive the change, it still confirms nothing.
        SecretLink.objects.update(email=TYPO)
        self.assert_dead(Client().get(self.path))
        self.assert_dead(self.press(self.path))
        self.assertFalse(self.confirmed(self.cy))

    def test_a_link_for_an_address_confirmed_some_other_way_does_nothing(self):
        # As a password chosen through an emailed link will do.
        save(Update(self.cy, {"email_unconfirmed": False}), by=SYSTEM)
        self.assert_dead(Client().get(self.path))
        self.assert_dead(self.press(self.path))

    def test_two_requests_with_one_link_at_the_same_moment(self):
        def the_other():
            self.assertContains(self.press(self.path), CONFIRMED)

        with meanwhile(links, "use", the_other):
            response = self.press(self.path)
        self.assert_dead(response)
        lines = Change.objects.filter(record_id=self.cy.pk, part="email_unconfirmed", op="update")
        self.assertEqual(lines.count(), 1)

    def test_while_signed_in_as_someone_else(self):
        response = self.press(self.path, client=self.staff)
        self.assertContains(response, CONFIRMED)
        self.assertTrue(self.confirmed(self.cy))
        self.assertEqual(self.signed_in_as(self.staff), BEA)

    def test_it_still_works_once_email_is_switched_off(self):
        ops.change("email-address", "", by=SYSTEM)
        self.assertContains(self.press(self.path), CONFIRMED)
        _, response = self.sign_in(NEW, self.password)
        self.assertRedirects(response, "/", fetch_redirect_response=False)


class ConfirmPasswordTests(ConfirmingTestCase):
    """The page asks for the account's password: a stranger at a mistyped address has the
    link, and not what the staff gave to the person.
    """

    def setUp(self):
        super().setUp()
        self.cy, self.password = self.add()
        self.path = self.link_to(NEW)

    def wrong_tries(self, count):
        for _ in range(count):
            self.assertContains(self.press(self.path, WRONG), NOT_THAT)

    def test_the_page_says_which_password_and_what_to_do_without_it(self):
        response = Client().get(self.path)
        self.assertContains(response, "Temporary password")
        self.assertContains(response, "ask the staff for another")
        self.assertContains(response, 'autocomplete="current-password"')

    def test_the_button_alone_confirms_nothing(self):
        self.assertContains(Client().post(self.path), "This field is required.")
        self.assertFalse(self.confirmed(self.cy))

    def test_a_wrong_password_confirms_nothing_and_leaves_the_link_good(self):
        response = self.press(self.path, "not the one they gave")
        self.assertContains(response, NOT_THAT)
        self.assertNotContains(response, "not the one they gave")
        self.assertFalse(self.confirmed(self.cy))
        self.assertContains(self.press(self.path), CONFIRMED)
        self.assertTrue(self.confirmed(self.cy))

    def test_another_persons_password_confirms_nothing(self):
        self.assertContains(self.press(self.path, RIGHT), NOT_THAT)  # Bea's
        self.assertFalse(self.confirmed(self.cy))

    def test_the_newest_temporary_password_is_the_one(self):
        page = f"/people/{self.cy.pk}/temporary-password/"
        seen = self.staff.get(page).context["seen"]
        newer = self.staff.post(page, {"seen": seen}).context["password"]
        self.assertContains(self.press(self.path), NOT_THAT)
        self.assertContains(self.press(self.path, newer), CONFIRMED)

    def test_it_signs_nobody_in(self):
        client = Client()
        response = self.press(self.path, client=client)
        self.assertContains(response, CONFIRMED)
        self.assertNotIn("sessionid", response.cookies)
        self.assertIsNone(self.signed_in_as(client))
        # A temporary password still has to be replaced.
        signed_in, response = self.sign_in(NEW, self.password)
        self.assertRedirects(signed_in.get("/"), "/change-password/", fetch_redirect_response=False)

    def test_wrong_passwords_are_counted_as_wrong_sign_ins(self):
        for _ in range(2):
            self.sign_in(NEW, WRONG)
        self.wrong_tries(3)
        for response in (self.press(self.path), self.sign_in(NEW, self.password)[1]):
            self.assertContains(response, LOCKED)
        self.assertFalse(self.confirmed(self.cy))
        with at(timezone.now() + datetime.timedelta(minutes=16)):
            self.assertContains(self.press(self.path), CONFIRMED)

    def test_a_right_password_is_not_counted_as_a_wrong_one(self):
        before = FailedSignIn.objects.count()
        self.press(self.path)
        self.assertEqual(FailedSignIn.objects.count(), before)

    def test_a_busy_site_leaves_the_link_good(self):
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            response = self.press(self.path)
        self.assertContains(response, BUSY, status_code=503)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertContains(self.press(self.path), CONFIRMED)

    def test_an_error_report_shows_no_password(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        secret = self.path.split("/")[2]
        with (
            mock.patch("people.confirming.save", side_effect=RuntimeError("broke")),
            self.assertLogs("django.request", "ERROR") as logged,
        ):
            self.press(self.path, client=Client(raise_request_exception=False))
        self.assertIn("RuntimeError", reports[-1])
        self.assertNotIn(self.password, reports[-1])
        self.assertNotIn(secret, "\n".join(logged.output))


class ConfirmByCommandTests(ConfirmingTestCase):
    """For whoever looks after the server, when no link can be sent or used."""

    def setUp(self):
        super().setUp()
        self.cy, self.password = self.add()
        self.path = self.link_to(NEW)

    def reset(self, *options):
        out = StringIO()
        call_command("reset_sign_in", NEW, *options, stdout=out)
        return out.getvalue(), re.search("[a-z0-9]{4}(-[a-z0-9]{4}){3}", out.getvalue()).group()

    def test_it_marks_the_address_confirmed(self):
        said, password = self.reset("--confirm-email")
        self.assertIn("marked confirmed", said)
        self.assertNotIn("still to be confirmed", said)
        self.assertTrue(self.confirmed(self.cy))
        self.assert_dead(Client().get(self.path))
        client, response = self.sign_in(NEW, password)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_without_the_option_it_says_of_it_and_confirms_nothing(self):
        said, password = self.reset()
        self.assertIn("still to be confirmed", said)
        self.assertIn("--confirm-email", said)
        self.assertFalse(self.confirmed(self.cy))
        self.assertContains(self.sign_in(NEW, password)[1], CONFIRM_FIRST)

    def test_the_help_says_when_to_use_it(self):
        parser = load_command_class("people", "reset_sign_in").create_parser("manage.py", "x")
        said = " ".join(parser.format_help().split())
        self.assertIn("--confirm-email", said)
        self.assertIn("when the site can't send them a link", said)


class CorrectingTests(ConfirmingTestCase):
    def setUp(self):
        super().setUp()
        self.cy, self.password = self.add(TYPO)
        self.old_link = self.link_to(TYPO)
        self.page = f"/people/{self.cy.pk}/email/"

    def correct(self, email=NEW, client=None, seen=None):
        client = client or self.staff
        if seen is None:
            seen = str(versions(self.cy)["email"])
        return client.post(self.page, {"email": email, "seen": seen})

    def address(self):
        return Person.all_objects.get(pk=self.cy.pk).email

    def assert_refused(self, response, why):
        self.assertContains(response, why)
        self.assertEqual(self.address(), TYPO)
        self.assertEqual(emails_to(NEW), [])

    def test_an_account_manager_can_correct_an_address_until_it_is_confirmed(self):
        Email.objects.all().delete()  # as if the first had long gone
        response = self.correct(f"  {NEW.upper()} ")
        self.assertContains(response, "The address has been changed")
        self.assertEqual(self.address(), NEW)
        self.assertFalse(self.confirmed(self.cy))
        self.assert_dead(Client().post(self.old_link))
        self.assertEqual(emails_to(TYPO), [])  # the old address is told nothing
        (email,) = emails_to(NEW)
        self.assertContains(self.press(link_in(email)), CONFIRMED)
        _, signed_in = self.sign_in(NEW, self.password)
        self.assertEqual(signed_in.status_code, 302)
        line = Change.objects.get(record_id=self.cy.pk, part="email", op="update")
        self.assertEqual((line.actor_id, line.after), (self.bea.pk, NEW))

    def test_the_page_that_says_so_shows_the_new_address(self):
        response = self.correct()
        self.assertContains(response, NEW)
        self.assertNotContains(response, TYPO)

    def test_what_still_waited_for_the_old_address_is_not_sent(self):
        (waiting,) = emails_to(TYPO)
        self.correct()
        found = Email.objects.get(pk=waiting.pk)
        self.assertIsNotNone(found.given_up_at)
        self.assertEqual(found.link, "")

    def test_once_confirmed_it_cannot_be_changed(self):
        seen = str(versions(self.cy)["email"])
        self.press(self.old_link)
        why = "Their email address has been confirmed"
        self.assert_refused(self.correct(seen=seen), why)
        self.assert_refused(self.staff.get(self.page), why)

    def test_confirmed_between_the_page_and_the_button(self):
        def they_confirm():
            self.press(self.old_link)

        with meanwhile(people_views, "correct_email", they_confirm):
            response = self.correct()
        self.assert_refused(response, "Their email address has been confirmed")

    def test_refused_wherever_a_temporary_password_would_be(self):
        cases = {
            "root": ("someone in root mode", lambda cy: give(cy.pk, tag="root", by=SYSTEM)),
            "medical, no app": (
                "has not set up an authenticator app",
                lambda cy: give(cy.pk, tag="MedicalReader", by=SYSTEM),
            ),
            "deleted": ("has been deleted", lambda cy: save(Delete(cy), by=SYSTEM)),
        }
        for number, (what, (why, make_it_so)) in enumerate(cases.items()):
            with self.subTest(what):
                typed = f"typo{number}@example.org"
                cy, _ = self.add(typed)
                make_it_so(cy)
                data = {"email": NEW, "seen": str(versions(cy)["email"])}
                response = self.staff.post(f"/people/{cy.pk}/email/", data)
                self.assertContains(response, why)
                self.assertEqual(Person.all_objects.get(pk=cy.pk).email, typed)
                self.assertEqual(emails_to(NEW), [])
                if what != "deleted":
                    page = self.staff.get(f"/people/{cy.pk}/email/")
                    self.assertContains(page, "who may set a temporary password")

    def test_not_your_own(self):
        save(Update(self.bea, {"email_unconfirmed": True}), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "your own account"):
            temporary.correct_email(
                self.bea, NEW, by=Actor(self.bea.pk), seen=versions(self.bea)["email"]
            )

    def test_it_takes_account_manager(self):
        make_person(CAT, name="Cat")
        give(Person.objects.get(email=CAT).pk, tag="Staff", by=SYSTEM)
        cat = self.signed_in(CAT, RIGHT)
        self.assertEqual(cat.get(self.page).status_code, 403)
        self.assertEqual(self.correct(client=cat).status_code, 403)
        self.assertEqual(Client().get(self.page).status_code, 302)
        self.assertEqual(self.address(), TYPO)
        with self.assertRaisesMessage(Refusal, "What you may do has changed"):
            temporary.correct_email(
                self.cy, NEW, by=Actor(Person.objects.get(email=CAT).pk),
                seen=versions(self.cy)["email"],
            )  # fmt: skip

    def test_a_known_address_is_refused(self):
        why = "There is already an account with that email address, so the address was not"
        self.assert_refused(self.correct(BEA), why)
        save(Delete(self.bea), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, why):
            temporary.correct_email(self.cy, BEA, by=SYSTEM, seen=versions(self.cy)["email"])

    def test_the_same_address_changes_nothing(self):
        Email.objects.all().delete()
        self.assert_refused(self.correct(TYPO), "That is already their address")
        self.assertEqual(emails_to(TYPO), [])

    def test_a_page_out_of_date_keeps_what_was_typed(self):
        seen = str(versions(self.cy)["email"])
        self.correct(CAT)
        response = self.correct(seen=seen)
        self.assertContains(response, "Someone else changed this")
        self.assertEqual(self.address(), CAT)
        self.assertEqual(emails_to(NEW), [])
        self.assertEqual(AwaitingMerge.objects.get().submitted, NEW)

    def test_with_email_switched_off_it_is_changed_and_nothing_is_sent(self):
        ops.change("email-address", "", by=SYSTEM)
        response = self.correct()
        self.assertContains(response, "no link was sent")
        self.assertEqual(self.address(), NEW)
        self.assertFalse(self.confirmed(self.cy))
        self.assertEqual(emails_to(NEW), [])
        self.assert_dead(Client().post(self.old_link))

    def test_a_link_changes_nothing_and_a_bad_address_is_refused(self):
        self.assertContains(self.staff.get(self.page), TYPO)
        self.assertEqual(self.address(), TYPO)
        response = self.correct("not an address")
        self.assertContains(response, "errorlist")
        self.assertEqual(self.address(), TYPO)
        self.assertEqual(self.staff.get(f"/people/{uuid.uuid4()}/email/").status_code, 404)

    def test_the_list_offers_it_only_while_unconfirmed(self):
        link = f'href="{self.page}"'
        self.assertContains(self.staff.get("/people/"), link)
        self.press(self.old_link)
        self.assertNotContains(self.staff.get("/people/"), link)

    def test_staff_see_whether_it_is_confirmed_only_where_they_see_the_address(self):
        self.assertContains(self.staff.get("/people/"), NOT_YET)
        # AccountManager alone may not read addresses, so isn't shown the state either.
        make_person(CAT, name="Cat")
        give(Person.objects.get(email=CAT).pk, tag="AccountManager", by=SYSTEM)
        cat = self.signed_in(CAT, RIGHT)
        for address in (self.page, f"/people/{self.cy.pk}/temporary-password/"):
            response = cat.get(address)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, TYPO)
            self.assertNotContains(response, NOT_YET)
        # Nor where contact details are held closer than names, on the page to correct one
        # either, or after setting a temporary password.
        rule = (NeedsTags("TagAdmin"), "see how to reach someone")
        with mock.patch.dict(access._declared, {"person.read_contact": rule}):
            page = f"/people/{self.cy.pk}/temporary-password/"
            seen = self.staff.get(page).context["seen"]
            shown = [self.staff.get("/people/"), self.staff.get(self.page)]
            made = self.staff.post(page, {"seen": seen})
            self.assertTrue(made.context["password"])
            for response in [*shown, made]:
                self.assertContains(response, "<bdi>Cy</bdi>")
                self.assertNotContains(response, TYPO)
                self.assertNotContains(response, NOT_YET)
                self.assertNotContains(response, "First they open the link")
        self.press(self.old_link, made.context["password"])
        self.assertNotContains(self.staff.get("/people/"), NOT_YET)
