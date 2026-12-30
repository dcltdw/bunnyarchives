"""Resetting someone's sign-in: their authenticator app goes and they get a temporary
password, both in one step, so that whoever knew the old password can't set up an app of
their own.
"""

import io
import logging
import sys
from unittest import mock

from django.core.management import CommandError, call_command
from django.core.signals import got_request_exception
from django.db import connection
from django.test import Client, override_settings
from django.views.debug import ExceptionReporter

from core import access_change
from core.grants import give, take_away
from core.models import Change, Grant, Role, RootLogEntry
from core.save import SYSTEM, Actor, Create, Delete, Refusal, save, versions
from core.testing import BunnyTransactionTestCase
from people import failures, second_step, temporary
from people.models import Authenticator, FailedSignIn, Person, UsedCode
from people.tests.helpers import RIGHT, WRONG, every_turn_taken, make_person, meanwhile
from people.tests.test_people import (
    ADA,
    BEA,
    BEAS_NAME,
    CAT,
    CHOSEN,
    DAN,
    DELETED,
    NO_EMAIL,
    NOT_ANY_MORE,
    PEOPLE,
    SHAPE,
    Staff,
    StaffTestCase,
    everything_stored,
    give_app,
    seen_on,
    shown_password,
    signs_in,
    stored,
)
from people.views import sign_in as sign_in_view

MAKE_SURE = (
    "First make sure it is really them: in person, or by calling a number you already had."
)
# Decided after the plan was written, whose words told the reader to wait for an app that
# someone without the access yet can't set up.
WHAT_NEXT = (
    "They sign in with this password and choose their own. If their access needs an "
    "authenticator app, they are then asked to set one up. If you are about to give them more "
    "access, wait until they have chosen their own password. They are asked for the app once "
    "they have the access."
)
YOUR_OWN_SIGN_IN = (
    "This is your own account, so you can&#x27;t reset its sign-in here. Another root holder "
    "can, or someone at the server."
)
CHANGED_SINCE = "Their password has been changed since that page was opened"
LINK_TEXT = "Reset their sign-in first"
ASK = "ask a root holder"
ASK_ONLY = "<p>To reset their sign-in first, ask a root holder.</p>"
SWITCH = 'or <a href="/root-mode/">switch to root mode</a> yourself.'
ALREADY_RESET = (
    "If you have already reset it and they have told you they chose their own password, "
    "you don’t need to do it again."
)
HOW_TO_SIGN_IN = (
    "<p>Signing in takes their email address and this password, hyphens included.</p>"
)


def reset_page(person):
    """The address of the page that resets their sign-in."""
    return f"{PEOPLE}{person.pk}/reset-sign-in/"


def app_of(person):
    """Every part of every authenticator record they have, deleted ones too."""
    return list(Authenticator.all_objects.filter(person_id=person.pk).order_by("pk").values())


def has_secret(person):
    return Authenticator.all_objects.filter(person_id=person.pk).exclude(secret="").exists()


class Resetting(Staff):
    """As Staff, and Eve, a root holder in root mode, when a test asks for her."""

    def open_page(self, person, client):
        response = client.get(reset_page(person))
        self.assertEqual(response.status_code, 200)
        return response

    def press(self, person, client, seen=None):
        """Open the page and press its button, unless `seen` says what it sends."""
        if seen is None:
            seen = seen_on(self.open_page(person, client))
        return client.post(reset_page(person), {"seen": seen})

    def with_app(self, person, tag="MedicalReader"):
        """Give them a tag that needs a code, and two sign-ins: one that has entered a code
        and one that hasn't got that far. Returns both.
        """
        give(person.pk, tag=tag, by=SYSTEM)
        done = self.with_code(person.email)
        waiting = self.device(person.email)
        return done, waiting

    def state_of(self, person):
        return (stored(person), app_of(person), Change.objects.count())


class ResettingTestCase(Resetting, StaffTestCase):
    pass


