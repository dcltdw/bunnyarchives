"""Accounts set up by staff: the list of people, adding one, and temporary passwords (§15)."""

import datetime
import logging
import re
import sys
import threading
from unittest import mock

from django.contrib.sessions.models import Session
from django.core.signals import got_request_exception
from django.db import connection
from django.test import Client, override_settings
from django.utils import timezone
from django.utils.html import escape
from django.views.debug import ExceptionReporter

from core import access
from core.access import NeedsTags
from core.access_change import fingerprint, password_changes, preview
from core.grants import give, take_away
from core.merge import save_or_keep
from core.models import Change, Grant, Role
from core.roles import DEFAULT_ROLES, install_default_roles
from core.save import SYSTEM, Actor, Create, Delete, Refusal, Update, save, versions
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import second_step, sign_in, temporary
from people.models import Authenticator, Person
from people.tests.helpers import RIGHT, every_turn_taken, make_person, meanwhile, ours
from people.tests.test_second_step import CodeClock

ADA, BEA, CAT = "ada@example.org", "bea@example.org", "cat@example.org"
DAN, NEW = "dan@example.org", "new@example.org"
PEOPLE, ADD = "/people/", "/people/new/"
CHOSEN = "a made up passphrase"
SHAPE = re.compile(r"\b(?:[a-hjkmnp-z2-9]{4}-){3}[a-hjkmnp-z2-9]{4}\b")
# As a word of its own: the random letters of a page's form tokens can spell it by chance.
BEAS_NAME = r"\bBea\b"

KNOWN = (
    "There is already an account with that email address, so no new one was made. If you "
    "have just added it and don't have its temporary password, another can be set from the "
    "list of people, by an account manager who also has the Staff tag. An account that "
    "isn't in that list has been deleted."
)
NOT_ANY_MORE = "What you may do has changed since that page was opened, so nothing was done."
ONLY_ROOT = (
    "This person holds root or TagAdmin, so only someone in root mode can set a temporary "
    "password for them."
)
COULD_HOLD_ROOT = "which could give them root or TagAdmin again if it were restored"
NO_APP = (
    "This person can see medical data and has not set up an authenticator app. Whoever "
    "knows their password could set one up in their place, so only someone in root mode "
    "can set a temporary password for them."
)
COULD_SEE_MEDICAL = "which could let them see medical data again if it were restored"
YOUR_OWN = "This is your own account. To change your password, use Change password."
DELETED = "That account has been deleted, so there is nothing to change."
NO_EMAIL = "This account has no email address, so nobody can sign in to it."
CHANGED_SINCE = "The password has been changed since that page was opened"
STILL_TEMPORARY = "This account still has a temporary password"
NO_APP_YET = "has no authenticator app"
COULD_SET_ONE_UP = "Whoever knows this account’s password could set one up and get this access."
PASSWORD_CHANGED = (
    "The stored password of someone who would gain this changed after you were shown the "
    "warning"
)
SOMETHING_CHANGED = "Someone else changed something after you were shown"

CONTROL = "A name can't have tabs, line breaks or other control characters in it."
DIRECTION = "A name can't have characters that turn the direction of writing round."
UNSEEN = "A name needs at least one letter, number or symbol that can be seen."


def reset_of(person):
    """The address of the page that sets a temporary password for them."""
    return f"{PEOPLE}{person.pk}/temporary-password/"


def stored(person):
    return Person.all_objects.values().get(pk=person.pk)


def shown_password(response):
    """The temporary password on a result page, checked to be there once."""
    found = SHAPE.findall(response.content.decode())
    assert len(found) == 1, found
    return found[0]


def seen_on(response):
    """What the form of the temporary-password page sends back."""
    return re.search(r'name="seen" value="([^"]*)"', response.content.decode()).group(1)


def signs_in(email, password):
    """Whether a new browser gets in with this."""
    response = Client().post("/sign-in/", {"email": email, "password": password})
    return response.status_code == 302


def everything_stored():
    """Every value in every table, and what every session holds, as one text."""
    found = []
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        for (table,) in cursor.fetchall():
            cursor.execute(f'SELECT * FROM "{table}"')
            found.append(repr(cursor.fetchall()))
    found += [repr(session.get_decoded()) for session in Session.objects.all()]
    return "\n".join(found)


class Staff(CodeClock):
    """Ada holds Staff and AccountManager and is signed in. Bea holds nothing."""

    def setUp(self):
        self.start_clock()
        self.ada = make_person(ADA, name="Ada")
        self.bea = make_person(BEA, name="Bea")
        for tag in ("Staff", "AccountManager"):
            give(self.ada.pk, tag=tag, by=SYSTEM)
        self.secrets = {}
        self.browser = self.device(ADA)

    def by_ada(self):
        return Actor(self.ada.pk)

    def open_reset(self, person, client=None):
        response = (client or self.browser).get(reset_of(person))
        self.assertEqual(response.status_code, 200)
        return response

    def reset(self, person, client=None, seen=None):
        """Open the page and press its button, unless `seen` says what it sends."""
        client = client or self.browser
        if seen is None:
            seen = seen_on(self.open_reset(person, client))
        return client.post(reset_of(person), {"seen": seen})

    def add(self, name="Cy", email=NEW, client=None):
        return (client or self.browser).post(ADD, {"name": name, "email": email})

    def with_code(self, email):
        """A new browser, signed in as someone whose tags need a code."""
        if email not in self.secrets:
            self.secrets[email] = self.enrol(email)
        self.clock += 30
        client = self.device(email)
        response = self.send(client, self.code(self.secrets[email]))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return client

    def in_root_mode(self):
        """A browser of Eve's, who holds Staff, AccountManager and root, in root mode."""
        self.eve = make_person("eve@example.org", name="Eve")
        for tag in ("Staff", "AccountManager", "root"):
            give(self.eve.pk, tag=tag, by=SYSTEM)
        client = self.with_code("eve@example.org")
        response = client.post("/root-mode/", {"password": RIGHT})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return client


class StaffTestCase(Staff, BunnyTestCase):
    pass


