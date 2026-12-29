"""The Bootstrap Lock: what it takes to lift it, and that it never comes back."""

import datetime
import threading
from unittest import mock

from django.db import connection
from django.test import Client
from django.utils import timezone

from core import policies, tidy
from core.grants import give, take_away
from core.models import Change, Grant
from core.policies import change, setup_is_finished
from core.records import writing
from core.save import SYSTEM, Actor, Create, Delete, Purge, Refusal, Update, save
from core.testing import BunnyTransactionTestCase
from first_run import setup
from first_run.models import SetupState, WrongSetupCode
from first_run.setup import finish_if_ready, is_locked, missing
from first_run.tests.helpers import (
    ADA,
    BEA,
    CAT,
    HOLDERS,
    SITE,
    NewSiteTestCase,
    code_in,
    reissue,
    shown_password,
    undone_afterwards,
)
from people import second_step
from people.models import Authenticator, Person
from people.temporary import password_seen, set_temporary_password
from people.tests.helpers import at


class LockTests(NewSiteTestCase):
    def test_a_database_nobody_has_set_up_is_locked(self):
        self.assertTrue(is_locked())
        self.assertFalse(setup_is_finished())
        self.assertEqual(SetupState.all_objects.count(), 0)

    def test_the_wizard_needs_a_waiver_an_edition_and_enough_root_holders(self):
        def needed(word):
            return any(word in each for each in missing())

        self.assertEqual(len(missing()), 3)
        self.assertTrue(needed("waiver") and needed("rulebook edition") and needed("root"))
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.assertEqual(len(missing()), 2)
        self.assertFalse(needed("root"))
        self.assertTrue(is_locked())
        self.add_waiver()
        self.assertEqual(missing(), ("The current rulebook edition.",))
        self.assertTrue(is_locked())  # holders and a waiver are not enough
        self.assertFalse(finish_if_ready())
        self.set_edition()
        self.assertEqual(missing(), ())
        self.assertFalse(is_locked())

    def test_an_edition_and_holders_without_a_waiver_are_not_enough(self):
        self.set_edition()
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.assertTrue(is_locked())
        self.add_waiver()  # the policy change lifts it
        self.assertFalse(is_locked())

    def test_holders_count_only_once_their_app_is_set_up(self):
        self.add_waiver()
        self.set_edition()
        ada = self.root_holder(ADA, app=False)
        bea = self.root_holder(BEA, app=False)
        self.assertIn("(0 so far)", " ".join(missing()))
        self.give_app(ada)
        self.assertTrue(is_locked())
        self.assertIn("(1 so far)", " ".join(missing()))
        self.give_app(bea)  # setting up the app lifts it
        self.assertFalse(is_locked())

    def test_giving_root_to_someone_who_has_an_app_lifts_it(self):
        self.add_waiver()
        self.set_edition()
        self.root_holder(ADA)
        bea = self.person(BEA)
        self.give_app(bea)
        self.assertTrue(is_locked())
        give(bea.pk, tag="root", by=SYSTEM)
        self.assertFalse(is_locked())

    def test_a_deleted_holder_is_not_counted(self):
        self.add_waiver()
        self.set_edition()
        ada = self.root_holder(ADA)
        self.root_holder(CAT, app=False)  # so that the minimum lets one go
        bea = self.root_holder(BEA, app=False)
        save(Delete(ada), by=SYSTEM)
        self.give_app(bea)
        self.assertTrue(is_locked())
        self.assertIn("(1 so far)", " ".join(missing()))

    def test_with_a_minimum_of_three_two_are_not_enough(self):
        change("root-holders", {"min": 3, "max": 4}, by=SYSTEM)
        self.add_waiver()
        self.set_edition()
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.assertTrue(is_locked())
        self.assertIn("At least 3 people", " ".join(missing()))
        self.root_holder(CAT)
        self.assertFalse(is_locked())

    def test_it_cant_open_with_more_holders_than_the_maximum(self):
        ada, bea = self.root_holder(ADA), self.root_holder(BEA)
        self.root_holder(CAT)
        self.set_edition()
        for by in (Actor(ada.pk, root_mode=True), SYSTEM):
            with self.subTest(by), self.assertRaisesMessage(Refusal, "3 people hold root"):
                change("root-holders", {"min": 2, "max": 2}, by=by)
        self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})

    def test_lowering_the_minimum_to_what_there_is_lifts_it(self):
        change("root-holders", {"min": 3, "max": 4}, by=SYSTEM)
        self.add_waiver()
        self.set_edition()
        self.root_holder(ADA)
        self.root_holder(BEA)
        change("root-holders", {"min": 2, "max": 4}, by=SYSTEM)
        self.assertFalse(is_locked())

    def test_a_change_that_is_only_previewed_doesnt_lift_it(self):
        from core.access_change import preview

        self.add_waiver()
        self.set_edition()
        self.root_holder(ADA)
        bea = self.person(BEA)
        self.give_app(bea)
        preview(lambda: give(bea.pk, tag="root", by=SYSTEM))
        self.assertTrue(is_locked())
        self.assertFalse(SetupState.all_objects.filter(finished_at__isnull=False).exists())

    def test_finishing_is_recorded_in_the_log_in_the_programs_name(self):
        ada = self.root_holder(ADA)
        bea = self.root_holder(BEA)
        self.add_waiver()
        self.set_edition()
        line = Change.objects.get(record_kind="setup_state", part="finished_at")
        self.assertIsNone(line.actor_id)
        self.assertTrue(line.always_logged)
        self.assertNotIn(line.record_id, (ada.pk, bea.pk))