class TogetherTests(ResettingTestCase):
    def test_it_removes_the_app_and_sets_a_temporary_password_together(self):
        done, waiting = self.with_app(self.bea)
        secret = self.secrets[BEA]
        stamp = stored(self.bea)["sign_in_stamp"]
        eve = self.in_root_mode()

        password = shown_password(self.press(self.bea, eve))

        # The old password.
        self.assertFalse(signs_in(BEA, RIGHT))
        # The old app and its codes.
        self.assertFalse(second_step.has_authenticator(self.bea.pk))
        self.assertFalse(has_secret(self.bea))
        self.clock += 30
        self.assertFalse(second_step.check_code(self.bea, self.code(secret)))
        # The old sign-ins.
        for client in (done, waiting):
            self.assertIsNone(self.person_in(client))
        self.assertNotEqual(stored(self.bea)["sign_in_stamp"], stamp)
        # And the new password, to be changed.
        self.assertTrue(Person.objects.get(pk=self.bea.pk).must_change_password)
        self.assertTrue(signs_in(BEA, password))
        self.assertRedirects(
            self.device(BEA, password).get("/awaiting-merge/"),
            "/change-password/",
            fetch_redirect_response=False,
        )
        # Eve is still signed in and in root mode.
        self.assertEqual(eve.get(reset_page(self.bea)).status_code, 200)

    def test_the_log_says_who_did_it(self):
        self.with_app(self.bea)
        eve = self.in_root_mode()
        self.press(self.bea, eve)
        lines = Change.objects.filter(record_id=self.bea.pk, part="password", op="update")
        self.assertEqual(
            [(line.actor_id, line.before, line.after) for line in lines],
            [(self.eve.pk, None, None)],
        )
        logged = RootLogEntry.objects.filter(record_id=self.bea.pk, part="password")
        self.assertEqual(
            [(line.actor_id, line.before, line.after) for line in logged],
            [(self.eve.pk, None, None)],
        )

    def test_the_function_returns_the_password_and_leaves_the_object_up_to_date(self):
        self.with_app(self.bea)
        password = temporary.reset_sign_in(self.bea, by=SYSTEM)
        self.assertRegex(password, rf"\A{SHAPE.pattern}\Z")
        self.assertTrue(self.bea.check_password(password))
        self.assertTrue(self.bea.must_change_password)
        self.assertEqual(self.bea.sign_in_stamp, stored(self.bea)["sign_in_stamp"])

    def test_it_works_for_someone_with_no_app(self):
        """Used before giving them power."""
        theirs = self.device(BEA)
        eve = self.in_root_mode()
        password = shown_password(self.press(self.bea, eve))
        self.assertIsNone(self.person_in(theirs))
        self.assertFalse(signs_in(BEA, RIGHT))
        self.assertTrue(Person.objects.get(pk=self.bea.pk).must_change_password)
        client = self.device(BEA, password)
        changed = client.post(
            "/change-password/",
            {"current_password": password, "new_password": CHOSEN, "new_password_again": CHOSEN},
        )
        self.assertEqual(changed.status_code, 302)
        # Then given the access, they are sent to set up an app.
        give(self.bea.pk, tag="TagAdmin", by=SYSTEM)
        self.assert_code_due(client)
        self.assertRedirects(
            client.get("/code/"), "/code/set-up/", fetch_redirect_response=False
        )

    def test_if_any_part_fails_nothing_changes(self):
        done, waiting = self.with_app(self.bea)
        before = self.state_of(self.bea)
        kept_stamp = self.bea.sign_in_stamp
        ran = []

        def after_the_reset(person, *args, **kwargs):
            # The app really has gone by now, inside the transaction.
            self.assertFalse(second_step.has_authenticator(person.pk))
            self.assertNotEqual(stored(self.bea)["sign_in_stamp"], before[0]["sign_in_stamp"])
            ran.append(True)
            raise Refusal("The password could not be stored.")

        def reset_then_break(person, by):
            second_step.reset(person, by)
            ran.append(True)
            raise RuntimeError("broke")

        for how, name, instead, raised in (
            ("reset() raises", "reset", RuntimeError("broke"), RuntimeError),
            ("reset() raises part way", "reset", reset_then_break, RuntimeError),
            ("the password can't be stored", "store_password", after_the_reset, Refusal),
        ):
            with self.subTest(how):
                with (
                    mock.patch.object(temporary, name, side_effect=instead),
                    self.assertRaises(raised),
                ):
                    temporary.reset_sign_in(self.bea, by=SYSTEM)
                self.assertEqual(self.state_of(self.bea), before)
                self.assertEqual(self.bea.sign_in_stamp, kept_stamp)
                self.assertTrue(second_step.has_authenticator(self.bea.pk))
                self.assertEqual(self.person_in(done), self.bea)
                self.assertEqual(self.person_in(waiting), self.bea)
                self.assertTrue(signs_in(BEA, RIGHT))
        self.assertEqual(len(ran), 2)

    def test_busy_says_so_and_changes_nothing(self):
        self.with_app(self.bea)
        eve = self.in_root_mode()
        seen = seen_on(self.open_page(self.bea, eve))
        before = self.state_of(self.bea)
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            response = self.press(self.bea, eve, seen=seen)
        self.assertContains(response, "The site is busy", status_code=503)
        self.assertEqual(self.state_of(self.bea), before)


