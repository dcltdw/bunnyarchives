"""What `manage.py tidy` clears of signing in, and what goes on working afterwards."""

import datetime

from django.contrib.sessions.models import Session
from django.utils import timezone

from core import tidy
from core.grants import give
from core.models import Role
from core.policies import change
from core.save import SYSTEM, Create, save
from core.testing import BunnyTestCase
from people import failures, second_step
from people.models import FailedSignIn, UsedCode
from people.tests.helpers import RIGHT, WRONG, at, make_person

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