class NeverComesBackTests(NewSiteTestCase):
    def lift(self):
        self.ada = self.root_holder(ADA)
        self.bea = self.root_holder(BEA)
        self.add_waiver()
        self.set_edition()
        self.assertFalse(is_locked())

    def test_once_lifted_it_never_comes_back(self):
        self.lift()
        finished = SetupState.objects.get().finished_at
        second_step.reset(self.ada, by=SYSTEM)
        second_step.reset(self.bea, by=SYSTEM)
        change("required-waivers", [], by=SYSTEM)
        change("root-holders", {"min": 2, "max": 2}, by=SYSTEM)
        self.assertFalse(Authenticator.objects.exists())
        self.assertFalse(is_locked())
        self.assertTrue(setup_is_finished())
        self.assertEqual(missing(), ())
        self.assertTrue(finish_if_ready())
        self.assertEqual(SetupState.objects.get().finished_at, finished)

    def test_a_record_marked_deleted_still_says_it_was_lifted(self):
        self.lift()
        with writing():  # as no save is allowed to do
            SetupState.all_objects.all().update(deleted=True)
        self.assertFalse(is_locked())

    def test_holders_dropping_below_the_minimum_doesnt_lock_it_again(self):
        self.lift()
        second_step.reset(self.bea, by=SYSTEM)
        cat = self.person(CAT)
        give(cat.pk, tag="root", by=SYSTEM)
        take_away(Grant.objects.get(person_id=self.ada.pk, tag="root"), by=SYSTEM)
        self.assertFalse(is_locked())

    def test_the_record_of_it_cant_be_undone(self):
        self.lift()
        state = SetupState.objects.get()
        for ops in (
            Delete(state),
            Purge(state, ("finished_at",)),
            Update(state, {"finished_at": None}),
            Update(state, {"finished_at": timezone.now() + datetime.timedelta(seconds=1)}),
            Create(SetupState()),
        ):
            with self.subTest(ops), self.assertRaises(Refusal):
                save(ops, by=SYSTEM)
        self.assertFalse(is_locked())

    def test_nobody_but_the_program_writes_it(self):
        self.lift()
        state = SetupState.objects.get()
        for by in (Actor(self.ada.pk), Actor(self.ada.pk, root_mode=True)):
            with self.subTest(by.root_mode), self.assertRaises(Refusal):
                save(Update(state, {"code_hash": "0" * 64}), by=by)
        self.assertEqual(SetupState.objects.get().code_hash, "")

    def test_nobody_can_lift_it_by_saving(self):
        ada = self.person(ADA)
        with self.assertRaises(Refusal):
            save(Create(SetupState(finished_at=timezone.now())), by=Actor(ada.pk, root_mode=True))
        self.assertTrue(is_locked())