class MeanwhileTests(ResettingTestCase):
    def test_a_sign_in_past_the_old_password_when_it_lands_leaves_nobody_signed_in(self):
        """Someone who has the old password is signing in just as the sign-in is reset."""
        give(self.bea.pk, tag="MedicalReader", by=SYSTEM)
        self.enrol(BEA)

        def reset_it():
            temporary.reset_sign_in(Person.objects.get(pk=self.bea.pk), by=SYSTEM)

        with meanwhile(sign_in_view, "finish_sign_in", reset_it):
            client = self.device(BEA)
        self.assertIsNone(self.person_in(client))
        # So there is no setting up an app of their own.
        response = client.get("/code/set-up/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/sign-in/"))
        self.assertFalse(second_step.has_authenticator(self.bea.pk))


class WhoMayTests(ResettingTestCase):
    def test_only_root_mode_may(self):
        self.with_app(self.bea)
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        admin = self.with_code(ADA)  # AccountManager with TagAdmin
        holder = make_person(DAN, name="Dan")  # holds root, and is not in root mode
        for tag in ("Staff", "AccountManager", "root"):
            give(holder.pk, tag=tag, by=SYSTEM)
        dan = self.with_code(DAN)
        before = self.state_of(self.bea)
        seen = str(versions(self.bea)["password"])
        for client in (admin, dan):
            self.assertEqual(client.get(reset_page(self.bea)).status_code, 403)
            response = client.post(reset_page(self.bea), {"seen": seen})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("reset-sign-in", client.get(PEOPLE).content.decode())
        for by in (
            Actor(self.ada.pk),
            Actor(holder.pk),
            Actor(self.ada.pk, root_mode=True),  # says so, and holds no root
        ):
            with self.subTest(by), self.assertRaisesMessage(Refusal, NOT_ANY_MORE):
                temporary.reset_sign_in(self.bea, by=by)
        self.assertEqual(self.state_of(self.bea), before)

    def test_signed_out_people_change_nothing(self):
        before = self.state_of(self.bea)
        client = Client()
        seen = str(versions(self.bea)["password"])
        for response in (
            client.get(reset_page(self.bea)),
            client.post(reset_page(self.bea), {"seen": seen}),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/sign-in/?next=/people/"))
        self.assertEqual(self.state_of(self.bea), before)

    def test_the_form_needs_the_token_that_stops_other_sites_sending_it(self):
        eve = self.in_root_mode()
        client = Client(enforce_csrf_checks=True)
        client.cookies = eve.cookies
        before = self.state_of(self.bea)
        seen = str(versions(self.bea)["password"])
        response = client.post(reset_page(self.bea), {"seen": seen})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.state_of(self.bea), before)

    def test_root_taken_away_meanwhile_stops_it(self):
        eve = self.in_root_mode()
        self.with_app(self.bea)
        for email in (CAT, DAN):  # two must be left, so hers can go
            give(make_person(email).pk, tag="root", by=SYSTEM)
        seen = seen_on(self.open_page(self.bea, eve))
        before = self.state_of(self.bea)

        def lose_root():
            take_away(Grant.objects.get(person_id=self.eve.pk, tag="root"), by=SYSTEM)

        with meanwhile(temporary, "hash_password", lose_root):
            response = self.press(self.bea, eve, seen=seen)
        self.assertContains(response, NOT_ANY_MORE)
        self.assertNotRegex(response.content.decode(), SHAPE)
        self.assertEqual((stored(self.bea), app_of(self.bea)), before[:2])

    def test_not_for_your_own_or_a_deleted_account(self):
        eve = self.in_root_mode()
        no_email = make_person("", name="Cat")
        give_app(self.bea)
        save(Delete(self.bea), by=SYSTEM)
        for person, why, by in (
            (self.eve, YOUR_OWN_SIGN_IN, Actor(self.eve.pk, root_mode=True)),
            (self.bea, DELETED, SYSTEM),
            (no_email, NO_EMAIL, SYSTEM),
        ):
            with self.subTest(why):
                before = self.state_of(person)
                page = self.open_page(person, eve)
                self.assertContains(page, why)
                self.assertNotContains(page, 'name="seen"')  # no button
                # Pressed all the same, with what the form would have sent.
                response = self.press(person, eve, seen=str(versions(person)["password"]))
                self.assertContains(response, why)
                self.assertNotRegex(response.content.decode(), SHAPE)
                with self.assertRaisesMessage(Refusal, why.replace("&#x27;", "'")):
                    temporary.reset_sign_in(person, by=by)
                self.assertEqual(self.state_of(person), before)
        # Nothing is said of who the deleted account was.
        page = self.open_page(self.bea, eve)
        self.assertNotContains(page, BEA)
        self.assertNotRegex(page.content.decode(), BEAS_NAME)

    def test_someone_deleted_while_it_was_being_made_is_not_named(self):
        eve = self.in_root_mode()
        seen = seen_on(self.open_page(self.bea, eve))
        with meanwhile(temporary, "hash_password", lambda: save(Delete(self.bea), by=SYSTEM)):
            response = self.press(self.bea, eve, seen=seen)
        self.assertContains(response, DELETED)
        self.assertNotContains(response, BEA)
        self.assertNotRegex(response.content.decode(), BEAS_NAME)

    def test_an_account_that_is_not_there(self):
        eve = self.in_root_mode()
        nowhere = f"{PEOPLE}{Grant.objects.first().pk}/reset-sign-in/"
        self.assertEqual(eve.get(nowhere).status_code, 404)
        self.assertEqual(eve.post(nowhere, {"seen": ""}).status_code, 404)


