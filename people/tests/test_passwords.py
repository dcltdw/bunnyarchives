"""Checking and changing passwords. The pages are tested in test_sign_in.py."""

import datetime
import threading
import time
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth.hashers import Argon2PasswordHasher
from django.db import connection
from django.test import RequestFactory, override_settings
from django.utils import timezone

from bunnyarchives import settings as our_settings
from core.models import Change
from core.save import SYSTEM, Actor, Delete, Purge, Refusal, Update, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import failures
from people.models import FailedSignIn, Person
from people.sign_in import Locked, set_password, tidy_password, try_password
from people.tests.helpers import RIGHT, WRONG, counting_hashes, make_person

ADA = "ada@example.org"


def attempt(email, password, ip="192.0.2.1"):
    return try_password(RequestFactory().post("/sign-in/", REMOTE_ADDR=ip), email, password)


class WeakArgon2(Argon2PasswordHasher):
    """Argon2id as an older, weaker setting might have left it."""

    time_cost = 1
    memory_cost = 8
    parallelism = 1


weaker = override_settings(PASSWORD_HASHERS=["people.tests.test_passwords.WeakArgon2"])
ours = override_settings(PASSWORD_HASHERS=our_settings.PASSWORD_HASHERS)


class TryPasswordTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def assert_locked(self, email=ADA):
        with self.assertRaises(Locked):
            attempt(email, RIGHT)

    def test_the_right_password_gives_the_person_and_counts_nothing(self):
        self.assertEqual(attempt(" Ada@Example.org ", RIGHT), self.ada)
        self.assertFalse(FailedSignIn.objects.exists())

    def test_a_wrong_one_is_counted_and_the_fifth_locks(self):
        for _ in range(5):
            self.assertIsNone(attempt(ADA, WRONG))
        self.assert_locked()

    def test_while_locked_nothing_is_checked_or_counted(self):
        for _ in range(5):
            attempt(ADA, WRONG)
        with counting_hashes() as worked_out:
            self.assert_locked()
        self.assertEqual((len(worked_out), FailedSignIn.objects.count()), (0, 5))

    def test_the_right_password_alone_does_not_clear_the_count(self):
        for _ in range(4):
            attempt(ADA, WRONG)
        self.assertEqual(attempt(ADA, RIGHT), self.ada)  # the sign-in isn't finished yet
        self.assertIsNone(attempt(ADA, WRONG))
        self.assert_locked()

    def test_a_hash_is_worked_out_whether_or_not_the_account_exists(self):
        make_person("")  # has no email, so no email can reach it
        for email in (ADA, "nobody@example.org", ""):
            with self.subTest(email), counting_hashes() as worked_out:
                self.assertIsNone(attempt(email, WRONG if email else RIGHT))
            self.assertEqual(len(worked_out), 1)

    def test_a_deleted_account_is_as_good_as_unknown(self):
        save(Delete(self.ada), by=SYSTEM)
        with counting_hashes() as worked_out:
            self.assertIsNone(attempt(ADA, RIGHT))
        self.assertEqual(len(worked_out), 1)

    def test_an_account_with_no_password_cannot_be_signed_in_to(self):
        save(Purge(self.ada, ("password",)), by=SYSTEM)
        for password in (RIGHT, ""):
            with self.subTest(password), counting_hashes() as worked_out:
                self.assertIsNone(attempt(ADA, password))
            self.assertEqual(len(worked_out), 1)


class StandardFormTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def test_accents_typed_in_different_ways_match(self):
        self.assertEqual(tidy_password("cafe\u0301"), "caf\u00e9")
        set_password(self.ada, "cafe\u0301 by the sea", by=SYSTEM)
        self.assertEqual(attempt(ADA, "caf\u00e9 by the sea"), self.ada)
        self.assertEqual(attempt(ADA, "cafe\u0301 by the sea"), self.ada)

    def test_nothing_else_is_changed(self):
        self.assertEqual(tidy_password("  Two Spaces  "), "  Two Spaces  ")

    def test_200_characters_are_the_most(self):
        longest = "e\u0301" * 200  # 400 as typed, 200 in the standard form
        self.assertEqual(len(tidy_password(longest)), 200)
        for too_long in ("x" * 201, "\ufdfa" * 20, "x" * 10_000):
            with self.subTest(len(too_long)), self.assertRaises(ValueError) as raised:
                tidy_password(too_long)
            self.assertNotIn(too_long[:5], str(raised.exception))

    def test_a_longer_one_is_a_wrong_try_and_is_never_hashed(self):
        with counting_hashes() as worked_out:
            self.assertIsNone(attempt(ADA, "x" * 201))
        self.assertEqual((len(worked_out), FailedSignIn.objects.count()), (0, 1))


class SetPasswordTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def stored(self):
        return Person.objects.values_list("password", "must_change_password").get(pk=self.ada.pk)

    def test_changes_the_password_in_the_name_of_whoever_did_it(self):
        staff = Actor(make_person("bea@example.org").pk)
        set_password(self.ada, "a brand new password", by=staff, must_change=True)
        self.assertEqual(self.stored(), (self.ada.password, True))
        self.assertTrue(self.ada.check_password("a brand new password"))
        line = Change.objects.filter(record_id=self.ada.pk, part="password").last()
        self.assertEqual((line.actor_id, line.before, line.after), (staff.person_id, None, None))
        set_password(self.ada, "and yet another one", by=Actor(self.ada.pk))
        self.assertEqual(self.stored()[1], False)

    def test_an_empty_or_over_long_password_is_refused(self):
        before = self.stored()
        for bad in ("", "x" * 201):
            with self.subTest(len(bad)), self.assertRaises(ValueError):
                set_password(self.ada, bad, by=SYSTEM)
        self.assertEqual(self.stored(), before)

    def test_it_does_not_pretend_when_a_later_change_is_stored(self):
        ahead = timezone.now() + datetime.timedelta(seconds=20)  # such as a fast laptop clock
        save(Update(self.ada, {"password": "as made later"}), by=SYSTEM, made_at=ahead)
        with self.assertRaises(Refusal) as raised:
            set_password(self.ada, "a brand new password", by=SYSTEM, must_change=True)
        self.assertNotIn("brand new", str(raised.exception))
        self.assertEqual(self.stored(), ("as made later", False))  # all of it, or none


class HashUpgradeTests(BunnyTestCase):
    def setUp(self):
        with weaker:
            self.ada = make_person(ADA)

    def stored(self):
        return Person.objects.get(pk=self.ada.pk).password

    @ours
    def test_stronger_hash_settings_upgrade_through_save(self):
        self.assertIn("m=8,t=1,p=1", self.stored())
        person = attempt(ADA, RIGHT)  # Django's own way of upgrading would raise UseSave
        self.assertIn("m=102400,t=2,p=8", self.stored())
        self.assertEqual(person.password, self.stored())
        line = Change.objects.filter(record_id=self.ada.pk, part="password").last()
        self.assertEqual((line.op, line.actor_id), ("update", self.ada.pk))
        self.assertEqual((line.before, line.after), (None, None))

    @ours
    def test_a_wrong_password_upgrades_nothing(self):
        before = self.stored()
        self.assertIsNone(attempt(ADA, WRONG))
        self.assertEqual(self.stored(), before)

    @ours
    def test_an_upgrade_never_undoes_a_password_changed_meanwhile(self):
        read_earlier = Person.objects.get(pk=self.ada.pk)
        set_password(self.ada, "a brand new password", by=SYSTEM)
        newest = self.stored()
        self.assertTrue(read_earlier.check_password(RIGHT))
        self.assertEqual(self.stored(), newest)

    @ours
    def test_the_async_check_upgrades_the_same_way(self):
        self.assertTrue(async_to_sync(self.ada.acheck_password)(RIGHT))
        self.assertIn("m=102400,t=2,p=8", self.stored())


class AtTheSameMomentTests(BunnyTransactionTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def test_many_tries_at_once_get_no_more_than_five_checks(self):
        tries = 20
        ready, results = threading.Barrier(tries), []

        def one():
            try:
                ready.wait(timeout=30)
                results.append(attempt(ADA, WRONG))
            except Exception as error:
                results.append(type(error))
            finally:
                connection.close()

        is_locked = failures.is_locked

        def look_slowly(email, ip):
            found = is_locked(email, ip)
            time.sleep(0.02)  # so looking and counting done apart would be caught out
            return found

        with (
            mock.patch.object(failures, "is_locked", look_slowly),
            counting_hashes(during=lambda: time.sleep(0.2)) as worked_out,
        ):
            threads = [threading.Thread(target=one) for _ in range(tries)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        self.assertEqual(len(worked_out), 5)
        self.assertCountEqual(results, [None] * 5 + [Locked] * 15)

    def test_others_can_write_while_a_hash_is_being_worked_out(self):
        could_write, threads = [], []

        def write_from_elsewhere():
            done = threading.Event()

            def write():
                try:
                    failures.note("someone@example.org", "192.0.2.99")
                    done.set()
                finally:
                    connection.close()

            threads.append(threading.Thread(target=write))
            threads[-1].start()
            could_write.append(done.wait(timeout=5))

        with counting_hashes(during=write_from_elsewhere) as worked_out:
            attempt(ADA, WRONG)
            attempt("nobody@example.org", WRONG)
            attempt(ADA, RIGHT)
            set_password(self.ada, "a brand new password", by=SYSTEM)
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(could_write, [True] * len(worked_out))
        self.assertEqual(len(worked_out), 4)

    @ours
    def test_nor_is_it_locked_while_a_hash_is_upgraded(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
        locked_at = []

        def note_the_lock():
            locked_at.append(connection.in_atomic_block)

        real = Argon2PasswordHasher.encode

        def encode(hasher, password, salt):
            note_the_lock()
            return real(hasher, password, salt)

        with mock.patch.object(Argon2PasswordHasher, "encode", encode):
            attempt(ADA, RIGHT)
        self.assertEqual(locked_at, [False])