class CodeTests(NewSiteTestCase):
    def test_the_code_is_stored_only_as_a_hash(self):
        code = self.start_setup()
        state = SetupState.objects.get()
        self.assertNotIn(code, state.code_hash)
        self.assertNotIn(code.replace("-", ""), state.code_hash)
        self.assertEqual(len(state.code_hash), 64)
        logged = str(list(Change.objects.values_list("before", "after")))
        self.assertNotIn(code, logged)
        self.assertNotIn(state.code_hash, logged)

    def test_it_lasts_24_hours(self):
        start = timezone.now()
        with at(start):
            code = self.start_setup()
        self.assertEqual(
            SetupState.objects.get().code_expires_at, start + datetime.timedelta(hours=24)
        )
        with at(start + datetime.timedelta(hours=24, seconds=1)):
            response = self.enter(code)
        self.assertContains(response, "no code that works now")
        self.assertNotIn("setup_entered", self.client.session)

    def test_it_works_just_before_then(self):
        start = timezone.now()
        with at(start):
            code = self.start_setup()
        with at(start + datetime.timedelta(hours=23, minutes=59)):
            self.assertRedirects(self.enter(code), SITE, fetch_redirect_response=False)

    def test_a_clock_put_back_doesnt_make_it_last_longer(self):
        code = self.start_setup()
        with at(timezone.now() - datetime.timedelta(days=2)):
            response = self.enter(code)
        self.assertContains(response, "no code that works now")

    def test_wrong_tries_count_with_the_clock_behind_what_is_stored(self):
        ahead = timezone.now() + datetime.timedelta(seconds=20)
        with at(ahead):
            code = self.start_setup()
        for _ in range(5):
            self.enter("aaaa-aaaa-aaaa-aaaa")
        self.assertEqual(WrongSetupCode.objects.count(), 5)
        self.assertContains(self.enter(code), "no code that works now")

    def test_typed_with_capitals_spaces_or_no_hyphens_it_still_works(self):
        for tidy in (
            str.upper,
            lambda code: f"  {code} ",
            lambda code: code.replace("-", ""),
            lambda code: code.replace("-", " "),
        ):
            code = tidy(self.start_setup())
            self.assertEqual(self.enter(code, Client()).status_code, 302, "refused")

    def test_a_new_code_has_five_tries_of_its_own(self):
        self.start_setup()
        for _ in range(5):
            self.enter("aaaa-aaaa-aaaa-aaaa")
        self.assertRedirects(self.enter(self.start_setup()), SITE, fetch_redirect_response=False)

    def test_it_opens_the_wizard_once(self):
        code = self.start_setup()
        first, second = Client(), Client()
        self.assertEqual(self.enter(code, first).status_code, 302)
        self.assertContains(self.enter(code, second), "no code that works now")
        self.assertEqual(first.get(SITE).status_code, 200)
        self.assertRedirects(second.get(SITE), "/setup/", fetch_redirect_response=False)

    def test_entering_it_adds_the_default_roles(self):
        from core.models import Role

        self.assertFalse(Role.objects.exists())
        self.wizard()
        self.assertEqual(Role.objects.count(), 9)

    def test_entering_it_gives_the_session_a_new_key(self):
        session = self.client.session
        session["planted"] = True
        session.save()
        before = session.session_key
        self.wizard()
        self.assertNotEqual(self.client.session.session_key, before)