class TemporaryPasswordShapeTests(BunnyTestCase):
    def test_four_groups_of_four_without_lookalikes(self):
        made = [temporary.make_temporary_password() for _ in range(200)]
        for password in made:
            self.assertRegex(password, r"\A[a-z2-9]{4}(-[a-z2-9]{4}){3}\Z")
        self.assertEqual(len(set(made)), 200)
        self.assertFalse(set("".join(made)) & set("0O1lIio"))
        # Every character that may be used does turn up: 3,200 of 31.
        self.assertEqual(len(set("".join(made)) - {"-"}), 31)

    def test_it_comes_from_secrets(self):
        with mock.patch.object(temporary.secrets, "choice", return_value="a") as choice:
            self.assertEqual(temporary.make_temporary_password(), "aaaa-aaaa-aaaa-aaaa")
        self.assertEqual(choice.call_count, 16)


class FirstSignInTests(StaffTestCase):
    def test_temporary_password_must_be_changed_at_first_sign_in(self):
        for how, made in (
            ("a new account", lambda: self.add(email=NEW)),
            ("an old one", lambda: self.reset(self.bea)),
        ):
            with self.subTest(how):
                email = NEW if how == "a new account" else BEA
                password = shown_password(made())
                self.assertTrue(Person.objects.get(email=email).must_change_password)
                client = self.device(email, password)
                for address in ("/", PEOPLE, ADD, "/awaiting-merge/"):
                    self.assertRedirects(
                        client.get(address), "/change-password/", fetch_redirect_response=False
                    )
                changed = client.post(
                    "/change-password/",
                    {
                        "current_password": password,
                        "new_password": CHOSEN,
                        "new_password_again": CHOSEN,
                    },
                )
                self.assertRedirects(
                    changed, "/change-password/", fetch_redirect_response=False
                )
                self.assertEqual(client.get("/awaiting-merge/").status_code, 200)
                self.assertFalse(Person.objects.get(email=email).must_change_password)
                self.assertTrue(signs_in(email, CHOSEN))
                self.assertFalse(signs_in(email, password))

    def test_the_argon2_hash_is_what_is_stored(self):
        with ours:
            _, password = temporary.create_account("Cy", NEW, by=self.by_ada())
        self.assertTrue(stored(Person.objects.get(email=NEW))["password"].startswith("argon2$argon2id$"))
        self.assertNotIn(password, everything_stored())


class SignInsEndTests(StaffTestCase):
    def test_it_ends_their_sign_ins(self):
        first, second = self.device(BEA), self.device(BEA)
        stamp = stored(self.bea)["sign_in_stamp"]
        password = shown_password(self.reset(self.bea))
        for client in (first, second):
            self.assertIsNone(self.person_in(client))
        self.assertNotEqual(stored(self.bea)["sign_in_stamp"], stamp)
        self.assertFalse(signs_in(BEA, RIGHT))
        self.assertTrue(signs_in(BEA, password))
        # And Ada's own is untouched.
        self.assertEqual(self.browser.get(PEOPLE).status_code, 200)

    def test_the_log_says_who_did_it(self):
        self.reset(self.bea)
        lines = Change.objects.filter(record_id=self.bea.pk, op="update")
        self.assertEqual(
            sorted((line.part, line.actor_id, line.before, line.after) for line in lines),
            [
                ("must_change_password", self.ada.pk, False, True),
                ("password", self.ada.pk, None, None),
                ("sign_in_stamp", self.ada.pk, None, None),
            ],
        )

    def test_it_takes_effect_over_a_change_dated_days_ahead(self):
        with mock.patch.object(
            timezone, "now", return_value=timezone.now() + datetime.timedelta(days=3)
        ):  # as when the clock was wrong
            save(Update(self.bea, {"sign_in_stamp": "made then"}), by=SYSTEM)
        response = self.reset(self.bea)
        password = shown_password(response)
        self.assertTrue(signs_in(BEA, password))
        self.assertNotEqual(stored(self.bea)["sign_in_stamp"], "made then")