class OnceTests(ResettingTestCase):
    def test_reloading_does_not_reset_again(self):
        eve = self.in_root_mode()
        seen = seen_on(self.open_page(self.bea, eve))
        password = shown_password(self.press(self.bea, eve, seen=seen))
        give_app(self.bea)  # set up since
        before = self.state_of(self.bea)
        for _ in range(2):  # a reload sends the same form again
            again = self.press(self.bea, eve, seen=seen)
            self.assertContains(again, CHANGED_SINCE)
            self.assertNotRegex(again.content.decode(), SHAPE)
        self.assertEqual(self.state_of(self.bea), before)
        self.assertTrue(signs_in(BEA, password))
        with self.assertRaisesMessage(Refusal, CHANGED_SINCE):
            temporary.reset_sign_in(self.bea, by=SYSTEM, seen=seen)
        self.assertEqual(self.state_of(self.bea), before)
        # Opened again on purpose, it works.
        self.assertNotEqual(shown_password(self.press(self.bea, eve)), password)

    def test_a_form_that_does_not_say_what_it_saw_does_nothing(self):
        eve = self.in_root_mode()
        before = self.state_of(self.bea)
        self.assertContains(eve.post(reset_page(self.bea)), CHANGED_SINCE)
        self.assertEqual(self.state_of(self.bea), before)