class ClockPutRightTests(NewSiteTestCase):
    """The clock was ahead when start_setup ran, and has since been corrected."""

    AHEAD = (datetime.timedelta(minutes=10), datetime.timedelta(days=30))

    def while_ahead(self, ahead):
        return at(timezone.now() + ahead)

    def test_the_site_still_opens_once_it_has_what_it_needs(self):
        for ahead in self.AHEAD:
            with self.subTest(ahead=ahead), undone_afterwards():
                with self.while_ahead(ahead):
                    self.wizard(Client())
                self.add_waiver()
                self.set_edition()
                self.root_holder(ADA)
                self.root_holder(BEA)
                self.assertFalse(is_locked(), missing())

    def test_start_setup_gives_a_code_that_works(self):
        for ahead in self.AHEAD:
            with self.subTest(ahead=ahead), undone_afterwards():
                with self.while_ahead(ahead):
                    self.start_setup()
                client = self.wizard(Client())
                self.assertEqual(client.get(SITE).status_code, 200)

    def test_a_browser_let_in_meanwhile_can_get_back_in(self):
        for ahead in self.AHEAD:
            with self.subTest(ahead=ahead), undone_afterwards():
                client = Client()
                with self.while_ahead(ahead):
                    self.wizard(client)
                    client.post(SITE, {"site_name": "Stoneharbor", "time_zone": "UTC"})
                # A code never lasts longer than it was made for, whatever the clock does.
                self.assertRedirects(client.get(SITE), "/setup/", fetch_redirect_response=False)
                self.wizard(client)  # but a new one is to be had at once
                self.assertContains(client.get(SITE), 'value="Stoneharbor"')

    def test_the_accounts_made_meanwhile_can_be_changed_too(self):
        with self.while_ahead(datetime.timedelta(days=30)):
            ada = self.root_holder(ADA, app=False)
        password = set_temporary_password(ada, SYSTEM)
        self.assertTrue(Person.objects.get(pk=ada.pk).check_password(password))


class SetupPasswordLineTests(NewSiteTestCase):
    """The wizard sets passwords for other people, and the line for each is always kept."""

    def test_the_root_holders_it_makes(self):
        change("audit-logging", False, by=SYSTEM)
        self.wizard()
        self.add_holder("Ada", ADA)
        ada = Person.objects.get(email=ADA)
        again = self.client.post(reissue(ada), {"seen": password_seen(ada)})
        self.assertIsNotNone(shown_password(again))
        tidy.run()
        lines = Change.objects.filter(record_id=ada.pk, part="password")
        self.assertEqual(
            list(lines.values_list("actor_id", "always_logged")), [(None, True), (None, True)]
        )


class AtTheSameMomentTests(BunnyTransactionTestCase):
    set_up_site = False

    def all_at_once(self, codes):
        ready, answers = threading.Barrier(len(codes)), []

        def one(code):
            client = Client()
            try:
                ready.wait(timeout=30)
                response = client.post("/setup/", {"code": code})
                answers.append(response.status_code)
            except Exception as error:
                answers.append(type(error))
            finally:
                connection.close()

        real = setup._matches

        def slowly(code, state):
            # So looking and acting done apart would be caught out.
            threading.Event().wait(0.05)
            return real(code, state)

        with mock.patch.object(setup, "_matches", slowly):
            threads = [threading.Thread(target=one, args=(code,)) for code in codes]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        return answers

    def start(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("start_setup", stdout=out)
        return code_in(out.getvalue())

    def test_two_people_with_the_code_get_one_wizard_between_them(self):
        code = self.start()
        self.assertCountEqual(self.all_at_once([code] * 4), [302, 200, 200, 200])

    def test_wrong_tries_at_once_get_no_more_than_five(self):
        self.start()
        self.all_at_once(["aaaa-aaaa-aaaa-aaaa"] * 8)
        self.assertEqual(WrongSetupCode.objects.count(), 5)
