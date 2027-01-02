"""The second step: a code from an authenticator app."""

import base64
import datetime
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from unittest import mock

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.signals import got_request_exception
from django.db import connection
from django.test import Client, SimpleTestCase
from django.urls import get_resolver, reverse
from django.utils import timezone
from django.views.debug import ExceptionReporter

from bunnyarchives.keys import BadKey, get_key
from core.grants import give, take_away
from core.merge import save_or_keep
from core.models import AwaitingMerge, Change, Role
from core.roles import install_default_roles
from core.save import (
    SYSTEM,
    Actor,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    save,
    versions,
)
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import failures, second_step
from people.models import Authenticator, FailedSignIn, Person, UsedCode
from people.sign_in import end_sign_ins, set_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    make_person,
    meanwhile,
    open_sign_up,
    same_browser,
)

ADA, BEA, CAT = "ada@example.org", "bea@example.org", "cat@example.org"
ENTER, SET_UP = "/code/", "/code/set-up/"
NEEDING = ("root", "TagAdmin", "MedicalReader")
WRONG_CODE = "That code didn&#x27;t work."
LOCKED = "Too many wrong tries. Wait 15 minutes"
USED = "That code has already been used."
REMOVE_OLD = f"Remove any earlier bunnyarchives entry for {ADA} from your app"
OLD_ENTRY = f"already has a bunnyarchives entry for {ADA}, remove it"
NEW_KEY = "This is a new key."


class CodeClock:
    """What the tests of codes share: a clock for them that stands still, and the steps.

    Only the codes go by it, so that it can't upset the order of what is saved.
    """

    def start_clock(self):
        self.clock = int(time.time()) // 30 * 30 + 15  # the middle of a half-minute
        self.enterContext(mock.patch.object(second_step, "_now", side_effect=lambda: self.clock))

    def code(self, secret, ago=0):
        """What the app showed `ago` seconds ago."""
        return pyotp.TOTP(secret).at(self.clock - ago)

    def wrong_code(self, secret):
        """Six digits that are not the code of any half-minute now accepted."""
        near = {self.code(secret, ago) for ago in (-30, 0, 30)}
        return next(code for code in (f"{n:06d}" for n in range(10)) if code not in near)

    def device(self, email=ADA, password=RIGHT, ip="192.0.2.1", client=None):
        """A browser, new unless one is given, that has sent the sign-in form."""
        client = client or Client()
        data = {"email": email, "password": password}
        response = client.post("/sign-in/", data, REMOTE_ADDR=ip)
        self.assertEqual(response.status_code, 302, "not signed in")
        return client

    def send(self, client, code, address=ENTER, ip="192.0.2.1", **data):
        return client.post(address, {"code": code, **data}, REMOTE_ADDR=ip)

    def shown_secret(self, client):
        """The secret on the set-up page."""
        page = client.get(SET_UP)
        self.assertEqual(page.status_code, 200)
        return page.context["setup"].secret

    def enrol(self, email=ADA):
        """Give this holder an authenticator app, through the set-up page. Returns its secret.

        The code used to confirm it is the last half-minute's, so the present one is unused.
        """
        client = self.device(email)
        secret = self.shown_secret(client)
        response = self.send(client, self.code(secret, ago=30), SET_UP)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        client.post("/sign-out/")
        return secret

    def person_in(self, client):
        user = client.get("/code/").wsgi_request.user
        return user if user.is_authenticated else None

    def assert_code_due(self, client):
        response = client.get("/awaiting-merge/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"].split("?")[0], ENTER)

    def assert_code_not_due(self, client):
        self.assertEqual(client.get("/awaiting-merge/").status_code, 200)


class SecondStepTestCase(CodeClock, BunnyTestCase):
    def setUp(self):
        self.start_clock()
        self.ada = make_person(ADA, name="Ada")
        self.bea = make_person(BEA, name="Bea")

    def holder(self, person=None, tag="MedicalReader"):
        return give((person or self.ada).pk, tag=tag, by=SYSTEM)

    def with_app(self, email=ADA):
        """Make them a holder with an app. Returns the secret."""
        person = Person.objects.get(email=email)
        self.holder(person)
        return self.enrol(email)


class WhoIsAskedTests(SecondStepTestCase):
    def test_holders_enter_a_code_after_their_password(self):
        for tag in NEEDING:
            with self.subTest(tag):
                email = f"{tag.lower()}@example.org"
                self.holder(make_person(email), tag)
                secret = self.enrol(email)
                client = self.device(email)
                self.assert_code_due(client)
                self.assertContains(client.get(ENTER), "Enter your code")
                response = self.send(client, self.code(secret))
                self.assertRedirects(response, "/", fetch_redirect_response=False)
                self.assert_code_not_due(client)
                self.assertIn(tag, client.get("/").wsgi_request.viewer.active)

    def test_also_when_the_tag_comes_through_a_role(self):
        install_default_roles(by=SYSTEM)
        director = Role.objects.get(default_key="Director")
        give(self.ada.pk, role=director, by=SYSTEM)
        secret = self.enrol()
        client = self.device()
        self.assert_code_due(client)
        self.send(client, self.code(secret))
        self.assertIn("TagAdmin", client.get("/").wsgi_request.viewer.active)

    def test_others_are_not_asked(self):
        for tag in ("Staff", "CheckIn", "AccountManager"):
            self.holder(tag=tag)
        for email in (ADA, BEA):
            client = self.device(email)
            self.assert_code_not_due(client)
            viewer = client.get("/").wsgi_request.viewer
            self.assertEqual(viewer.active, viewer.held)

    def test_someone_who_needs_no_code_is_sent_away_from_the_code_pages(self):
        client = self.device()
        before = Change.objects.count()
        for address in (ENTER, SET_UP):
            for response in (client.get(address), self.send(client, "123456", address)):
                self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(Change.objects.count(), before)
        self.assertFalse(Authenticator.all_objects.exists())
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertNotIn("waiting_secret", client.session)

    def test_so_is_someone_who_has_entered_theirs(self):
        secret = self.with_app()
        client = self.device()
        self.send(client, self.code(secret))
        for address in (ENTER, SET_UP):
            self.assertRedirects(client.get(address), "/", fetch_redirect_response=False)

    def test_signed_out_people_are_sent_to_sign_in(self):
        for address in (ENTER, SET_UP):
            for response in (self.client.get(address), self.send(self.client, "123456", address)):
                self.assertRedirects(
                    response, f"/sign-in/?next={address}", fetch_redirect_response=False
                )

    def test_new_holder_sets_up_the_app_at_their_next_page(self):
        client = self.device()
        self.assert_code_not_due(client)
        self.holder()
        self.assertRedirects(
            client.get("/change-password/"),
            "/code/?next=/change-password/",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            client.get("/code/?next=/change-password/"),
            "/code/set-up/?next=/change-password/",
            fetch_redirect_response=False,
        )
        secret = self.shown_secret(client)
        response = self.send(client, self.code(secret), SET_UP, next="/change-password/")
        self.assertRedirects(response, "/change-password/", fetch_redirect_response=False)
        self.assert_code_not_due(client)

    def test_the_new_tag_does_nothing_until_then(self):
        client = self.device()
        self.holder(tag="TagAdmin")
        self.holder(tag="CheckIn")
        viewer = client.get("/").wsgi_request.viewer
        self.assertEqual(viewer.held, {"TagAdmin", "CheckIn"})
        self.assertEqual(viewer.active, {"CheckIn"})
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), SET_UP)
        self.assertEqual(client.get("/").wsgi_request.viewer.active, {"TagAdmin", "CheckIn"})

    def test_already_signed_in_without_a_code_is_asked_for_one(self):
        grant = self.holder()
        secret = self.enrol()
        take_away(grant, by=SYSTEM)
        client = self.device()  # no code is needed just now
        self.assert_code_not_due(client)
        self.holder()  # given again
        self.assert_code_due(client)
        self.assertRedirects(client.get(SET_UP), ENTER, fetch_redirect_response=False)
        self.send(client, self.code(secret))
        self.assert_code_not_due(client)


