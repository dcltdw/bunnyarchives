"""The page for changing a password, and having to change a temporary one."""

import datetime
import sys
from unittest import mock

from django.core.signals import got_request_exception
from django.test import Client, override_settings
from django.utils import timezone
from django.views.debug import ExceptionReporter

from core.models import Change
from core.save import SYSTEM, Update, save
from core.testing import BunnyTestCase
from people import sign_in
from people.models import FailedSignIn, Person
from people.sign_in import Busy, set_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    counting_hashes,
    every_turn_taken,
    make_person,
    ours,
    weaker,
)

ADA, BEA = "ada@example.org", "bea@example.org"
CHOSEN = "a made up passphrase"
TEMPORARY = "made-up-temporary-one"
NOT_CURRENT = "That is not your current password."
MUST_DIFFER = "Choose a password that is different from your current one."
MISMATCH = "The two passwords don&#x27;t match. Type the same one in both boxes."
CHANGED = "Your password has been changed."
ELSEWHERE = (
    "Your password was changed elsewhere in the meantime, so this change was not made."
)


class PasswordTestCase(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA, name="Ada")

    def device(self, password=RIGHT):
        """A browser signed in to Ada's account."""
        client = self.client_class()
        response = client.post("/sign-in/", {"email": ADA, "password": password})
        self.assertEqual(response.status_code, 302)
        return client

    def change(self, client, current=RIGHT, new=CHOSEN, again=None):
        data = {"current_password": current, "new_password": new}
        data["new_password_again"] = new if again is None else again
        return client.post("/change-password/", data)

    def signed_in(self, client):
        return client.get("/change-password/").wsgi_request.user.is_authenticated

    def stored(self):
        return Person.objects.values_list("password", "must_change_password").get(pk=self.ada.pk)

    def assert_changed(self, client, response, new=CHOSEN):
        self.assertRedirects(response, "/change-password/", fetch_redirect_response=False)
        self.assertTrue(Person.objects.get(pk=self.ada.pk).check_password(new))
        self.assertContains(client.get("/change-password/"), CHANGED)