class PageTests(ResettingTestCase):
    def test_the_page_says_to_make_sure_first_and_what_happens_next(self):
        eve = self.in_root_mode()
        page = self.open_page(self.bea, eve)
        address = reset_page(self.bea)
        self.assertContains(page, "<bdi>Bea</bdi>")
        self.assertContains(page, f'<form method="post" action="{address}" data-read-first>')
        html = page.content.decode()
        self.assertLess(html.index(MAKE_SURE), html.index('<button type="submit">Reset'))
        self.assertNotContains(page, WHAT_NEXT)
        result = self.press(self.bea, eve)
        password = shown_password(result)
        self.assertContains(result, f"<p>{WHAT_NEXT}</p>")
        self.assertNotContains(result, "wait until they have done that")
        self.assertContains(result, HOW_TO_SIGN_IN)
        self.assertContains(
            result,
            f'<p class="temporary" translate="no" data-shown-once>{password}</p>',
            html=False,
        )

    def test_the_list_of_people_links_to_it_in_root_mode(self):
        eve = self.in_root_mode()
        response = eve.get(PEOPLE)
        self.assertContains(response, f'href="{reset_page(self.bea)}"')
        self.assertContains(response, f'href="{reset_page(self.ada)}"')
        self.assertNotContains(response, f'href="{reset_page(self.eve)}"')
        self.assertNotContains(self.browser.get(PEOPLE), "reset-sign-in")