class PowerfulAccountTests(StaffTestCase):
    """Who may set one for an account that could do more than the one setting it."""

    def assert_refused_outside_root_mode(self, person, why=ONLY_ROOT):
        before = stored(person)
        page = self.open_reset(person)
        self.assertContains(page, why)
        self.assertNotContains(page, 'name="seen"')  # no button to press
        # Pressed all the same, with what the form would have sent.
        seen = str(versions(person)["password"])
        response = self.browser.post(reset_of(person), {"seen": seen})
        self.assertContains(response, why)
        self.assertNotRegex(response.content.decode(), SHAPE)
        with self.assertRaisesMessage(Refusal, why):
            temporary.set_temporary_password(person, by=self.by_ada())
        self.assertEqual(stored(person), before)

    def holder(self, how):
        person = make_person(f"{how.lower()}@example.org", name=how)
        if how in ("root", "TagAdmin"):
            give(person.pk, tag=how, by=SYSTEM)
        else:  # through a Role
            role = Role(name="Admins", tags=["TagAdmin"])
            save(Create(role), by=SYSTEM)
            give(person.pk, role=role, by=SYSTEM)
        return person

    def test_only_root_mode_can_set_one_for_root_or_tagadmin(self):
        people = [self.holder(how) for how in ("root", "TagAdmin", "role")]
        for person in people:
            with self.subTest(person.name):
                self.assert_refused_outside_root_mode(person)
        eve = self.in_root_mode()
        for person in people:
            with self.subTest(person.name, root_mode=True):
                password = shown_password(self.reset(person, client=eve))
                self.assertTrue(Person.objects.get(pk=person.pk).check_password(password))

    def test_the_program_itself_may(self):
        cat = self.holder("root")
        password = temporary.set_temporary_password(cat, by=SYSTEM)
        self.assertTrue(Person.objects.get(pk=cat.pk).check_password(password))

    def test_holding_root_is_not_enough_out_of_root_mode(self):
        give(self.ada.pk, tag="root", by=SYSTEM)
        cat = self.holder("root")
        with self.assertRaisesMessage(Refusal, ONLY_ROOT):
            temporary.set_temporary_password(cat, by=self.by_ada())

    def test_one_that_was_taken_away_no_longer_counts(self):
        cat = self.holder("TagAdmin")
        take_away(Grant.objects.get(person_id=cat.pk), by=SYSTEM)
        shown_password(self.reset(cat))

    def test_other_tags_do_not_stop_it(self):
        cat = make_person(CAT, name="Cat")
        for tag in ("Staff", "AccountManager", "PolicyAdmin", "EventHost"):
            give(cat.pk, tag=tag, by=SYSTEM)
        shown_password(self.reset(cat))

    def test_a_deleted_role_that_would_give_it_back_counts(self):
        cat = self.holder("role")
        save(Delete(Role.objects.get(name="Admins")), by=SYSTEM)
        self.assert_refused_outside_root_mode(cat, COULD_HOLD_ROOT)

    def test_so_does_a_deleted_default_role_that_would_ship_with_it(self):
        # Edited to lack TagAdmin and then deleted: putting it back gives it again.
        install_default_roles(SYSTEM)
        director = Role.objects.get(default_key="Director")
        save(Update(director, {"tags": ["Staff"]}, versions(director)), by=SYSTEM)
        cat = make_person(CAT, name="Cat")
        give(cat.pk, role=director, by=SYSTEM)
        shown_password(self.reset(cat))  # while it is there, it gives only what it holds
        save(Delete(Role.objects.get(pk=director.pk)), by=SYSTEM)
        self.assertIn("TagAdmin", DEFAULT_ROLES["Director"])
        self.assert_refused_outside_root_mode(cat, COULD_HOLD_ROOT)

    def test_so_does_a_deleted_grant_that_could_be_restored(self):
        cat = self.holder("TagAdmin")
        save(Delete(Grant.objects.get(person_id=cat.pk)), by=SYSTEM)
        self.assert_refused_outside_root_mode(cat, COULD_HOLD_ROOT)

    def test_it_is_checked_after_the_new_hash_is_worked_out(self):
        # Given while the password was being hashed, when nothing was locked.
        def give_it():
            give(self.bea.pk, tag="TagAdmin", by=SYSTEM)

        before = stored(self.bea)
        with meanwhile(sign_in, "hash_password", give_it):
            response = self.reset(self.bea)
        self.assertContains(response, ONLY_ROOT)
        self.assertNotRegex(response.content.decode(), SHAPE)
        self.assertEqual(stored(self.bea), before)

    def test_you_cannot_set_your_own(self):
        before = stored(self.ada)
        page = self.open_reset(self.ada)
        self.assertContains(page, YOUR_OWN)
        self.assertNotContains(page, 'name="seen"')
        seen = str(versions(self.ada)["password"])
        self.assertContains(self.reset(self.ada, seen=seen), YOUR_OWN)
        with self.assertRaisesMessage(Refusal, YOUR_OWN):
            temporary.set_temporary_password(self.ada, by=self.by_ada())
        self.assertEqual(stored(self.ada), before)

    def test_not_even_in_root_mode(self):
        eve = self.in_root_mode()
        before = stored(self.eve)
        self.assertContains(self.open_reset(self.eve, eve), YOUR_OWN)
        seen = str(versions(self.eve)["password"])
        self.assertContains(self.reset(self.eve, client=eve, seen=seen), YOUR_OWN)
        self.assertEqual(stored(self.eve), before)

    def test_a_deleted_account_gets_none(self):
        save(Delete(self.bea), by=SYSTEM)
        before = stored(self.bea)
        page = self.open_reset(self.bea)
        self.assertContains(page, DELETED)
        self.assertNotContains(page, BEA)
        self.assertNotRegex(page.content.decode(), BEAS_NAME)
        response = self.reset(self.bea, seen=str(versions(self.bea)["password"]))
        self.assertContains(response, DELETED)
        with self.assertRaisesMessage(Refusal, DELETED):
            temporary.set_temporary_password(self.bea, by=SYSTEM)
        self.assertEqual(stored(self.bea), before)

    def test_someone_deleted_while_it_was_being_made_is_not_named(self):
        seen = seen_on(self.open_reset(self.bea))
        with meanwhile(sign_in, "hash_password", lambda: save(Delete(self.bea), by=SYSTEM)):
            response = self.reset(self.bea, seen=seen)
        self.assertContains(response, DELETED)
        self.assertNotContains(response, BEA)
        self.assertNotRegex(response.content.decode(), BEAS_NAME)

    def test_an_account_with_no_email_gets_none(self):
        cat = make_person("", name="Cat")
        before = stored(cat)
        self.assertContains(self.open_reset(cat), NO_EMAIL)
        with self.assertRaisesMessage(Refusal, NO_EMAIL):
            temporary.set_temporary_password(cat, by=self.by_ada())
        self.assertEqual(stored(cat), before)

    def test_an_account_that_is_not_there(self):
        nowhere = f"{PEOPLE}{Grant.objects.first().pk}/temporary-password/"
        self.assertEqual(self.browser.get(nowhere).status_code, 404)
        self.assertEqual(self.browser.post(nowhere, {"seen": ""}).status_code, 404)

    def test_busy_says_so_and_changes_nothing(self):
        before = stored(self.bea)
        seen = seen_on(self.open_reset(self.bea))
        with every_turn_taken(), self.assertLogs("django.request", "ERROR"):
            for response in (self.reset(self.bea, seen=seen), self.add()):
                self.assertContains(response, "The site is busy", status_code=503)
        self.assertEqual(stored(self.bea), before)
        self.assertFalse(Person.all_objects.filter(email=NEW).exists())