class NothingElseTests(SecondStepTestCase):
    """While a code is due."""

    def every_address(self):
        item = AwaitingMerge.objects.get()
        for route in get_resolver("bunnyarchives.urls").url_patterns:
            for pattern in getattr(route, "url_patterns", [route]):
                # Any ID will do: a code is asked for before anything is looked up.
                arguments = {name: item.pk for name in pattern.pattern.converters}
                yield pattern.name, reverse(pattern.name, kwargs=arguments)

    def kept_edit(self):
        """An edit of Ada's that is waiting to be settled."""
        old = versions(self.bea)
        save(Update(self.bea, {"name": "Beatrice"}, old), by=SYSTEM)
        save_or_keep(Update(self.bea, {"name": "Bee"}, old), by=Actor(self.ada.pk))

    def test_nothing_else_can_be_reached_or_changed(self):
        open_sign_up(self)
        self.kept_edit()
        self.holder()
        client = self.device()
        before = Change.objects.count()
        stored = Person.objects.values().get(pk=self.ada.pk)
        data = {
            "current_password": RIGHT,
            "new_password": "a made up passphrase",
            "new_password_again": "a made up passphrase",
            "email": CAT,
            "name": "Cat",
            "password": "a made up passphrase",
            "password_again": "a made up passphrase",
        }
        for name, address in self.every_address():
            if name in ("enter_code", "set_up_code", "sign_out"):
                continue
            with self.subTest(name):
                for response in (client.get(address), client.post(address, data)):
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response["Location"].split("?")[0], ENTER)
                    self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(Change.objects.count(), before)
        self.assertEqual(Person.objects.values().get(pk=self.ada.pk), stored)
        self.assertFalse(Person.objects.filter(email=CAT).exists())
        self.assertFalse(AwaitingMerge.objects.get().settled)

    def test_signing_out_is_allowed(self):
        self.holder()
        client = self.device()
        response = client.post("/sign-out/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertIsNone(self.person_in(client))

    def test_the_header_offers_only_what_can_be_used(self):
        secret = self.with_app()
        client = self.device()
        page = client.get(ENTER)
        self.assertContains(page, "Sign out")
        self.assertNotContains(page, 'href="/change-password/"')
        self.assertNotContains(page, 'href="/awaiting-merge/"')
        self.send(client, self.code(secret))
        self.assertContains(client.get("/"), 'href="/change-password/"')

    def test_a_temporary_password_is_changed_first(self):
        set_password(self.ada, RIGHT, by=SYSTEM, must_change=True)
        self.holder()
        client = self.device()
        for address in ("/", ENTER, SET_UP, "/awaiting-merge/"):
            self.assertRedirects(
                client.get(address), "/change-password/", fetch_redirect_response=False
            )
        self.assertEqual(client.get("/change-password/").status_code, 200)
        data = {
            "current_password": RIGHT,
            "new_password": "a made up passphrase",
            "new_password_again": "a made up passphrase",
        }
        self.assertRedirects(
            client.post("/change-password/", data),
            "/change-password/",
            fetch_redirect_response=False,
        )
        # Now the code step: and no more changing the password without it.
        self.assertRedirects(
            client.get("/change-password/"),
            "/code/?next=/change-password/",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            client.get(ENTER), SET_UP, fetch_redirect_response=False
        )
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), SET_UP)
        self.assert_code_not_due(client)

    def test_you_are_brought_back_after_the_code(self):
        secret = self.with_app()
        client = self.device()
        page = client.get("/code/?next=/awaiting-merge/")
        self.assertContains(page, '<input type="hidden" name="next" value="/awaiting-merge/">')
        wrong = self.send(client, self.wrong_code(secret), next="/awaiting-merge/")
        self.assertContains(wrong, '<input type="hidden" name="next" value="/awaiting-merge/">')
        response = self.send(client, self.code(secret), next="/awaiting-merge/")
        self.assertRedirects(response, "/awaiting-merge/", fetch_redirect_response=False)

    def test_but_never_to_another_site(self):
        secret = self.with_app()
        for count, elsewhere in enumerate(
            ("https://example.com/", "//example.com/", "/\\example.com", "javascript:alert(1)")
        ):
            with self.subTest(elsewhere):
                self.clock += 30  # a code works only once
                client = self.device()
                page = client.get(ENTER, {"next": elsewhere})
                self.assertContains(page, '<input type="hidden" name="next" value="">')
                response = self.send(client, self.code(secret), next=elsewhere)
                self.assertRedirects(response, "/", fetch_redirect_response=False)
                # Nor when no code is due any more.
                again = client.get(ENTER, {"next": elsewhere})
                self.assertRedirects(again, "/", fetch_redirect_response=False)


class CodeTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.with_app()
        self.clock += 60  # past the code used in setting up

    def test_code_with_a_space_or_from_the_last_half_minute(self):
        code = self.code(self.secret)
        self.assertTrue(second_step.check_code(self.ada, f" {code[:3]} {code[3:]} "))
        self.assertTrue(second_step.check_code(self.ada, self.code(self.secret, ago=30)))
        self.assertTrue(second_step.check_code(self.ada, self.code(self.secret, ago=-30)))

    def test_older_and_later_ones_are_wrong(self):
        for ago in (90, 60, -60):
            with self.subTest(ago):
                self.assertFalse(second_step.check_code(self.ada, self.code(self.secret, ago=ago)))

    def test_just_as_it_changes(self):
        shown = self.code(self.secret)
        self.clock += 15  # the next half-minute has this moment begun
        self.assertTrue(second_step.check_code(self.ada, shown))

    def test_anything_but_six_digits_is_wrong(self):
        code = self.code(self.secret)
        full_width = "".join(chr(ord(digit) - ord("0") + ord("０")) for digit in code)
        for text in ("", code[:5], code + "0", "abcdef", full_width, f"{code}\n", "-" + code):
            with self.subTest(ascii(text[-3:])):
                self.assertFalse(second_step.check_code(self.ada, text))
        self.assertTrue(second_step.check_code(self.ada, code))  # none of those used it up

    def test_someone_with_no_app_has_no_right_code(self):
        self.assertFalse(second_step.check_code(self.bea, self.code(self.secret)))

    def test_each_code_works_once(self):
        code = self.code(self.secret)
        self.assertTrue(second_step.check_code(self.ada, code))
        self.assertFalse(second_step.check_code(self.ada, code))
        client = self.device()
        self.assertContains(self.send(client, code), USED)
        self.assert_code_due(client)

    def test_the_code_that_confirmed_set_up_is_used(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), SET_UP)
        again = self.device(BEA)
        self.assertContains(self.send(again, self.code(secret)), USED)
        self.assert_code_due(again)

    def test_a_code_typed_with_a_space_on_the_page(self):
        client = self.device()
        code = self.code(self.secret)
        response = self.send(client, f"{code[:3]} {code[3:]}")
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_the_form_works_from_a_keyboard_and_a_phone(self):
        page = self.device().get(ENTER)
        self.assertContains(page, "<title>Enter your code – bunnyarchives</title>")
        self.assertContains(page, '<label for="code">Code from your authenticator app</label>')
        self.assertContains(page, 'autocomplete="one-time-code"')
        self.assertContains(page, 'inputmode="numeric"')
        self.assertContains(page, "autofocus")
        self.assertContains(page, '<button type="submit">')
        self.assertIn("no-store", page["Cache-Control"])


class SetUpTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.holder()
        self.client = self.device()

    def test_the_page_shows_a_qr_code_and_the_secret_as_text(self):
        page = self.client.get(SET_UP)
        secret = page.context["setup"].secret
        self.assertEqual(len(base64.b32decode(secret)), 20)  # 160 bits
        html = page.content.decode()
        for group in range(0, len(secret), 4):
            self.assertIn(f"<span>{secret[group:group + 4]}</span>", html)
        self.assertIn('role="img" aria-label="QR code', html)
        svg = html[html.index("<svg") : html.index("</svg>")]
        self.assertIn('fill="#fff"', svg)  # white behind, whatever the theme
        self.assertIn('stroke="#000"', svg)
        self.assertIn("viewBox", svg)
        self.assertNotIn("style=", html)  # the content security policy would drop it
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)

    def test_reloading_shows_the_same_secret(self):
        first = self.shown_secret(self.client)
        self.assertEqual(self.shown_secret(self.client), first)
        response = self.send(self.client, self.wrong_code(first), SET_UP)
        self.assertContains(response, WRONG_CODE)
        self.assertEqual(response.context["setup"].secret, first)

    def test_another_browser_gets_its_own(self):
        other = self.device()
        self.assertNotEqual(self.shown_secret(self.client), self.shown_secret(other))

    def test_set_up_is_not_saved_until_a_code_is_right(self):
        secret = self.shown_secret(self.client)
        self.assertFalse(Authenticator.all_objects.exists())
        self.assertContains(self.send(self.client, self.wrong_code(secret), SET_UP), WRONG_CODE)
        self.assertFalse(Authenticator.all_objects.exists())
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        self.send(self.client, self.code(secret), SET_UP)
        saved = Authenticator.objects.get()
        self.assertEqual(saved.person_id, self.ada.pk)
        self.assertIsNotNone(saved.confirmed_at)
        self.assertTrue(second_step.has_authenticator(self.ada.pk))
        self.assertFalse(second_step.has_authenticator(self.bea.pk))
        line = Change.objects.get(record_kind="authenticator", part="secret")
        self.assertEqual((line.actor_id, line.before, line.after), (self.ada.pk, None, None))

    def test_a_code_sent_with_no_secret_waiting_saves_nothing(self):
        response = self.send(self.client, "123456", SET_UP)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Authenticator.all_objects.exists())
        self.assertFalse(FailedSignIn.objects.exists())  # there was nothing to guess at

    def test_the_secret_page_is_never_stored_by_the_browser(self):
        secret = self.shown_secret(self.client)
        for response in (
            self.client.get(SET_UP),
            self.send(self.client, self.wrong_code(secret), SET_UP),
        ):
            self.assertContains(response, "<svg")
            self.assertIn("no-store", response["Cache-Control"])

    def test_a_waiting_secret_is_held_only_encrypted(self):
        secret = self.shown_secret(self.client)
        held = self.client.session["waiting_secret"]
        self.assertNotIn(secret, json.dumps(dict(self.client.session)))
        for session in Session.objects.all():
            self.assertNotIn(secret, json.dumps(session.get_decoded()))
        opened = Fernet(get_key("authenticator")).decrypt(held).decode()
        self.assertIn(secret, opened)
        with self.assertRaises(InvalidToken):
            Fernet(base64.urlsafe_b64encode(bytes(32))).decrypt(held)

    def test_a_waiting_secret_is_only_for_the_one_it_was_made_for(self):
        secret = self.shown_secret(self.client)
        held = self.client.session["waiting_secret"]
        self.holder(self.bea)
        hers = self.device(BEA)
        session = hers.session
        session["waiting_secret"] = held
        session.save()
        self.assertNotEqual(self.shown_secret(hers), secret)

    def test_secret_is_encrypted_with_its_own_key(self):
        secret = self.shown_secret(self.client)
        self.send(self.client, self.code(secret), SET_UP)
        stored = Authenticator.objects.values_list("secret", flat=True).get()
        self.assertNotIn(secret, stored)  # though read with the database key
        self.assertEqual(Fernet(get_key("authenticator")).decrypt(stored).decode(), secret)
        another = Fernet.generate_key().decode()
        real = get_key
        swapped = lambda name: another if name == "authenticator" else real(name)  # noqa: E731
        with mock.patch.object(second_step, "get_key", swapped):
            with self.assertRaisesMessage(BadKey, "authenticator") as raised:
                second_step.check_code(self.ada, self.code(secret, ago=-30))
        self.assertNotIn(secret, str(raised.exception))


class OnceSetUpTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.with_app()

    def stored(self):
        return list(Authenticator.all_objects.values())

    def test_set_up_is_refused_by_the_page(self):
        client = self.device()
        before = self.stored()
        for response in (client.get(SET_UP), self.send(client, "123456", SET_UP)):
            self.assertRedirects(response, ENTER, fetch_redirect_response=False)
        self.assertEqual(self.stored(), before)
        self.assertNotIn("waiting_secret", client.session)

    def test_and_by_the_functions(self):
        client = self.device()
        request = client.get(ENTER).wsgi_request
        before = self.stored()
        with self.assertRaises(Refusal):
            second_step.start_setup(self.ada)
        with self.assertRaises(Refusal):
            second_step.confirm_setup(request, "123456")
        self.assertEqual(self.stored(), before)

    def test_a_set_up_page_opened_earlier_elsewhere_is_no_use(self):
        self.holder(self.bea)
        first, second = self.device(BEA), self.device(BEA)
        one, two = self.shown_secret(first), self.shown_secret(second)
        self.send(first, self.code(one), SET_UP)
        response = self.send(second, self.code(two), SET_UP)
        self.assertRedirects(response, ENTER, fetch_redirect_response=False)
        self.assertEqual(Authenticator.objects.filter(person=self.bea).count(), 1)
        self.assert_code_due(second)
        self.clock += 30
        self.assertFalse(second_step.check_code(self.bea, self.code(two)))
        self.assertTrue(second_step.check_code(self.bea, self.code(one)))


class EachSignInTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.with_app()

    def signed_in_with_a_code(self):
        client = self.device()
        self.send(client, self.code(self.secret))
        self.assert_code_not_due(client)
        self.clock += 30
        return client

    def test_signing_in_again_asks_again(self):
        client = self.signed_in_with_a_code()
        # Django keeps what a session holds when the same person signs in again.
        self.device(client=client)
        self.assert_code_due(client)

    def test_signing_in_as_someone_else_asks(self):
        self.holder(self.bea)
        self.enrol(BEA)
        client = self.signed_in_with_a_code()
        self.device(BEA, client=client)
        self.assertEqual(client.get(ENTER).wsgi_request.user, self.bea)
        self.assert_code_due(client)

    def test_after_signing_out_too(self):
        client = self.signed_in_with_a_code()
        client.post("/sign-out/")
        self.device(client=client)
        self.assert_code_due(client)

    def test_the_session_gets_a_new_key_when_the_code_is_accepted(self):
        client = self.device()
        before = client.session.session_key
        old = Client()
        old.cookies["sessionid"] = before
        self.send(client, self.code(self.secret))
        self.assertNotEqual(client.session.session_key, before)
        self.assertFalse(Session.objects.filter(session_key=before).exists())
        self.assertIsNone(self.person_in(old))
        self.assert_code_not_due(client)

    def test_setting_up_gives_a_new_key_too(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        before = client.session.session_key
        self.send(client, self.code(secret), SET_UP)
        self.assertNotEqual(client.session.session_key, before)
        self.assertNotIn("waiting_secret", client.session)

    def test_the_code_stops_counting_when_the_sign_in_does(self):
        ended = self.signed_in_with_a_code()
        end_sign_ins(self.ada, by=SYSTEM)
        self.assertIsNone(self.person_in(ended))

        old = self.signed_in_with_a_code()
        with at(timezone.now() + datetime.timedelta(days=28, minutes=1)):
            self.assertIsNone(self.person_in(old))

    def test_changing_your_own_password_keeps_the_code_you_entered(self):
        client = self.signed_in_with_a_code()
        data = {
            "current_password": RIGHT,
            "new_password": "a made up passphrase",
            "new_password_again": "a made up passphrase",
        }
        client.post("/change-password/", data)
        self.assert_code_not_due(client)


class SignedOutMeanwhileTests(SecondStepTestCase):
    """A sign-out from another tab while a right code is being checked."""

    def assert_stays_signed_out(self, client, send):
        other = same_browser(client)
        with meanwhile(second_step, "note_code_entered", lambda: other.post("/sign-out/")):
            response = send()
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.person_in(client))
        self.assertIsNone(self.person_in(other))
        self.assertEqual([each.get_decoded() for each in Session.objects.all()], [])

    def test_entering_a_code(self):
        secret = self.with_app()
        client = self.device()
        self.assert_stays_signed_out(client, lambda: self.send(client, self.code(secret)))

    def test_setting_up_an_app(self):
        self.holder()
        client = self.device()
        secret = self.shown_secret(client)
        self.assert_stays_signed_out(
            client, lambda: self.send(client, self.code(secret), SET_UP)
        )


class CountingTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.with_app()

    def guess(self, client, times, ip="192.0.2.1"):
        return [self.send(client, self.wrong_code(self.secret), ip=ip) for _ in range(times)]

    def assert_locked(self, client, ip="192.0.2.1"):
        response = self.send(client, self.code(self.secret), ip=ip)
        self.assertContains(response, LOCKED)
        self.assert_code_due(client)

    def assert_accepted(self, client, ip="192.0.2.1"):
        response = self.send(client, self.code(self.secret), ip=ip)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_five_wrong_codes_lock(self):
        client = self.device()
        for response in self.guess(client, 5):
            self.assertContains(response, WRONG_CODE)
        self.assert_locked(client)
        response = self.client_class().post(
            "/sign-in/", {"email": ADA, "password": RIGHT}, REMOTE_ADDR="192.0.2.1"
        )
        self.assertContains(response, LOCKED)  # the same count as for passwords

    def test_wrong_passwords_and_codes_share_the_count(self):
        for _ in range(3):
            self.client.post(
                "/sign-in/", {"email": ADA, "password": WRONG}, REMOTE_ADDR="192.0.2.1"
            )
        client = self.device()
        self.guess(client, 2)
        self.assert_locked(client)

    def test_entering_the_password_again_does_not_reset_the_count(self):
        client = self.device()
        self.guess(client, 4)
        client.post("/sign-out/")
        client = self.device()
        self.assertEqual(FailedSignIn.objects.filter(address="192.0.2.1").count(), 4)
        self.guess(client, 1)
        self.assert_locked(client)

    def test_a_finished_sign_in_clears_the_count(self):
        client = self.device()
        self.guess(client, 4)
        self.assert_accepted(client)
        self.assertFalse(FailedSignIn.objects.filter(address="192.0.2.1").exists())

    def test_the_lock_ends_after_15_minutes(self):
        start = timezone.now()
        client = self.device()
        with at(start):
            self.guess(client, 5)
        with at(start + datetime.timedelta(minutes=14, seconds=59)):
            self.assert_locked(client)
        with at(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assert_accepted(client)

    def test_ten_wrong_codes_from_anywhere_lock_the_codes_for_the_account(self):
        start = timezone.now()
        client = self.device()
        with at(start):
            self.guess(client, 5, ip="198.51.100.1")
            self.guess(client, 4, ip="198.51.100.2")
            self.assertContains(self.guess(client, 1, ip="198.51.100.3")[0], WRONG_CODE)
            self.assert_locked(client, ip="198.51.100.4")
            self.device(ip="198.51.100.5")  # the password still signs in
            self.holder(self.bea)
            secret = self.enrol(BEA)  # and nobody else is held up
            other = self.device(BEA)
            response = self.send(other, self.code(secret), ip="198.51.100.1")
            self.assertRedirects(response, "/", fetch_redirect_response=False)
        with at(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assert_accepted(client, ip="198.51.100.4")

    def test_a_right_code_does_not_forget_the_accounts_wrong_ones(self):
        client = self.device()
        self.guess(client, 4, ip="198.51.100.1")
        self.guess(client, 4, ip="198.51.100.2")
        self.guess(client, 1, ip="198.51.100.3")
        self.assert_accepted(client, ip="198.51.100.3")
        self.clock += 30
        client = self.device()
        self.guess(client, 1, ip="198.51.100.4")
        self.assert_locked(client, ip="198.51.100.5")

    def test_wrong_passwords_do_not_use_up_the_count_for_codes(self):
        for last in range(30):
            self.client.post(
                "/sign-in/", {"email": ADA, "password": WRONG}, REMOTE_ADDR=f"203.0.113.{last}"
            )
        self.assert_accepted(self.device())

    def test_a_refused_try_is_not_counted(self):
        client = self.device()
        self.guess(client, 5)
        before = FailedSignIn.objects.count()
        self.guess(client, 3)
        self.assertEqual(FailedSignIn.objects.count(), before)

    def test_wrong_codes_in_set_up_count_too(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        for _ in range(5):
            self.send(client, self.wrong_code(secret), SET_UP)
        response = self.send(client, self.code(secret), SET_UP)
        self.assertContains(response, LOCKED)
        self.assertFalse(second_step.has_authenticator(self.bea.pk))

    def test_something_breaking_is_not_counted_as_a_wrong_code(self):
        client = self.device()
        client.raise_request_exception = False
        with (
            mock.patch.object(second_step, "_use_code", side_effect=RuntimeError("broke")),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.assertEqual(self.send(client, "123456").status_code, 500)
        self.assertFalse(FailedSignIn.objects.exists())


class ResetTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.with_app()

    def signed_in(self):
        client = self.device()
        self.send(client, self.code(self.secret))
        self.clock += 30
        return client

    def test_reset_needs_root_mode_and_ends_their_sign_ins(self):
        client = self.signed_in()
        before = Change.objects.count()
        with self.assertRaises(Refusal):
            second_step.reset(self.ada, by=Actor(self.bea.pk))
        self.assertEqual(Change.objects.count(), before)
        self.assertTrue(second_step.has_authenticator(self.ada.pk))
        self.assertIsNotNone(self.person_in(client))

        second_step.reset(self.ada, by=Actor(self.bea.pk, root_mode=True))
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        self.assertIsNone(self.person_in(client))
        self.assertFalse(second_step.check_code(self.ada, self.code(self.secret)))

    def test_the_program_itself_may_reset(self):
        client = self.signed_in()
        second_step.reset(self.ada, by=SYSTEM)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        self.assertIsNone(self.person_in(client))

    def test_reset_lets_the_person_just_helped_try_again(self):
        client = self.device()
        for ip in ("192.0.2.1", "198.51.100.2"):  # five from each: ten in all
            for _ in range(5):
                self.send(client, self.wrong_code(self.secret), ip=ip)
        for _ in range(3):  # someone else's account keeps its count
            self.client.post("/sign-in/", {"email": BEA, "password": WRONG})
        second_step.reset(self.ada, by=SYSTEM)
        self.assertEqual(FailedSignIn.objects.count(), 3)
        client = self.device()  # not locked, from the address that was
        secret = self.shown_secret(client)
        response = self.send(client, self.code(secret), SET_UP)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_resetting_someone_with_no_app_still_signs_them_out(self):
        client = self.device(BEA)
        for _ in range(failures.LIMIT):
            self.client.post("/sign-in/", {"email": BEA, "password": WRONG})
        self.assertEqual(FailedSignIn.objects.count(), failures.LIMIT)
        second_step.reset(self.bea, by=SYSTEM)
        self.assertIsNone(self.person_in(client))
        self.assertEqual(FailedSignIn.objects.count(), 0)  # and their wrong tries are forgotten

    def test_then_they_set_up_again_with_a_new_secret(self):
        second_step.reset(self.ada, by=SYSTEM)
        client = self.device()
        self.assertRedirects(client.get(ENTER), SET_UP, fetch_redirect_response=False)
        secret = self.shown_secret(client)
        self.assertNotEqual(secret, self.secret)
        # The same half-minute as a code of the old app that has been used.
        self.send(client, self.code(secret, ago=30), SET_UP)
        self.assert_code_not_due(client)
        self.assertFalse(second_step.check_code(self.ada, self.code(self.secret)))
        self.assertTrue(second_step.check_code(self.ada, self.code(secret)))

    def test_restoring_brings_nothing_back(self):
        record = Authenticator.objects.get()
        second_step.reset(self.ada, by=SYSTEM)
        save(Restore(record), by=SYSTEM)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        self.assertFalse(second_step.check_code(self.ada, self.code(self.secret)))
        self.assertEqual(Authenticator.all_objects.get(pk=record.pk).secret, "")
        # Nor is the empty record in the way of a new one.
        client = self.device()
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), SET_UP)
        self.assertTrue(second_step.check_code(self.ada, self.code(secret, ago=-30)))

    def test_a_reset_reaches_a_deleted_account_too(self):
        save(Delete(self.ada), by=SYSTEM)
        second_step.reset(self.ada, by=SYSTEM)
        save(Restore(self.ada), by=SYSTEM)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        self.assertFalse(second_step.check_code(self.ada, self.code(self.secret)))

    def test_nor_does_a_change_of_the_secret_made_before_the_reset(self):
        record = Authenticator.objects.get()
        stored = record.secret
        made = timezone.now()
        second_step.reset(self.ada, by=SYSTEM)
        save(Update(record, {"secret": stored}), by=SYSTEM, made_at=made)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))

    def test_a_confirmation_that_a_reset_has_overtaken_saves_nothing(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        request = client.get(SET_UP).wsgi_request  # past the middleware, not yet confirmed
        second_step.reset(self.bea, by=SYSTEM)
        with self.assertRaises(Refusal):
            second_step.confirm_setup(request, self.code(secret))
        self.assertFalse(second_step.has_authenticator(self.bea.pk))
        self.assertFalse(FailedSignIn.objects.exists())


    def test_nor_one_that_a_change_of_password_has_overtaken(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        request = client.get(SET_UP).wsgi_request
        set_password(self.bea, "a made up passphrase", by=SYSTEM)
        with self.assertRaises(Refusal):
            second_step.confirm_setup(request, self.code(secret))
        self.assertFalse(second_step.has_authenticator(self.bea.pk))


class NothingSecretGetsOutTests(SecondStepTestCase):
    def setUp(self):
        super().setUp()
        self.holder()

    def test_neither_the_secret_nor_a_code_is_logged_or_stored_in_the_clear(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        for name in ("", "django"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.DEBUG)
            self.enterContext(mock.patch.object(logger, "handlers", [handler]))
        client = self.device()
        secret = self.shown_secret(client)
        code = self.code(secret)
        self.send(client, self.wrong_code(secret), SET_UP)
        self.send(client, code, SET_UP)
        second_step.reset(self.ada, by=SYSTEM)
        values = str(list(Change.objects.values_list("before", "after")))
        for where in (output.getvalue(), values, str(list(FailedSignIn.objects.values()))):
            self.assertNotIn(secret, where)
            # Not as part of a longer run of hex, or after a point: the IDs and times in here
            # can hold six digits by chance. Any other letter beside them doesn't hide them.
            self.assertNotRegex(where, rf"(?<![0-9a-f.]){code}(?![0-9a-f])")

    @contextmanager
    def reports(self):
        found = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            found.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        try:
            with self.assertLogs("django.request", "ERROR"):
                yield found
        finally:
            got_request_exception.disconnect(report)

    def test_an_error_report_shows_neither(self):
        client = self.device()
        client.raise_request_exception = False
        secret = self.shown_secret(client)
        code = self.code(secret)
        for broken, address in (
            ("_matching_steps", SET_UP),
            ("_use_up", SET_UP),
            ("save", SET_UP),
        ):
            with self.subTest(broken):
                with (
                    mock.patch.object(second_step, broken, side_effect=RuntimeError("broke")),
                    self.reports() as found,
                ):
                    self.assertEqual(self.send(client, code, address).status_code, 500)
                self.assertIn("RuntimeError", found[0])
                self.assertNotIn(secret, found[0])
                # As a variable is shown. Six digits alone could turn up in an address.
                for shown in (f"'{code}'", f"&#x27;{code}&#x27;"):
                    self.assertNotIn(shown, found[0])


class OtherWaysOfChangingTests(SecondStepTestCase):
    """Who may change an app holds whoever calls save, not only through reset."""

    def setUp(self):
        super().setUp()
        self.secret = self.with_app()
        self.app = Authenticator.objects.get()

    def stored(self):
        return list(Authenticator.all_objects.order_by("pk").values())

    def new_app(self, person):
        return Authenticator(person=person, secret="a secret", confirmed_at=timezone.now())

    def assert_nothing_happens(self, op, by):
        before, lines = self.stored(), Change.objects.count()
        with self.assertRaises(Refusal):
            save(op, by=by)
        self.assertEqual((self.stored(), Change.objects.count()), (before, lines))

    def test_only_root_mode_or_the_program_may_change_or_remove_one(self):
        for op in (
            Update(self.app, {"secret": "another secret"}),
            Update(self.app, {"confirmed_at": None}),
            Delete(self.app),
            Restore(self.app),
            Purge(self.app, ("secret",)),
        ):
            for who in (self.bea, self.ada):  # someone else, and its owner
                with self.subTest(op=op, who=who.name):
                    self.assert_nothing_happens(op, Actor(who.pk))

    def test_only_the_program_may_change_one(self):
        # Not even root mode: whoever chooses another account's secret can get into it.
        change = Update(self.app, {"secret": "another secret"})
        self.assert_nothing_happens(change, Actor(self.bea.pk, root_mode=True))
        save(change, by=SYSTEM)
        self.assertEqual(Authenticator.objects.get().secret, "another secret")

    def test_root_mode_and_the_program_may_remove_one(self):
        root = Actor(self.bea.pk, root_mode=True)
        save(Delete(self.app), by=root)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))
        save(Restore(self.app), by=root)
        save(Purge(self.app, ("secret", "confirmed_at")), by=root)
        save(Delete(self.app), by=SYSTEM)
        self.assertFalse(second_step.has_authenticator(self.ada.pk))

    def test_only_its_owner_or_the_program_may_make_one(self):
        cat = make_person(CAT)
        for by in (Actor(self.ada.pk), Actor(self.ada.pk, root_mode=True)):
            with self.subTest(root_mode=by.root_mode):
                self.assert_nothing_happens(Create(self.new_app(self.bea)), by)
        save(Create(self.new_app(self.bea)), by=Actor(self.bea.pk))
        save(Create(self.new_app(cat)), by=SYSTEM)
        self.assertEqual(Authenticator.objects.count(), 3)

    def test_a_second_one_is_refused_in_words(self):
        for by in (Actor(self.ada.pk), SYSTEM):
            self.assert_nothing_happens(Create(self.new_app(self.ada)), by)

    def test_two_for_one_account_at_once_are_refused_in_words(self):
        old = self.new_app(self.bea)
        save(Create(old), by=SYSTEM)
        save(Delete(old), by=SYSTEM)
        for name, ops in (
            ("two new ones", (Create(self.new_app(self.bea)), Create(self.new_app(self.bea)))),
            ("an old one and a new one", (Restore(old), Create(self.new_app(self.bea)))),
        ):
            with self.subTest(name):
                before, lines = self.stored(), Change.objects.count()
                with self.assertRaises(Refusal):
                    save(*ops, by=SYSTEM)
                self.assertEqual((self.stored(), Change.objects.count()), (before, lines))

    def test_restoring_one_over_a_newer_one_is_refused_in_words(self):
        save(Delete(self.app), by=SYSTEM)
        self.clock += 60
        secret = self.enrol()
        for by in (SYSTEM, Actor(self.bea.pk, root_mode=True), Actor(self.bea.pk)):
            with self.subTest(by=by):
                self.assert_nothing_happens(Restore(self.app), by)
        self.clock += 30
        self.assertTrue(second_step.check_code(self.ada, self.code(secret)))

    def test_deleting_and_restoring_the_account_carries_the_app_along(self):
        save(Delete(self.ada), by=Actor(self.bea.pk))
        app = Authenticator.all_objects.get()
        self.assertTrue(app.deleted and app.deleted_by_parent)
        save(Restore(self.ada), by=Actor(self.bea.pk))
        self.assertTrue(second_step.has_authenticator(self.ada.pk))
        self.clock += 30
        self.assertTrue(second_step.check_code(self.ada, self.code(self.secret)))


class AtStartUpTests(SimpleTestCase):
    def test_the_rule_is_there_however_the_program_starts(self):
        # Not only as a web server, which imports the sign-in code: a command may call save.
        code = (
            "import django; django.setup()\n"
            "from core import save\n"
            "print(any('authenticator' in kinds for kinds, _, _ in save._checks))\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.stdout.strip(), "True", done.stderr)


class SetUpMessageTests(SecondStepTestCase):
    """What helps someone whose app holds an entry for an earlier key."""

    def setUp(self):
        super().setUp()
        self.holder()

    def test_a_wrong_code_says_to_remove_an_earlier_entry(self):
        client = self.device()
        secret = self.shown_secret(client)
        response = self.send(client, self.wrong_code(secret), SET_UP)
        self.assertContains(response, WRONG_CODE)
        # Named, so that nobody removes the working entry of another account of theirs.
        self.assertContains(response, REMOVE_OLD)

    def test_the_sign_in_message_does_not(self):
        self.enrol()
        client = self.device()
        response = self.send(client, "not a code")
        self.assertContains(response, WRONG_CODE)
        self.assertNotContains(response, "bunnyarchives entry")

    def test_the_page_says_when_the_key_is_a_new_one(self):
        client = self.device()
        first = client.get(SET_UP)
        self.assertContains(first, NEW_KEY)
        self.assertContains(first, OLD_ENTRY)
        secret = first.context["setup"].secret
        self.assertNotContains(client.get(SET_UP), NEW_KEY)  # the same one as before
        wrong = self.send(client, self.wrong_code(secret), SET_UP)
        self.assertNotContains(wrong, NEW_KEY)
        client.post("/sign-out/")
        again = self.device()  # as between scanning and typing the code
        self.assertContains(again.get(SET_UP), NEW_KEY)

    def test_so_when_the_key_waiting_has_gone(self):
        client = self.device()
        response = self.send(client, "123456", SET_UP)  # nothing was waiting
        self.assertContains(response, NEW_KEY)
        self.assertContains(response, REMOVE_OLD)


class UsedCodeTests(SecondStepTestCase):
    """A right code that has been used, as after a double click, is not a wrong guess."""

    def setUp(self):
        super().setUp()
        self.secret = self.with_app()
        self.clock += 60

    def test_it_says_so_and_is_not_counted(self):
        code = self.code(self.secret)
        self.send(self.device(), code)
        client = self.device()
        for _ in range(12):  # more than either lock takes
            response = self.send(client, code)
            self.assertContains(response, USED)
            self.assertNotContains(response, WRONG_CODE)
            self.assertNotContains(response, LOCKED)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assert_code_due(client)
        self.clock += 30
        response = self.send(client, self.code(self.secret))
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_on_the_set_up_page_too(self):
        self.holder(self.bea)
        client = self.device(BEA)
        secret = self.shown_secret(client)
        UsedCode.objects.create(person_id=self.bea.pk, step=self.clock // 30)
        for _ in range(6):
            response = self.send(client, self.code(secret), SET_UP)
            self.assertContains(response, USED)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertFalse(second_step.has_authenticator(self.bea.pk))

    def test_not_again_if_the_half_minute_turns_while_it_is_being_checked(self):
        code = self.code(self.secret)
        self.assertTrue(second_step.check_code(self.ada, code))
        turn = (self.clock // 30 + 2) * 30  # the end of the last half-minute that takes it
        reads = iter([turn - 1])  # the first look at the clock, and then it has turned
        with mock.patch.object(second_step, "_now", side_effect=lambda: next(reads, turn)):
            self.assertFalse(second_step.check_code(self.ada, code))

    def test_nor_after_the_clock_is_put_back(self):
        code = self.code(self.secret)
        self.assertTrue(second_step.check_code(self.ada, code))
        self.clock += 60
        self.assertTrue(second_step.check_code(self.ada, self.code(self.secret)))
        self.clock -= 35
        self.assertFalse(second_step.check_code(self.ada, code))

    def test_used_codes_over_a_day_old_are_forgotten_as_new_ones_are_noted(self):
        now = self.clock // 30
        day_ago = now - 24 * 60 * 2
        for person in (self.ada, self.bea):
            UsedCode.objects.create(person_id=person.pk, step=day_ago - 1)
        UsedCode.objects.create(person_id=self.ada.pk, step=day_ago)
        earlier = self.code(self.secret, ago=30)
        self.assertTrue(second_step.check_code(self.ada, earlier))
        self.assertTrue(second_step.check_code(self.ada, self.code(self.secret)))

        def steps(person):
            used = UsedCode.objects.filter(person_id=person.pk)
            return sorted(used.values_list("step", flat=True))

        set_up_with = now - 3  # the code that setUp's app was confirmed with
        self.assertEqual(steps(self.ada), [day_ago, set_up_with, now - 1, now])
        self.assertEqual(steps(self.bea), [day_ago - 1])  # nobody else's are touched
        self.assertFalse(second_step.check_code(self.ada, earlier))


class AtTheSameMomentTests(CodeClock, BunnyTransactionTestCase):
    """With real commits, on the database file."""

    def setUp(self):
        self.start_clock()
        self.ada = make_person(ADA)
        give(self.ada.pk, tag="MedicalReader", by=SYSTEM)

    def together(self, calls):
        """Make each call on a thread of its own, all starting at once. Returns the answers."""
        ready, answers = threading.Barrier(len(calls), timeout=30), []

        def one(call):
            try:
                ready.wait()
                answers.append(call())
            except Exception as error:
                answers.append(type(error))
            finally:
                connection.close()  # each thread opens its own

        threads = [threading.Thread(target=one, args=(call,)) for call in calls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        return answers

    def slowly(self, name, seconds=0.05):
        """Make `second_step.name` slow, so a look and a write done apart would be caught out."""
        real = getattr(second_step, name)

        def slow(*args, **kwargs):
            found = real(*args, **kwargs)
            time.sleep(seconds)
            return found

        return mock.patch.object(second_step, name, slow)

    def test_two_requests_cannot_both_use_one_code(self):
        secret = self.enrol()
        code = self.code(secret)
        with self.slowly("_matching_steps"):
            answers = self.together([lambda: second_step.check_code(self.ada, code)] * 2)
        self.assertCountEqual(answers, [True, False])

    def test_a_double_click_is_not_a_wrong_guess(self):
        secret = self.enrol()
        client = self.device()
        code = self.code(secret)

        def click():
            other = Client()
            other.cookies["sessionid"] = client.cookies["sessionid"].value
            response = self.send(other, code)
            return response.status_code, USED.encode() in response.content

        with self.slowly("_matching_steps", 0.3):
            answers = self.together([click] * 2)
        self.assertCountEqual(answers, [(302, False), (200, True)])
        self.assertFalse(FailedSignIn.objects.exists())

    def test_two_confirmations_at_once_save_one(self):
        clients = [self.device(), self.device()]
        shown = [self.shown_secret(client) for client in clients]

        def confirm(client, secret, ago):
            return lambda: self.send(client, self.code(secret, ago), SET_UP)["Location"]

        # Codes of two half-minutes, so that neither is stopped for having been used.
        calls = [confirm(*each) for each in zip(clients, shown, (0, 30), strict=True)]
        with self.slowly("has_authenticator", 0.3):
            answers = self.together(calls)
        self.assertCountEqual(answers, ["/", ENTER])
        self.assertEqual(Authenticator.all_objects.count(), 1)

    def guesses(self, secret, count, ip):
        """How many of `count` wrong codes sent at once, from `ip(n)`, are looked at."""
        client = self.device()
        wrong = self.wrong_code(secret)
        looked_at = []
        real, is_locked = second_step._use_code, failures.is_locked

        def check(person, code):
            looked_at.append(1)
            time.sleep(0.1)
            return real(person, code)

        def look_slowly(email, address):
            found = is_locked(email, address)
            time.sleep(0.02)
            return found

        def guess(number):
            def call():
                other = Client()
                other.cookies["sessionid"] = client.cookies["sessionid"].value
                return self.send(other, wrong, ip=ip(number)).status_code

            return call

        with (
            mock.patch.object(second_step, "_use_code", check),
            mock.patch.object(failures, "is_locked", look_slowly),
        ):
            answers = self.together([guess(number) for number in range(count)])
        self.assertEqual(answers, [200] * count)
        return len(looked_at)

    def test_many_at_once_get_no_more_than_five_looks(self):
        secret = self.enrol()
        self.assertEqual(self.guesses(secret, 12, lambda number: "192.0.2.1"), 5)

    def test_nor_more_than_ten_from_many_addresses(self):
        secret = self.enrol()
        self.assertEqual(self.guesses(secret, 16, lambda number: f"198.51.100.{number}"), 10)