class SecretTests(ResettingTestCase):
    def test_the_password_is_shown_once_and_never_logged(self):
        lines = []

        class Keep(logging.Handler):
            def emit(self, record):
                lines.append(self.format(record))

        keep = Keep(level=1)
        for name in ("", "django", "django.request", "django.db.backends", "people", "core"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.addHandler(keep)
            self.addCleanup(logger.removeHandler, keep)
            logger.setLevel(1)

        self.with_app(self.bea)
        eve = self.in_root_mode()  # so that the root log is written too
        with override_settings(DEBUG=True):  # Django then logs every query with its values
            response = self.press(self.bea, eve)
        self.assertTrue(lines)
        password = shown_password(response)
        self.assertEqual(response.status_code, 200)  # not sent on to another address
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn(password, "\n".join(lines))
        self.assertNotIn(password, everything_stored())  # the change log and root log too
        self.assertNotIn(password, str(dict(response.headers)))
        self.assertNotIn(password, str(response.cookies))
        self.assertNotIn(password, str(eve.cookies))
        self.assertNotIn(password, str(dict(eve.session)))
        for address in (PEOPLE, reset_page(self.bea), "/", "/root-log/"):
            self.assertNotContains(eve.get(address), password)

    def test_an_error_report_shows_no_temporary_password(self):
        reports, made = [], []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        real = temporary.make_temporary_password

        def noted():
            made.append(real())
            return made[-1]

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        eve = self.in_root_mode()
        eve.raise_request_exception = False
        seen = seen_on(self.open_page(self.bea, eve))
        for broken in (
            "people.temporary.reset",
            "people.temporary.store_password",
            "people.views.people.render",
        ):
            with (
                self.subTest(broken),
                mock.patch.object(temporary, "make_temporary_password", noted),
                mock.patch(broken, side_effect=RuntimeError("broke")),
                self.assertLogs("django.request", "ERROR") as logged,
            ):
                self.press(self.bea, eve, seen=seen)
                self.assertIn("RuntimeError", reports[-1])
                self.assertNotIn(made[-1], reports[-1])
                self.assertNotIn(made[-1], "\n".join(logged.output))
        self.assertEqual(len(reports), 3)


class WrongTriesTests(ResettingTestCase):
    def test_wrong_tries_are_forgotten(self):
        self.with_app(self.bea)
        for _ in range(failures.LIMIT):
            Client().post(
                "/sign-in/", {"email": BEA, "password": WRONG}, REMOTE_ADDR="192.0.2.1"
            )
        for number in range(failures.CODE_LIMIT):
            failures.count_code_try(BEA, f"198.51.100.{number}", self.bea.pk)
        failures.note(CAT, "192.0.2.1")  # someone else's, which stays
        self.assertTrue(failures.is_locked(BEA, "192.0.2.1"))
        self.assertIsNone(failures.count_code_try(BEA, "203.0.113.9", self.bea.pk))
        UsedCode.objects.get_or_create(person_id=self.bea.pk, step=1)

        password = temporary.reset_sign_in(self.bea, by=SYSTEM)

        self.assertEqual(FailedSignIn.objects.count(), 1)
        self.assertFalse(failures.is_locked(BEA, "192.0.2.1"))
        self.assertFalse(UsedCode.objects.filter(person_id=self.bea.pk).exists())
        self.assertTrue(signs_in(BEA, password))


class WarningTests(ResettingTestCase):
    """The warning about access, for those with no authenticator app."""

    def setUp(self):
        super().setUp()
        self.cat = make_person(CAT, name="Cat")
        self.dan = make_person(DAN, name="Dan")
        give_app(self.dan)

    def medics(self):
        """A Role that Bea, Cat and Dan hold, which gives nothing yet."""
        role = Role(name="Medics", tags=[])
        save(Create(role), by=SYSTEM)
        for person in (self.bea, self.cat, self.dan):
            give(person.pk, role=role, by=SYSTEM)
        return role

    def warning_for(self, client, role):
        """The warning on adding MedicalReader to this Role."""
        address = f"/roles/{role.pk}/"
        form = client.get(address)
        response = client.post(
            address,
            {"state": form.context["state"], "name": role.name, "tags": ["MedicalReader"]},
        )
        self.assertTemplateUsed(response, "change_warning.html")
        return response

    def test_the_warning_links_to_it_in_root_mode(self):
        role = self.medics()
        eve = self.in_root_mode()
        response = self.warning_for(eve, role)
        html = response.content.decode()
        self.assertEqual(html.count(LINK_TEXT), 2)
        for person in (self.bea, self.cat):
            self.assertIn(f'<a href="{reset_page(person)}">{LINK_TEXT}', html)
            self.open_page(person, eve)
        self.assertNotIn(reset_page(self.dan), html)  # has an app
        self.assertNotContains(response, ASK)
        self.assertContains(response, ALREADY_RESET, count=2)

    def test_there_is_no_link_for_your_own(self):
        eve = self.in_root_mode()
        # As if nobody had an app, Eve's own included.
        with mock.patch.object(access_change, "_has_app", lambda person_id: False):
            response = eve.post(f"/access/{self.eve.pk}/give/", {"tag": "MedicalReader"})
        self.assertContains(response, "has no authenticator app")
        self.assertNotContains(response, LINK_TEXT)
        self.assertNotContains(response, ASK)
        self.assertNotContains(response, "already reset")

    def test_without_root_mode_the_warning_says_who_can(self):
        role = self.medics()
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        admin = self.with_code(ADA)
        response = self.warning_for(admin, role)
        self.assertContains(response, ASK, count=2)
        self.assertContains(response, ASK_ONLY, count=2)
        self.assertContains(response, ALREADY_RESET, count=2)
        self.assertNotContains(response, SWITCH)
        self.assertNotContains(response, LINK_TEXT)
        self.assertNotContains(response, "reset-sign-in")

    def test_a_root_holder_out_of_root_mode_is_told_they_can_switch(self):
        holder = make_person("eve@example.org", name="Eve")
        for tag in ("TagAdmin", "root"):
            give(holder.pk, tag=tag, by=SYSTEM)
        client = self.with_code("eve@example.org")
        response = client.post(f"/access/{self.bea.pk}/give/", {"tag": "MedicalReader"})
        self.assertTemplateUsed(response, "change_warning.html")
        self.assertContains(response, SWITCH, count=1)
        self.assertContains(response, ALREADY_RESET, count=1)
        self.assertNotContains(response, LINK_TEXT)
        self.assertNotContains(response, "reset-sign-in")

    def test_neither_is_said_of_someone_with_an_app(self):
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        admin = self.with_code(ADA)
        eve = self.in_root_mode()
        for client in (admin, eve):
            response = client.post(f"/access/{self.dan.pk}/give/", {"tag": "MedicalReader"})
            self.assertTemplateUsed(response, "change_warning.html")
            self.assertNotContains(response, LINK_TEXT)
            self.assertNotContains(response, ASK)
            self.assertNotContains(response, "already reset")


class CommandTests(ResettingTestCase):
    def run_command(self, email):
        out, err = io.StringIO(), io.StringIO()
        call_command("reset_sign_in", email, stdout=out, stderr=err)
        return out.getvalue() + err.getvalue()

    def test_the_command_prints_the_password_and_nothing_else_secret(self):
        done, waiting = self.with_app(self.bea)
        secret = self.secrets[BEA]
        before = stored(self.bea), app_of(self.bea)

        printed = self.run_command("  BEA@Example.org ")

        (password,) = SHAPE.findall(printed)
        after = stored(self.bea)
        for hidden in (
            secret,
            before[0]["password"],
            before[0]["sign_in_stamp"],
            before[1][0]["secret"],
            after["password"],
            after["sign_in_stamp"],
            BEA,
            RIGHT,
        ):
            self.assertNotIn(hidden, printed)
        self.assertNotIn("argon2", printed)
        self.assertNotIn("md5", printed)  # the tests' hasher
        self.assertNotIn(password, everything_stored())
        self.assertFalse(second_step.has_authenticator(self.bea.pk))
        self.assertTrue(after["must_change_password"])
        self.assertTrue(signs_in(BEA, password))
        for client in (done, waiting):
            self.assertIsNone(self.person_in(client))
        lines = Change.objects.filter(record_id=self.bea.pk, part="password", op="update")
        self.assertEqual([line.actor_id for line in lines], [None])

    def test_the_command_says_why_not_and_quotes_nothing(self):
        save(Delete(self.bea), by=SYSTEM)
        before = self.state_of(self.bea)
        for email, why in (
            ("nobody@example.org", "There is no account with that email."),
            (BEA, DELETED),
            ("  ", "Give an email address."),
        ):
            with self.subTest(why):
                with self.assertRaisesMessage(CommandError, why) as caught:
                    self.run_command(email)
                self.assertNotIn("example.org", str(caught.exception))
        self.assertEqual(self.state_of(self.bea), before)

    def test_the_command_says_when_the_site_is_busy(self):
        before = self.state_of(self.bea)
        with every_turn_taken(), self.assertRaisesMessage(CommandError, "The site is busy"):
            self.run_command(BEA)
        self.assertEqual(self.state_of(self.bea), before)


class LockTests(Resetting, BunnyTransactionTestCase):
    """Real transactions, so that whether one is open means something."""

    def test_the_password_is_hashed_before_the_database_is_locked(self):
        locked = []
        real_hash, real_reset = temporary.hash_password, temporary.reset

        def hash_password(raw):
            locked.append(("hash", connection.in_atomic_block))
            return real_hash(raw)

        def reset(person, by):
            locked.append(("reset", connection.in_atomic_block))
            return real_reset(person, by)

        with (
            mock.patch.object(temporary, "hash_password", hash_password),
            mock.patch.object(temporary, "reset", reset),
        ):
            temporary.reset_sign_in(self.bea, by=SYSTEM)
        self.assertEqual(locked, [("hash", False), ("reset", True)])