class MedicalReaderTests(StaffTestCase):
    """Someone who can see medical data, and has no authenticator app yet, is protected by
    their password alone: whoever knows it can set up an app of their own.
    """

    def medical(self, how="tag", email=CAT):
        """Cat, holding MedicalReader by a tag of their own or through a Role."""
        cat = make_person(email, name="Cat")
        if how == "tag":
            give(cat.pk, tag="MedicalReader", by=SYSTEM)
        else:
            role = Role(name="Medics", tags=["MedicalReader"])
            save(Create(role), by=SYSTEM)
            give(cat.pk, role=role, by=SYSTEM)
        return cat

    def assert_refused(self, person, reason=NO_APP):
        before = stored(person)
        page = self.open_reset(person)
        self.assertContains(page, reason)
        self.assertNotContains(page, 'name="seen"')  # and no button
        sent = self.reset(person, seen=str(versions(person)["password"]))
        self.assertContains(sent, reason)
        self.assertNotRegex(sent.content.decode(), SHAPE)
        with self.assertRaisesMessage(Refusal, reason):
            temporary.set_temporary_password(person, by=self.by_ada())
        self.assertEqual(stored(person), before)

    def test_without_an_app_only_root_mode_can_set_one(self):
        for how in ("tag", "role"):
            with self.subTest(how):
                self.assert_refused(self.medical(how, email=f"{how}@example.org"))

    def test_root_mode_and_the_program_still_can(self):
        cat = self.medical()
        eve = self.in_root_mode()
        password = shown_password(self.reset(cat, client=eve))
        self.assertTrue(Person.objects.get(pk=cat.pk).check_password(password))
        temporary.set_temporary_password(cat, by=SYSTEM)

    def test_with_an_app_set_up_an_account_manager_can(self):
        cat = self.medical()
        self.enrol(CAT)
        password = shown_password(self.reset(cat))
        # The new password alone gets no further than the page that asks for a code.
        client = self.device(CAT, password)
        client.post(
            "/change-password/",
            {"current_password": password, "new_password": CHOSEN, "new_password_again": CHOSEN},
        )
        self.assertRedirects(
            client.get("/awaiting-merge/"),
            "/code/?next=/awaiting-merge/",
            fetch_redirect_response=False,
        )
        self.assertTrue(second_step.has_authenticator(cat.pk))

    def test_once_the_app_has_been_reset_they_cannot(self):
        cat = self.medical()
        self.enrol(CAT)
        second_step.reset(cat, by=SYSTEM)
        self.assert_refused(cat)

    def test_it_is_checked_after_the_new_hash_is_worked_out(self):
        cat = self.medical()
        self.enrol(CAT)
        before = stored(cat)["password"]
        seen = seen_on(self.open_reset(cat))
        with meanwhile(sign_in, "hash_password", lambda: second_step.reset(cat, by=SYSTEM)):
            response = self.reset(cat, seen=seen)
        self.assertContains(response, NO_APP)
        self.assertEqual(stored(cat)["password"], before)

    def test_one_that_was_taken_away_no_longer_counts(self):
        cat = self.medical()
        take_away(Grant.objects.get(person_id=cat.pk), by=SYSTEM)
        shown_password(self.reset(cat))

    def test_a_deleted_grant_that_could_be_restored_counts(self):
        cat = self.medical()
        save(Delete(Grant.objects.get(person_id=cat.pk)), by=SYSTEM)
        self.assert_refused(cat, COULD_SEE_MEDICAL)

    def test_so_does_a_deleted_role(self):
        cat = self.medical("role")
        save(Delete(Role.objects.get(name="Medics")), by=SYSTEM)
        self.assert_refused(cat, COULD_SEE_MEDICAL)

    def test_so_does_a_deleted_default_role_that_would_ship_with_it(self):
        install_default_roles(SYSTEM)
        role = Role.objects.get(default_key="Medical")
        save(Update(role, {"tags": ["OfflineCopy"]}, versions(role)), by=SYSTEM)
        cat = make_person(CAT, name="Cat")
        give(cat.pk, role=role, by=SYSTEM)
        shown_password(self.reset(cat))  # while it is there, it gives only what it holds
        save(Delete(Role.objects.get(pk=role.pk)), by=SYSTEM)
        self.assertIn("MedicalReader", DEFAULT_ROLES["Medical"])
        self.assert_refused(cat, COULD_SEE_MEDICAL)


class AskedAgainTests(StaffTestCase):
    """The page asks before the hash is worked out, when nothing is locked. So it is asked
    again, in the transaction that makes the change.
    """

    def stop_managing(self):
        take_away(Grant.objects.get(person_id=self.ada.pk, tag="AccountManager"), by=SYSTEM)

    def test_setting_a_password_after_the_tag_was_taken_away(self):
        before = stored(self.bea)
        seen = seen_on(self.open_reset(self.bea))
        with meanwhile(sign_in, "hash_password", self.stop_managing):
            response = self.reset(self.bea, seen=seen)
        self.assertContains(response, NOT_ANY_MORE)
        self.assertNotRegex(response.content.decode(), SHAPE)
        self.assertEqual(stored(self.bea), before)

    def test_adding_an_account_after_the_tag_was_taken_away(self):
        with meanwhile(temporary, "hash_password", self.stop_managing):
            response = self.add()
        self.assertContains(response, NOT_ANY_MORE)
        self.assertNotRegex(response.content.decode(), SHAPE)
        self.assertFalse(Person.all_objects.filter(email=NEW).exists())

    def test_the_functions_ask_for_themselves(self):
        before = stored(self.ada)
        nobody_much = Actor(self.bea.pk)
        with self.assertRaisesMessage(Refusal, NOT_ANY_MORE):
            temporary.set_temporary_password(self.ada, by=nobody_much)
        with self.assertRaisesMessage(Refusal, NOT_ANY_MORE):
            temporary.create_account("Cy", NEW, by=nobody_much)
        self.assertEqual(stored(self.ada), before)
        self.assertFalse(Person.all_objects.filter(email=NEW).exists())

    def test_root_taken_away_meanwhile_ends_what_root_mode_allowed(self):
        eve = self.in_root_mode()
        give(self.bea.pk, tag="TagAdmin", by=SYSTEM)
        for email in (CAT, DAN):  # two must be left, so hers can go
            give(make_person(email).pk, tag="root", by=SYSTEM)
        before = stored(self.bea)
        seen = seen_on(self.open_reset(self.bea, eve))

        def lose_root():
            take_away(Grant.objects.get(person_id=self.eve.pk, tag="root"), by=SYSTEM)

        with meanwhile(sign_in, "hash_password", lose_root):
            response = self.reset(self.bea, client=eve, seen=seen)
        self.assertContains(response, NOT_ANY_MORE)
        self.assertNotRegex(response.content.decode(), SHAPE)
        self.assertEqual(stored(self.bea), before)


