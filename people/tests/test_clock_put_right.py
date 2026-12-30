"""The server's clock was days ahead, then corrected: what was saved meanwhile can still be
changed, on the screens that change it."""

import datetime

from django.utils import timezone

from core.grants import give, tags_of
from core.merge import save_or_keep
from core.models import AwaitingMerge, Grant, Role
from core.save import SYSTEM, Actor, Delete, Restore, Update, save, versions
from core.testing import BunnyTestCase
from core import tidy
from people import failures, second_step
from people.models import FailedSignIn, Person
from people.sign_in import end_sign_ins
from people.tests.helpers import RIGHT, at, make_person
from people.tests.test_access_screens import (
    BEA,
    Screens,
    grant_of,
    held,
    make_role,
    person_at,
    role_at,
)
from people.tests.test_people import reset_of, seen_on, shown_password, signs_in

DAN = "dan@example.org"
CHOSEN = "a made up passphrase"


IP = "127.0.0.1"  # where signs_in comes from


def ahead(**how_far):
    """The clock reads this much later than the real time."""
    return at(timezone.now() + datetime.timedelta(**how_far or {"days": 3}))


class ClockPutRightScreenTests(Screens, BunnyTestCase):
    def setUp(self):
        super().setUp()
        for tag in ("Staff", "AccountManager", "AccountDeleter"):
            give(self.ada.pk, tag=tag, by=SYSTEM)

    def press(self, warning, done):
        self.assert_done(self.confirm(warning), done)

    def stored(self, person):
        return Person.all_objects.get(pk=person.pk)

    def test_tags_given_meanwhile_can_be_taken_away(self):
        with ahead():
            give(self.bea.pk, tag="Staff", by=SYSTEM)
            give(self.bea.pk, tag="CheckIn", by=SYSTEM)
            give(self.bea.pk, tag="KitchenReader", by=SYSTEM)
        page = person_at(self.bea)
        grant = grant_of(self.bea, tag="Staff")
        self.press(self.browser.post(f"{page}take-away/{grant.pk}/"), page)
        self.assertEqual(held(self.bea), ["CheckIn", "KitchenReader"])
        self.press(self.browser.post(f"{page}remove-all/"), page)
        self.assertEqual((held(self.bea), tags_of(self.bea.pk)), ([], frozenset()))

    def test_removing_everything_with_only_some_of_it_dated_ahead(self):
        give(self.bea.pk, tag="CheckIn", by=SYSTEM)
        with ahead():
            give(self.bea.pk, tag="KitchenReader", by=SYSTEM)
        page = person_at(self.bea)
        self.press(self.browser.post(f"{page}remove-all/"), page)
        self.assertEqual(held(self.bea), [])
        right, wrong = [
            Grant.objects.get(person_id=self.bea.pk, tag=tag)
            for tag in ("CheckIn", "KitchenReader")
        ]
        self.assertLessEqual(right.removed_at, timezone.now())
        self.assertGreater(wrong.removed_at, wrong.created_at)

    def test_a_role_saved_meanwhile_can_be_deleted_and_put_back(self):
        with ahead():
            role = make_role("Writers", "Committer")
            save(Delete(role), by=SYSTEM)
            save(Restore(role), by=SYSTEM)
        self.press(self.browser.post(role_at(role, "delete/")), "/roles/")
        self.assertTrue(Role.all_objects.get(pk=role.pk).deleted)

    def test_sign_ins_can_be_ended(self):
        with ahead():
            dan = make_person(DAN)
        browser = self.device(DAN)
        end_sign_ins(dan, by=SYSTEM)
        self.assertFalse(browser.get("/").wsgi_request.user.is_authenticated)

    def test_a_temporary_password_can_be_set(self):
        with ahead():
            dan = make_person(DAN)
        browser = self.device(DAN)
        page = self.browser.get(reset_of(dan))
        password = shown_password(
            self.browser.post(reset_of(dan), {"seen": seen_on(page)})
        )
        self.assertTrue(signs_in(DAN, password))
        self.assertFalse(signs_in(DAN, RIGHT))
        self.assertTrue(self.stored(dan).must_change_password)
        self.assertFalse(browser.get("/").wsgi_request.user.is_authenticated)

    def test_someone_whose_account_was_made_six_hours_ahead_can_change_their_password(self):
        with ahead(hours=6):
            dan = make_person(DAN)
            give(dan.pk, tag="root", by=SYSTEM)
        browser = self.device(DAN)
        secret = self.shown_secret(browser)
        self.send(browser, self.code(secret), "/code/set-up/")
        response = browser.post(
            "/change-password/",
            {"current_password": RIGHT, "new_password": CHOSEN, "new_password_again": CHOSEN},
        )
        self.assertRedirects(response, "/change-password/", fetch_redirect_response=False)
        self.assertTrue(signs_in(DAN, CHOSEN))
        self.assertFalse(signs_in(DAN, RIGHT))

    def test_an_account_restored_meanwhile_can_be_deleted(self):
        with ahead():
            dan = make_person(DAN)
            save(Delete(dan), by=SYSTEM)
            save(Restore(dan), by=SYSTEM)
        browser = self.device(DAN)
        done = save(Delete(dan), by=Actor(self.ada.pk))
        self.assertEqual(done.superseded, ())
        self.assertTrue(self.stored(dan).deleted)
        self.assertFalse(signs_in(DAN, RIGHT))
        self.assertFalse(browser.get("/").wsgi_request.user.is_authenticated)

    def test_an_authenticator_app_set_up_meanwhile_can_be_reset(self):
        with ahead():
            give(self.bea.pk, tag="TagAdmin", by=SYSTEM)
            self.secrets[BEA] = self.enrol(BEA)
        browser = self.with_code(BEA)
        self.assertTrue(second_step.has_authenticator(self.bea.pk))
        second_step.reset(self.bea, by=SYSTEM)
        self.assertFalse(second_step.has_authenticator(self.bea.pk))
        self.assertFalse(browser.get("/").wsgi_request.user.is_authenticated)
        # And they can set up another, as someone who has lost theirs does.
        self.clock += 30
        again = self.device(BEA)
        secret = self.shown_secret(again)
        response = self.send(again, self.code(secret), "/code/set-up/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_an_edit_refused_meanwhile_can_be_settled(self):
        with ahead():
            role = make_role("Writers", "Committer")
            old = versions(role)
            save(Update(role, {"name": "Scribes"}, old), by=SYSTEM)
            kept = save_or_keep(Update(role, {"name": "Authors"}, old), by=Actor(self.ada.pk))
        (item,) = kept.awaiting
        response = self.browser.post(f"/awaiting-merge/{item.pk}/settle/")
        self.assertRedirects(response, "/awaiting-merge/", fetch_redirect_response=False)
        self.assertTrue(AwaitingMerge.objects.get(pk=item.pk).settled)

    def test_wrong_passwords_typed_while_the_clock_was_ahead_stop_counting(self):
        make_person(DAN)
        with ahead(days=365):
            for _ in range(failures.LIMIT):
                failures.count_try(DAN, IP)
            self.assertTrue(failures.is_locked(DAN, IP))
        self.assertFalse(failures.is_locked(DAN, IP))
        self.assertTrue(signs_in(DAN, RIGHT))

    def test_wrong_codes_typed_while_the_clock_was_ahead_stop_counting(self):
        dan = make_person(DAN)

        def code_try():
            return failures.count_code_try(DAN, "192.0.2.1", dan.pk)

        with ahead(days=365):
            for number in range(failures.CODE_LIMIT):  # from addresses of their own
                failures.count_code_try(DAN, f"192.0.2.{number + 10}", dan.pk)
            self.assertIsNone(code_try())
        self.assertIsNotNone(code_try())

    def test_tries_of_the_last_few_seconds_still_count(self):
        """A small correction to the clock frees nobody."""
        dan = make_person(DAN)
        with ahead(seconds=2):
            for _ in range(failures.LIMIT):
                failures.count_try(DAN, IP)
            for number in range(failures.CODE_LIMIT):
                failures.count_code_try(DAN, f"192.0.2.{number + 10}", dan.pk)
        tidy.run()
        self.assertTrue(failures.is_locked(DAN, IP))
        self.assertIsNone(failures.count_code_try(DAN, "192.0.2.1", dan.pk))

    def test_tidy_clears_tries_dated_ahead(self):
        with ahead(days=365):
            failures.note(DAN, IP)
        kept = failures.note(DAN, IP)
        tidy.run()
        self.assertEqual(list(FailedSignIn.objects.all()), [kept])