class ChangePasswordTests(PasswordTestCase):
    def test_changing_the_password(self):
        client = self.device()
        self.assert_changed(client, self.change(client))
        self.assertNotContains(client.get("/change-password/"), CHANGED)  # said once
        line = Change.objects.filter(record_id=self.ada.pk, part="password").last()
        self.assertEqual((line.actor_id, line.before, line.after), (self.ada.pk, None, None))
        log = str(list(Change.objects.values()))
        for secret in (RIGHT, CHOSEN, self.stored()[0]):
            self.assertNotIn(secret, log)

    def test_changing_needs_the_current_password(self):
        client = self.device()
        before = self.stored()
        for current in (WRONG, "x" * 201):
            response = self.change(client, current=current)
            self.assertContains(response, NOT_CURRENT)
            self.assertNotContains(response, CHOSEN)
        self.assertContains(self.change(client, current=""), "This field is required.")
        self.assertEqual(self.stored(), before)
        self.assertEqual(FailedSignIn.objects.count(), 2)

    def test_wrong_current_passwords_count_towards_the_lock(self):
        client = self.device()
        before = self.stored()
        for _ in range(5):
            self.assertContains(self.change(client, current=WRONG), NOT_CURRENT)
        with counting_hashes() as worked_out:
            self.assertContains(self.change(client), "15 minutes")
        self.assertEqual((len(worked_out), FailedSignIn.objects.count()), (0, 5))
        self.assertEqual(self.stored(), before)
        elsewhere = self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        self.assertContains(elsewhere, "15 minutes")  # the same lock as signing in

    def test_changing_keeps_this_sign_in_and_ends_the_others(self):
        here, other = self.device(), self.device()
        key = here.cookies["sessionid"].value
        self.change(here)
        self.assertTrue(self.signed_in(here))
        self.assertFalse(self.signed_in(other))
        self.assertNotEqual(here.cookies["sessionid"].value, key)

    def test_short_and_common_passwords_are_refused_with_a_reason(self):
        client = self.device()
        before = self.stored()
        for new, reason in (
            ("elevenchars", "It must contain at least 12 characters."),
            ("qwerty123456", "This password is too common."),
            ("e\u0301" * 11, "It must contain at least 12 characters."),
            ("x" * 201, "A password can be 200 characters at the most."),
        ):
            with self.subTest(reason), counting_hashes() as worked_out:
                response = self.change(client, new=new)
                self.assertContains(response, reason)
                self.assertNotContains(response, new)
            self.assertEqual(len(worked_out), 0)
        self.assertEqual(self.stored(), before)
        self.assertFalse(FailedSignIn.objects.exists())

    def test_it_takes_a_signed_in_person(self):
        for response in (self.client.get("/change-password/"), self.change(self.client)):
            self.assertRedirects(
                response, "/sign-in/?next=/change-password/", fetch_redirect_response=False
            )
        self.assertTrue(Person.objects.get(pk=self.ada.pk).check_password(RIGHT))

    def test_the_header_leads_to_it(self):
        link = '<a href="/change-password/">Change password</a>'
        self.assertNotContains(self.client.get("/"), "change-password")
        self.assertContains(self.device().get("/"), link)

    def test_the_form_works_from_a_keyboard_and_a_password_manager(self):
        page = self.device().get("/change-password/")
        self.assertContains(page, "<title>Change password – bunnyarchives</title>")
        self.assertContains(page, '<label for="id_current_password">Current password</label>')
        self.assertContains(page, '<label for="id_new_password">New password</label>')
        self.assertContains(page, 'autocomplete="current-password"')
        self.assertContains(page, 'autocomplete="new-password"')
        self.assertContains(page, f'value="{ADA}" autocomplete="username"')
        self.assertContains(page, '<button type="submit">Change password</button>')
        self.assertNotContains(page, "temporary")
        self.assertIn("no-store", page["Cache-Control"])

    def test_the_form_needs_the_token_that_stops_other_sites_sending_it(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.ada)
        self.assertEqual(self.change(client).status_code, 403)

    def test_busy_says_so_and_changes_nothing(self):
        client = self.device()
        before = self.stored()
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            response = self.change(client)
        self.assertContains(response, "The site is busy just now.", status_code=503)
        self.assertEqual(self.stored(), before)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertTrue(self.signed_in(client))

    def test_busy_when_hashing_the_new_one(self):
        client = self.device()
        before = self.stored()
        with (
            mock.patch("people.sign_in.hash_password", side_effect=Busy()),
            self.assertLogs("django.request", "ERROR"),
        ):
            response = self.change(client)
        self.assertContains(response, "The site is busy just now.", status_code=503)
        self.assertEqual(self.stored(), before)
        self.assertTrue(self.signed_in(client))

    def test_an_upgraded_old_hash_does_not_sign_you_out_if_nothing_else_happens(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
            client = self.device()
        with (
            ours,
            mock.patch("people.sign_in.hash_password", side_effect=Busy()),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.change(client)
        self.assertIn("m=102400", self.stored()[0])  # the check did upgrade it
        with ours:
            self.assertTrue(self.signed_in(client))

    def test_it_does_not_report_success_when_a_later_change_is_stored(self):
        # The same password, stored by a change dated ahead, as from a fast laptop clock.
        hashed = self.ada.password
        for seconds, value in ((19, hashed + "x"), (20, hashed)):
            ahead = timezone.now() + datetime.timedelta(seconds=seconds)
            save(Update(self.ada, {"password": value}), by=SYSTEM, made_at=ahead)
        client = self.device()
        before = self.stored()
        response = self.change(client)
        self.assertContains(response, "The password was not changed")
        self.assertEqual(self.stored(), before)
        self.assertTrue(self.signed_in(client))
        self.assertNotContains(client.get("/change-password/"), CHANGED)

    def test_an_error_report_shows_neither_password(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        client = self.device()
        client.raise_request_exception = False
        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        # While the password is saved, and while a mismatch is being shown, which never
        # gets as far as saving.
        for broken, again in (
            ("people.sign_in.save", None),
            ("people.views.password.render", "another to hide"),
        ):
            with (
                self.subTest(broken),
                mock.patch(broken, side_effect=RuntimeError("broke")),
                self.assertLogs("django.request", "ERROR"),
            ):
                self.change(client, new="a password to hide", again=again)
                self.assertIn("RuntimeError", reports[-1])
                self.assertNotIn("a password to hide", reports[-1])
                self.assertNotIn("another to hide", reports[-1])
                self.assertNotIn(RIGHT, reports[-1])
        self.assertEqual(len(reports), 2)

    def test_the_new_password_is_typed_twice(self):
        client, other = self.device(), self.device()
        before = self.stored()
        for again in ("", CHOSEN + " ", CHOSEN.capitalize(), "x" * 900):
            with self.subTest(again=again[:30]):
                response = self.change(client, again=again)
                self.assertEqual(response.status_code, 200)
                told = "This field is required." if not again else MISMATCH
                self.assertContains(response, told)
                self.assertNotContains(response, CHOSEN)  # neither box is filled in again
        self.assertEqual(self.stored(), before)
        self.assertTrue(self.signed_in(other))
        # Nothing was checked, so nothing counted towards the lock.
        self.assertFalse(FailedSignIn.objects.exists())

    def test_the_two_boxes_match_once_tidied(self):
        client = self.device()
        wide = CHOSEN.replace("m", "\uff4d")
        self.assert_changed(client, self.change(client, again=wide))

    def test_the_second_box_works_from_a_keyboard_and_a_password_manager(self):
        page = self.device().get("/change-password/")
        self.assertContains(page, '<label for="id_new_password_again">New password again</label>')
        self.assertContains(page, 'autocomplete="new-password"', count=2)


class ChangedMeanwhileTests(PasswordTestCase):
    """The password is changed by someone else while a change is being made."""

    def change_while(self, client, meanwhile):
        """Send the form, and do `meanwhile` after the current password has been checked."""
        real, done = sign_in.hash_password, []

        def hash_after(raw):
            hashed = real(raw)
            if not done:
                done.append(True)
                meanwhile()
            return hashed

        with mock.patch("people.sign_in.hash_password", side_effect=hash_after):
            response = self.change(client)
        self.assertTrue(done)
        return response

    def test_a_temporary_password_set_meanwhile_stands(self):
        client = self.device()

        def reset():
            person = Person.objects.get(pk=self.ada.pk)
            set_password(person, TEMPORARY, by=SYSTEM, must_change=True)

        response = self.change_while(client, reset)
        self.assertContains(response, ELSEWHERE)
        person = Person.objects.get(pk=self.ada.pk)
        self.assertTrue(person.check_password(TEMPORARY))
        self.assertTrue(person.must_change_password)
        self.assertFalse(self.signed_in(client))

    def test_a_change_made_in_another_browser_meanwhile_stands(self):
        first, second = self.device(), self.device()
        owners, answers = "the owner made this up", []

        def change_in_the_other():
            answers.append(self.change(second, new=owners))

        response = self.change_while(first, change_in_the_other)
        self.assertEqual(answers[0].status_code, 302)
        self.assertContains(response, ELSEWHERE)
        self.assertTrue(Person.objects.get(pk=self.ada.pk).check_password(owners))
        self.assertTrue(self.signed_in(second))
        self.assertFalse(self.signed_in(first))

    def test_making_an_old_hash_again_does_not_refuse_the_change(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
            client = self.device()
        lines = Change.objects.filter(record_id=self.ada.pk, part="password")
        before = lines.count()
        with ours:
            self.assert_changed(client, self.change(client))
            self.assertTrue(self.signed_in(client))
        self.assertEqual(lines.count(), before + 2)  # the upgrade, then the change


class TemporaryPasswordTests(PasswordTestCase):
    def setUp(self):
        super().setUp()
        set_password(self.ada, TEMPORARY, by=SYSTEM, must_change=True)

    @override_settings(SIGN_UP_OPEN=True)
    def test_must_change_password_blocks_every_other_page(self):  # except signing out
        make_person(BEA)
        client = self.device(TEMPORARY)
        for response in (
            client.get("/"),
            client.get("/sign-in/"),
            client.get("/sign-up/"),
            client.post("/sign-in/", {"email": BEA, "password": RIGHT}),
            client.post(
                "/sign-up/",
                {
                    "name": "Cy",
                    "email": "cy@example.org",
                    "password": CHOSEN,
                    "password_again": CHOSEN,
                },
            ),
        ):
            self.assertRedirects(response, "/change-password/", fetch_redirect_response=False)
            self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(Person.all_objects.count(), 2)
        page = client.get("/change-password/")
        self.assertContains(page, "temporary")
        self.assertEqual(page.wsgi_request.user, self.ada)
        self.assertEqual(client.get("/static/site.css").status_code, 200)
        response = client.post("/sign-out/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(client.get("/").status_code, 200)

    def test_changing_it_opens_the_other_pages(self):
        client = self.device(TEMPORARY)
        self.assert_changed(client, self.change(client, current=TEMPORARY))
        self.assertEqual(self.stored()[1], False)
        self.assertEqual(client.get("/").status_code, 200)

    def test_new_password_must_differ_from_the_temporary_one(self):
        client = self.device(TEMPORARY)
        before = self.stored()
        wide = TEMPORARY.replace("m", "\uff4d")  # the same once tidied
        for new in (TEMPORARY, wide):
            response = self.change(client, current=TEMPORARY, new=new)
            self.assertContains(response, MUST_DIFFER)
        self.assertEqual(self.stored(), before)
        self.assertEqual(before[1], True)