class ShownOnceTests(StaffTestCase):
    def assert_nowhere(self, password, response, client):
        self.assertNotIn(password, everything_stored())
        self.assertNotIn(password, str(dict(response.headers)))
        self.assertNotIn(password, str(response.cookies))
        self.assertNotIn(password, str(client.cookies))
        self.assertNotIn(password, str(dict(client.session)))

    def test_it_is_shown_once_and_never_logged(self):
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

        eve = self.in_root_mode()  # so that the root log is written too
        with override_settings(DEBUG=True):  # Django then logs every query with its values
            made = self.add(client=eve)
            again = self.reset(self.bea, client=eve)
        self.assertTrue(lines)
        for response in (made, again):
            password = shown_password(response)
            self.assertNotIn(password, "\n".join(lines))
            self.assert_nowhere(password, response, eve)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.status_code, 200)  # not sent on to another address
            for address in (PEOPLE, ADD, reset_of(self.bea), "/", "/root-log/"):
                self.assertNotContains(eve.get(address), password)

    def test_the_result_page_is_marked_to_be_cleared_on_leaving(self):
        for response in (self.add(), self.reset(self.bea)):
            password = shown_password(response)
            self.assertContains(
                response,
                f'<p class="temporary" translate="no" data-shown-once>{password}</p>',
                html=False,
            )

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
        client = self.device(ADA)
        client.raise_request_exception = False
        seen = seen_on(self.open_reset(self.bea, client))
        breaks = RuntimeError("broke")
        for broken, send in (
            ("people.sign_in.save", lambda: self.reset(self.bea, client, seen)),
            ("people.temporary.save", lambda: self.add(client=client)),
            ("people.views.people.render", lambda: self.reset(self.bea, client, seen)),
            ("people.views.people.render", lambda: self.add(email=DAN, client=client)),
        ):
            with (
                self.subTest(broken),
                mock.patch.object(temporary, "make_temporary_password", noted),
                mock.patch(broken, side_effect=breaks),
                self.assertLogs("django.request", "ERROR") as logged,
            ):
                send()
                self.assertIn("RuntimeError", reports[-1])
                self.assertNotIn(made[-1], reports[-1])
                self.assertNotIn(made[-1], "\n".join(logged.output))
        self.assertEqual(len(reports), 4)

    def test_reloading_the_result_page_does_not_make_another(self):
        seen = seen_on(self.open_reset(self.bea))
        first = self.reset(self.bea, seen=seen)
        password = shown_password(first)
        before = stored(self.bea)
        lines = Change.objects.count()
        for _ in range(2):  # a reload sends the same form again
            again = self.reset(self.bea, seen=seen)
            self.assertContains(again, CHANGED_SINCE)
            self.assertNotRegex(again.content.decode(), SHAPE)
        self.assertEqual((stored(self.bea), Change.objects.count()), (before, lines))
        self.assertTrue(signs_in(BEA, password))
        # Opened again on purpose, it works.
        self.assertNotEqual(shown_password(self.reset(self.bea)), password)

    def test_nor_after_signing_in_again(self):
        seen = seen_on(self.open_reset(self.bea))
        self.reset(self.bea, seen=seen)
        before = stored(self.bea)
        self.assertContains(self.reset(self.bea, client=self.device(ADA), seen=seen), CHANGED_SINCE)
        self.assertEqual(stored(self.bea), before)

    def test_a_password_the_owner_chose_meanwhile_is_not_replaced(self):
        seen = seen_on(self.open_reset(self.bea))
        sign_in.set_password(self.bea, CHOSEN, by=Actor(self.bea.pk))
        before = stored(self.bea)
        self.assertContains(self.reset(self.bea, seen=seen), CHANGED_SINCE)
        self.assertEqual(stored(self.bea), before)

    def test_a_form_that_does_not_say_what_it_saw_does_nothing(self):
        before = stored(self.bea)
        self.assertContains(self.browser.post(reset_of(self.bea)), CHANGED_SINCE)
        self.assertEqual(stored(self.bea), before)

    def test_reloading_after_adding_an_account_does_not_make_another(self):
        password = shown_password(self.add())
        before = list(Person.all_objects.order_by("pk").values())
        again = self.add()
        self.assertContains(again, escape(KNOWN))
        self.assertNotRegex(again.content.decode(), SHAPE)
        self.assertEqual(list(Person.all_objects.order_by("pk").values()), before)
        self.assertTrue(signs_in(NEW, password))

    def test_the_button_is_not_pressed_by_the_click_that_opened_the_page(self):
        address = reset_of(self.bea)
        self.assertContains(
            self.open_reset(self.bea),
            f'<form method="post" action="{address}" data-read-first>',
        )


class AddingTests(StaffTestCase):
    def test_adding_an_account(self):
        response = self.add(name="  Cy  ", email=" New@Example.org ")
        person = Person.objects.get(email=NEW)
        self.assertEqual(
            (person.name, person.must_change_password, person.created_by),
            ("Cy", True, self.ada.pk),
        )
        self.assertContains(response, NEW)
        self.assertContains(response, "<bdi>Cy</bdi>")
        self.assertTrue(signs_in(NEW, shown_password(response)))
        self.assertEqual(
            {line.actor_id for line in Change.objects.filter(record_id=person.pk)}, {self.ada.pk}
        )
        self.assertFalse(Grant.objects.filter(person_id=person.pk).exists())

    def test_the_function_gives_back_the_person_and_the_password(self):
        person, password = temporary.create_account("Cy", NEW, by=SYSTEM)
        self.assertEqual(person, Person.objects.get(email=NEW))
        self.assertTrue(person.check_password(password))
        self.assertTrue(person.must_change_password)

    def assert_refused(self, name, email, reason):
        before = Person.all_objects.count()
        response = self.add(name=name, email=email)
        self.assertContains(response, escape(reason))
        self.assertNotRegex(response.content.decode(), SHAPE)
        with self.assertRaisesMessage(Refusal, reason):
            temporary.create_account(name, email, by=self.by_ada())
        self.assertEqual(Person.all_objects.count(), before)

    def test_creating_with_a_known_email_says_so(self):
        for email in (BEA, " BEA@Example.org "):
            with self.subTest(email):
                before = stored(self.bea)
                self.assert_refused("Not Bea", email, KNOWN)
                self.assertEqual(stored(self.bea), before)

    def test_the_email_of_a_deleted_account_counts_as_known(self):
        save(Delete(self.bea), by=SYSTEM)
        self.assert_refused("Bea again", BEA, KNOWN)

    def test_the_databases_own_refusal_of_an_email_is_not_a_500(self):
        # Another request made the account between the look and the save.
        exists = mock.patch.object(temporary, "_has_account", side_effect=[False, True])
        with exists:
            response = self.add(email=BEA)
        self.assertContains(response, escape(KNOWN))
        self.assertEqual(Person.all_objects.count(), 2)

    def test_another_database_fault_is_not_hidden(self):
        fault = temporary.IntegrityError("broke")
        with (
            mock.patch.object(temporary, "save", side_effect=fault),
            self.assertRaises(temporary.IntegrityError),
        ):
            temporary.create_account("Cy", NEW, by=SYSTEM)

    def test_names_are_checked_as_at_sign_up(self):
        for name, reason in (
            ("Cy\tone", CONTROL),
            ("Cy\n", CONTROL),
            ("Cy\u2028", CONTROL),
            ("Cy \u202eone", DIRECTION),
            ("\u200b\u200b", UNSEEN),
            ("\u3164", UNSEEN),
        ):
            with self.subTest(repr(name)):
                self.assert_refused(name, NEW, reason)

    def test_so_are_emails_and_nothing_may_be_left_out(self):
        for name, email, reason in (
            ("", NEW, "This field is required."),
            ("   ", NEW, UNSEEN),
            ("Cy", "", "This field is required."),
            ("Cy", "not an address", "Enter a valid email address."),
            ("c" * 201, NEW, "Ensure this value has at most 200 characters"),
        ):
            with self.subTest(name=name[:10], email=email):
                before = Person.all_objects.count()
                response = self.add(name=name, email=email)
                self.assertEqual(response.status_code, 200)
                self.assertNotRegex(response.content.decode(), SHAPE)
                with self.assertRaises(Refusal):
                    temporary.create_account(name, email, by=self.by_ada())
                self.assertEqual(Person.all_objects.count(), before)

    def test_a_refusal_quotes_nothing(self):
        with self.assertRaises(Refusal) as caught:
            temporary.create_account("secret\tname", "secret address", by=SYSTEM)
        self.assertNotIn("secret", str(caught.exception))

    def test_the_form_keeps_what_was_typed_and_is_not_filled_with_your_own_details(self):
        response = self.add(name="Cy", email="not an address")
        self.assertContains(response, 'value="not an address"')
        self.assertContains(response, 'value="Cy"')
        html = self.browser.get(ADD).content.decode()
        for name, label in (("name", "Name"), ("email", "Email")):
            self.assertIn(f'<label for="id_{name}">{label}</label>', html)
            self.assertRegex(html, rf'<input[^>]*name="{name}"[^>]*autocomplete="off"')


