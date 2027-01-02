"""What `manage.py tidy` clears of signing in, and what goes on working afterwards."""

import datetime
from io import StringIO

from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from core import tidy
from core.grants import give
from core.models import Change, Role
from core.policies import change
from core.save import SYSTEM, Actor, Create, save
from core.testing import BunnyTestCase
from people import failures, second_step, temporary
from people.models import FailedSignIn, Person, UsedCode
from people.sign_in import set_password
from people.sign_up import sign_up
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    emails_to,
    link_in,
    make_person,
    open_sign_up,
    ours,
    weaker,
)

ADA, ADDRESS = "ada@example.org", "192.0.2.1"


class TidyTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def test_tidy_clears_old_failures_codes_and_sessions(self):
        long_ago = timezone.now() - datetime.timedelta(days=60)
        with at(long_ago):
            failures.note(ADA, ADDRESS)
        recent = failures.note(ADA, ADDRESS)
        step = second_step._current_step()
        UsedCode.objects.create(person_id=self.ada.pk, step=step - 100_000)
        kept = UsedCode.objects.create(person_id=self.ada.pk, step=step - 1)
        Session.objects.create(session_key="o" * 32, session_data="", expire_date=long_ago)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        live = self.client.session.session_key
        tidy.run()
        self.assertEqual(list(FailedSignIn.objects.all()), [recent])
        self.assertEqual(list(UsedCode.objects.all()), [kept])
        self.assertEqual(list(Session.objects.values_list("pk", flat=True)), [live])
        self.assertTrue(self.client.get("/").wsgi_request.user.is_authenticated)

    def test_a_clock_ahead_when_tidy_runs_lifts_no_lock(self):
        for _ in range(failures.LIMIT):
            self.client.post("/sign-in/", {"email": ADA, "password": WRONG})
        with at(timezone.now() + datetime.timedelta(days=400)):
            tidy.run()
        # The clock is put right, and the lock is still there.
        self.assertTrue(failures.is_locked(ADA, "127.0.0.1"))

    def test_tries_made_while_tidy_runs_are_kept(self):
        """tidy reads the clock once, and may spend minutes on the change log before this."""
        start = timezone.now()
        with at(start + datetime.timedelta(seconds=90)):
            for _ in range(failures.LIMIT):
                failures.note(ADA, ADDRESS)
            tidy.run(start)
            self.assertTrue(failures.is_locked(ADA, ADDRESS))

    def test_a_clock_ahead_when_tidy_runs_lets_no_code_be_used_again(self):
        step = second_step._current_step()
        second_step._use_up(self.ada.pk, [step])
        with at(timezone.now() + datetime.timedelta(days=400)):
            tidy.run()
        with self.assertRaises(second_step.CodeUsed):
            second_step._use_up(self.ada.pk, [step])

    def test_a_lock_on_signing_in_outlasts_tidy(self):
        for _ in range(failures.LIMIT):
            self.client.post("/sign-in/", {"email": ADA, "password": WRONG})
        tidy.run()
        self.assertTrue(failures.is_locked(ADA, "127.0.0.1"))

    def test_a_confirmation_still_makes_its_change_only_once(self):
        change("audit-logging", False, by=SYSTEM)
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        role = Role(name="Door", tags=["CheckIn"])
        save(Create(role), by=SYSTEM)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        session = self.client.session
        session["code_entered"] = True
        session.save()
        url = f"/roles/{role.pk}/delete/"
        token = self.client.post(url).context["token"]
        with at(timezone.now() + datetime.timedelta(seconds=1)):
            self.client.post(url, {"confirmation": token})
        self.assertTrue(Role.all_objects.get(pk=role.pk).deleted)
        tidy.run()
        response = self.client.post(url, {"confirmation": token})
        self.assertContains(response, "This change was already saved")


class PasswordLineTests(BunnyTestCase):
    """§15: with audit logging off, the line for a password that someone else set is still
    kept. Someone's own changes to their password are cleared like other things.
    """

    def setUp(self):
        self.ada, self.bea = make_person(ADA), make_person("bea@example.org")
        give(self.ada.pk, tag="AccountManager", by=SYSTEM)
        change("audit-logging", False, by=SYSTEM)

    def password_lines(self, person):
        """Whose changes to this account's password are still in the change log, since it
        was turned off.
        """
        lines = Change.objects.filter(
            record_id=person.pk, part="password", while_logging_off=True
        )
        return list(lines.values_list("actor_id", "before", "after", "always_logged"))

    def kept(self, actor_id):
        return (actor_id, None, None, True)

    def test_a_temporary_password_set_for_someone(self):
        temporary.set_temporary_password(self.bea, by=Actor(self.ada.pk))
        tidy.run()
        self.assertEqual(self.password_lines(self.bea), [self.kept(self.ada.pk)])
        # Only that line: the rest of the same action is cleared.
        lines = Change.objects.filter(record_id=self.bea.pk, while_logging_off=True)
        self.assertEqual(list(lines.values_list("part", flat=True)), ["password"])

    def test_a_password_set_by_the_program(self):
        set_password(self.bea, "a brand new password", by=SYSTEM)
        tidy.run()
        self.assertEqual(self.password_lines(self.bea), [self.kept(None)])

    def test_an_account_made_with_a_password_by_someone_else(self):
        cat, _ = temporary.create_account("Cat", "cat@example.org", by=Actor(self.ada.pk))
        dan, _ = temporary.create_account("Dan", "dan@example.org", by=SYSTEM)
        with override_settings(DEBUG=True):
            call_command("dev_person", "eve@example.org", stdout=StringIO())
        eve = Person.objects.get(email="eve@example.org")
        tidy.run()
        self.assertEqual(self.password_lines(cat), [self.kept(self.ada.pk)])
        self.assertEqual(self.password_lines(dan), [self.kept(None)])
        self.assertEqual(self.password_lines(eve), [self.kept(None)])

    def test_an_account_made_with_no_password(self):
        person = Person(email="cat@example.org")
        save(Create(person), by=SYSTEM)
        tidy.run()
        self.assertEqual(self.password_lines(person), [])

    def test_their_own_changes_are_cleared(self):
        set_password(self.bea, "a brand new password", by=Actor(self.bea.pk))
        open_sign_up(self)
        sign_up("Cat", "cat@example.org", "a brand new password")
        (email,) = emails_to("cat@example.org")
        self.client.post(link_in(email), {"password": "a brand new password"})
        cat = Person.objects.get(email="cat@example.org")
        with weaker:
            dan = make_person("dan@example.org")
        with ours:
            self.assertTrue(dan.check_password(RIGHT))  # which makes its hash again
        for person in (self.bea, cat, dan):  # each wrote a line in their own name
            with self.subTest(person.email):
                lines = Change.objects.filter(record_id=person.pk, part="password")
                self.assertEqual(lines.filter(actor_id=person.pk).count(), 1)
        tidy.run()
        for person in (self.bea, cat):
            self.assertEqual(self.password_lines(person), [])
        self.assertEqual(self.password_lines(dan), [self.kept(None)])  # made by the program