class ListTests(StaffTestCase):
    def test_staff_see_name_and_email_in_the_list(self):  # §15 Default Access
        cat = make_person("", name="Cat")
        response = self.browser.get(PEOPLE)
        for text in ("<bdi>Ada</bdi>", "<bdi>Bea</bdi>", "<bdi>Cat</bdi>", ADA, BEA):
            self.assertContains(response, text)
        self.assertContains(response, f"No email, account ending {cat.pk.hex[-6:]}")

    def test_emails_follow_their_own_rule(self):
        # As it would be if a campaign's settings held contact details closer than names.
        rule = (NeedsTags("MedicalReader"), "see how to reach someone")
        with mock.patch.dict(access._declared, {"person.read_contact": rule}):
            for address in (PEOPLE, reset_of(self.bea)):
                with self.subTest(address):
                    response = self.browser.get(address)
                    self.assertContains(response, "<bdi>Bea</bdi>")
                    self.assertNotContains(response, BEA)
                    self.assertNotContains(response, "No email")

    def test_deleted_accounts_are_not_listed(self):
        save(Delete(self.bea), by=SYSTEM)
        response = self.browser.get(PEOPLE)
        self.assertNotContains(response, BEA)
        self.assertNotRegex(response.content.decode(), BEAS_NAME)

    def test_a_name_is_shown_as_text(self):
        make_person(CAT, name="<b>Cat</b>")
        self.assertContains(self.browser.get(PEOPLE), "&lt;b&gt;Cat&lt;/b&gt;")

    def test_a_player_cannot_see_the_list(self):
        response = self.device(BEA).get(PEOPLE)
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, ADA, status_code=403)

    def test_staff_without_accountmanager_see_no_way_to_change_anything(self):
        cat = make_person(CAT, name="Cat")
        give(cat.pk, tag="Staff", by=SYSTEM)
        response = self.device(CAT).get(PEOPLE)
        self.assertContains(response, BEA)
        self.assertNotContains(response, "temporary-password")
        self.assertNotContains(response, f'href="{ADD}"')


class PermissionTests(StaffTestCase):
    def browser_with(self, *tags):
        person = make_person(f"{'-'.join(tags) or 'none'}@example.org".lower(), name="Someone")
        for tag in tags:
            give(person.pk, tag=tag, by=SYSTEM)
        return self.device(person.email)

    def statuses(self, client):
        """What each page answers, asked for and sent to."""
        seen = str(versions(self.bea)["password"])
        return {
            "list": client.get(PEOPLE).status_code,
            "add": client.get(ADD).status_code,
            "add sent": client.post(ADD, {"name": "Cy", "email": NEW}).status_code,
            "set": client.get(reset_of(self.bea)).status_code,
            "set sent": client.post(reset_of(self.bea), {"seen": seen}).status_code,
        }

    def test_each_action_needs_its_tag(self):
        before = stored(self.bea), Change.objects.count()
        for tags, listing, managing in (
            ((), 403, 403),
            (("Staff",), 200, 403),
            (("TagAdmin",), 403, 403),  # it gives no right to any of these
        ):
            with self.subTest(tags):
                client = self.browser_with(*tags)
                if tags == ("TagAdmin",):
                    client = self.with_code("tagadmin@example.org")
                changes = Change.objects.count()
                found = self.statuses(client)
                self.assertEqual(found.pop("list"), listing)
                self.assertEqual(set(found.values()), {managing})
                self.assertEqual((stored(self.bea), Change.objects.count()), (before[0], changes))
                self.assertFalse(Person.all_objects.filter(email=NEW).exists())
        # With AccountManager alone: no list, but both changes.
        found = self.statuses(self.browser_with("AccountManager"))
        self.assertEqual(found.pop("list"), 403)
        self.assertEqual(set(found.values()), {200})
        self.assertTrue(Person.objects.get(email=NEW).must_change_password)
        self.assertNotEqual(stored(self.bea)["password"], before[0]["password"])

    def test_who_cannot_see_people_is_not_shown_them(self):
        client = self.browser_with("AccountManager")
        for response in (
            client.get(reset_of(self.bea)),
            self.reset(self.bea, client=client),
        ):
            self.assertNotContains(response, BEA)
            self.assertNotRegex(response.content.decode(), BEAS_NAME)
            self.assertContains(response, f"account ending {self.bea.pk.hex[-6:]}")

    def test_signed_out_people_change_nothing(self):
        before = stored(self.bea), Change.objects.count()
        client = Client()
        seen = str(versions(self.bea)["password"])
        for response in (
            client.get(PEOPLE),
            client.post(ADD, {"name": "Cy", "email": NEW}),
            client.post(reset_of(self.bea), {"seen": seen}),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/sign-in/?next=/people/"))
        self.assertEqual((stored(self.bea), Change.objects.count()), before)
        self.assertFalse(Person.all_objects.filter(email=NEW).exists())

    def test_the_forms_need_the_token_that_stops_other_sites_sending_them(self):
        client = Client(enforce_csrf_checks=True)
        client.cookies = self.browser.cookies
        before = stored(self.bea)
        seen = str(versions(self.bea)["password"])
        self.assertEqual(self.add(client=client).status_code, 403)
        self.assertEqual(client.post(reset_of(self.bea), {"seen": seen}).status_code, 403)
        self.assertEqual(stored(self.bea), before)
        self.assertFalse(Person.all_objects.filter(email=NEW).exists())

    def test_the_header_leads_to_the_pages_you_may_use(self):
        people = f'<a href="{PEOPLE}">People</a>'
        add = f'<a href="{ADD}">Add an account</a>'
        for tags, sees_people, sees_add in (
            ((), False, False),
            (("Staff",), True, False),
            (("AccountManager",), False, True),
        ):
            with self.subTest(tags):
                page = self.browser_with(*tags).get("/")
                self.assertEqual(people in page.content.decode(), sees_people)
                self.assertEqual(add in page.content.decode(), sees_add)
        page = self.in_root_mode().get("/")
        self.assertContains(page, people)
        self.assertContains(page, add)


class AwaitingMergeTests(StaffTestCase):
    def test_staff_see_a_stored_email_when_comparing_an_edit(self):
        old = versions(self.bea)
        save(Update(self.bea, {"email": "stored@example.org"}, old), by=SYSTEM)
        edit = Update(self.bea, {"email": "typed@example.org"}, old)
        (item,) = save_or_keep(edit, by=self.by_ada()).awaiting
        response = self.browser.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(response, "stored@example.org")


class TemporaryPasswordWarningTests(StaffTestCase):
    """Whoever set a temporary password knows it, so a TagAdmin is told before giving a
    powerful tag to an account that still has one.
    """

    def setUp(self):
        super().setUp()
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        self.admin = self.with_code(ADA)
        self.cat, _ = temporary.create_account("Cat", CAT, by=SYSTEM)

    def warning(self, person, tag):
        return self.admin.post(f"/access/{person.pk}/give/", {"tag": tag})

    def press(self, warning, person):
        token = warning.context["token"]
        return self.admin.post(f"/access/{person.pk}/give/", {"confirmation": token})

    def test_the_warning_says_so_for_a_powerful_tag(self):
        for tag in ("TagAdmin", "MedicalReader"):
            with self.subTest(tag):
                self.assertContains(self.warning(self.cat, tag), STILL_TEMPORARY)

    def test_not_for_other_tags_or_an_account_with_its_own_password(self):
        self.assertNotContains(self.warning(self.cat, "CheckIn"), STILL_TEMPORARY)
        self.assertNotContains(self.warning(self.bea, "TagAdmin"), STILL_TEMPORARY)

    def test_one_set_after_the_warning_brings_a_new_warning(self):
        warning = self.warning(self.bea, "TagAdmin")
        temporary.set_temporary_password(self.bea, by=self.by_ada())
        again = self.press(warning, self.bea)
        self.assertContains(again, "Someone else changed something after you were shown")
        self.assertContains(again, STILL_TEMPORARY)
        self.assertFalse(Grant.objects.filter(person_id=self.bea.pk).exists())
        # Seen and accepted, it may still be given.
        self.assertEqual(self.press(again, self.bea).status_code, 302)
        self.assertTrue(Grant.objects.filter(person_id=self.bea.pk, tag="TagAdmin").exists())


    def use_a_temporary_password(self, person):
        """Set one, then sign in with it and choose another: all as whoever set it could."""
        temporary.set_temporary_password(person, by=self.by_ada())
        sign_in.set_password(person, CHOSEN, by=Actor(person.pk))
        self.assertFalse(Person.objects.get(pk=person.pk).must_change_password)

    def test_one_used_before_the_button_is_pressed_brings_a_new_warning(self):
        for tag in ("TagAdmin", "MedicalReader"):
            with self.subTest(tag):
                person = make_person(f"{tag.lower()}@example.org", name=tag)
                warning = self.warning(person, tag)
                self.use_a_temporary_password(person)
                again = self.press(warning, person)
                self.assertContains(again, "Someone else changed something after you were shown")
                self.assertFalse(Grant.objects.filter(person_id=person.pk).exists())

    def test_a_password_does_not_matter_for_a_tag_that_needs_no_code(self):
        warning = self.warning(self.bea, "CheckIn")
        self.use_a_temporary_password(self.bea)
        self.assertEqual(self.press(warning, self.bea).status_code, 302)

    def test_the_new_warning_says_whose_password_changed(self):
        dot = make_person(DAN, name="<b>Dot</b>")
        warning = self.warning(dot, "TagAdmin")
        self.assertNotContains(warning, PASSWORD_CHANGED)
        self.use_a_temporary_password(dot)
        again = self.press(warning, dot)
        self.assertContains(again, PASSWORD_CHANGED)
        self.assertContains(
            again, f"<li><bdi>&lt;b&gt;Dot&lt;/b&gt;</bdi> (<bdi>{DAN}</bdi>)</li>"
        )
        self.assertNotContains(again, "<b>Dot</b>")
        self.assertContains(again, "If it wasn't, don't save")
        # Read and accepted, it may still be given.
        self.assertEqual(self.press(again, dot).status_code, 302)

    def test_one_that_is_still_temporary_is_said_to_have_changed_too(self):
        warning = self.warning(self.bea, "MedicalReader")
        temporary.set_temporary_password(self.bea, by=self.by_ada())
        again = self.press(warning, self.bea)
        self.assertContains(again, PASSWORD_CHANGED)
        self.assertContains(again, STILL_TEMPORARY)

    def test_another_change_does_not_say_a_password_changed(self):
        warning = self.warning(self.bea, "TagAdmin")
        give(self.cat.pk, tag="CheckIn", by=SYSTEM)
        other = make_person(DAN, name="Dan")
        self.use_a_temporary_password(other)  # not someone who would gain this
        again = self.press(warning, self.bea)
        self.assertContains(again, SOMETHING_CHANGED)
        self.assertNotContains(again, PASSWORD_CHANGED)

    def test_only_those_whose_password_changed_are_named(self):
        role = Role(name="Medics", tags=[])
        save(Create(role), by=SYSTEM)
        give(self.bea.pk, role=role, by=SYSTEM)

        def add_medical():
            found = Role.objects.get(pk=role.pk)
            save(Update(found, {"tags": ["MedicalReader"]}, versions(found)), by=SYSTEM)

        then = fingerprint(preview(add_medical))
        self.assertEqual(password_changes(then, preview(add_medical)), frozenset())
        give(self.cat.pk, role=role, by=SYSTEM)  # now would gain too, but changed nothing
        self.use_a_temporary_password(self.bea)
        self.assertEqual(password_changes(then, preview(add_medical)), {self.bea.pk})

    def test_the_warning_says_so_for_a_role_too(self):
        install_default_roles(SYSTEM)
        role = Role.objects.get(default_key="Medical")
        response = self.admin.post(f"/access/{self.cat.pk}/give/", {"role": str(role.pk)})
        self.assertContains(response, STILL_TEMPORARY)


def give_app(person):
    """An authenticator app, as one that has been set up is stored."""
    app = Authenticator(person=person, secret="sealed", confirmed_at=timezone.now())
    save(Create(app), by=SYSTEM)


class NoAppWarningTests(StaffTestCase):
    """With no authenticator app, whoever knows an account's password could set one up, so
    a TagAdmin is told before giving it a tag that needs a code.
    """

    def setUp(self):
        super().setUp()
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        self.admin = self.with_code(ADA)

    def warning(self, person, tag):
        response = self.admin.post(f"/access/{person.pk}/give/", {"tag": tag})
        self.assertTemplateUsed(response, "change_warning.html")
        return response

    def press(self, warning, person):
        token = warning.context["token"]
        return self.admin.post(f"/access/{person.pk}/give/", {"confirmation": token})

    def has(self, person, tag):
        return Grant.objects.filter(person_id=person.pk, tag=tag, removed_at=None).exists()

    def test_the_warning_says_so_for_a_tag_that_needs_a_code(self):
        for tag in ("TagAdmin", "MedicalReader"):
            with self.subTest(tag):
                response = self.warning(self.bea, tag)
                self.assertContains(response, NO_APP_YET)
                self.assertContains(response, COULD_SET_ONE_UP)
                self.assertNotContains(response, STILL_TEMPORARY)

    def test_not_for_other_tags_or_an_account_with_an_app(self):
        self.assertNotContains(self.warning(self.bea, "CheckIn"), NO_APP_YET)
        give_app(self.bea)
        response = self.warning(self.bea, "TagAdmin")
        self.assertNotContains(response, NO_APP_YET)
        self.assertNotContains(response, COULD_SET_ONE_UP)

    def test_with_a_temporary_password_too_both_are_said_at_once(self):
        cat, _ = temporary.create_account("Cat", CAT, by=SYSTEM)
        response = self.warning(cat, "MedicalReader")
        self.assertContains(response, STILL_TEMPORARY, count=1)
        self.assertContains(response, NO_APP_YET, count=1)
        self.assertContains(response, COULD_SET_ONE_UP, count=1)
        give_app(cat)
        response = self.warning(cat, "MedicalReader")
        self.assertContains(response, STILL_TEMPORARY)
        self.assertNotContains(response, NO_APP_YET)

    def test_it_only_warns(self):
        warning = self.warning(self.bea, "MedicalReader")
        self.assertEqual(self.press(warning, self.bea).status_code, 302)
        self.assertTrue(self.has(self.bea, "MedicalReader"))

    def test_an_app_removed_after_the_warning_brings_a_new_warning(self):
        give_app(self.bea)
        warning = self.warning(self.bea, "MedicalReader")
        second_step.reset(self.bea, by=SYSTEM)
        again = self.press(warning, self.bea)
        self.assertContains(again, SOMETHING_CHANGED)
        self.assertContains(again, COULD_SET_ONE_UP)
        self.assertFalse(self.has(self.bea, "MedicalReader"))

    def test_an_app_set_up_after_the_warning_brings_a_new_warning(self):
        warning = self.warning(self.bea, "MedicalReader")
        give_app(self.bea)
        again = self.press(warning, self.bea)
        self.assertContains(again, SOMETHING_CHANGED)
        self.assertNotContains(again, NO_APP_YET)
        self.assertFalse(self.has(self.bea, "MedicalReader"))
        self.assertEqual(self.press(again, self.bea).status_code, 302)

    def test_the_warning_says_so_for_a_role_too(self):
        install_default_roles(SYSTEM)
        role = Role.objects.get(default_key="Medical")
        response = self.admin.post(f"/access/{self.bea.pk}/give/", {"role": str(role.pk)})
        self.assertContains(response, COULD_SET_ONE_UP)


class OneTransactionTests(Staff, BunnyTransactionTestCase):
    """Real commits, so that another connection can try to get in between."""

    def test_nothing_can_be_given_between_the_check_and_the_change(self):
        real = temporary.why_not_temporary
        done = threading.Event()

        def someone_else():
            try:
                give(self.bea.pk, tag="TagAdmin", by=SYSTEM)
                done.set()
            finally:
                connection.close()  # each thread opens its own

        thread = threading.Thread(target=someone_else)
        got_in = []

        def then_they_try(person, by):
            found = real(person, by)
            if not thread.ident:
                thread.start()
                got_in.append(done.wait(timeout=1))
            return found

        with mock.patch.object(temporary, "why_not_temporary", then_they_try):
            temporary.set_temporary_password(self.bea, by=self.by_ada())
        thread.join(timeout=20)
        self.assertEqual(got_in, [False])
        self.assertTrue(done.is_set())  # and it went through afterwards
        password = Change.objects.filter(record_id=self.bea.pk, part="password").latest("seq")
        grant = Change.objects.filter(record_kind="grant", part="tag").latest("seq")
        self.assertLess(password.seq, grant.seq)
