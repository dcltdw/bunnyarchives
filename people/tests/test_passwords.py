"""Checking and changing passwords. The pages are tested in test_sign_in.py."""

import datetime
import threading
import time
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth.hashers import Argon2PasswordHasher, MD5PasswordHasher
from django.db import OperationalError, connection
from django.test import Client, RequestFactory
from django.utils import timezone

from core.models import Change
from core.save import SYSTEM, Actor, Delete, Purge, Refusal, Update, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import failures
from people.hashing import Busy
from people.models import FailedSignIn, Person, tidy_email
from people.sign_in import Locked, set_password, tidy_password, try_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    counting_hashes,
    make_person,
    ours,
    weaker,
)

ADA = "ada@example.org"


def attempt(email, password, ip="192.0.2.1"):
    return try_password(RequestFactory().post("/sign-in/", REMOTE_ADDR=ip), email, password)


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


class ErrorDuringATryTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def test_an_unexpected_error_does_not_count_as_a_wrong_try(self):
        broken = mock.patch.object(MD5PasswordHasher, "verify", side_effect=RuntimeError("broke"))
        with broken:
            for _ in range(6):
                with self.assertRaisesMessage(RuntimeError, "broke"):
                    attempt(ADA, RIGHT)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertEqual(attempt(ADA, RIGHT), self.ada)

    def assert_signs_in_without_upgrading(self, failing):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
        before = Person.objects.get(pk=self.ada.pk).password
        with ours, failing, self.assertLogs("people", "WARNING") as logged:
            for _ in range(6):
                person = attempt(ADA, RIGHT)
                self.assertEqual(person, self.ada)
                self.assertEqual(person.password, before)  # as the database still has it
        self.assertEqual(Person.objects.get(pk=self.ada.pk).password, before)
        self.assertFalse(FailedSignIn.objects.exists())
        self.assertNotIn(RIGHT, "".join(logged.output))
        self.assertNotIn(before, "".join(logged.output))
        return "".join(logged.output)

    def test_a_failed_upgrade_does_not_block_the_sign_in(self):
        error = OperationalError("database is locked")
        logged = self.assert_signs_in_without_upgrading(
            mock.patch("people.models.save", side_effect=error)
        )
        self.assertIn("OperationalError", logged)

    def test_nor_does_one_that_fails_after_the_new_hash_is_on_the_person(self):
        def save_then_fail(*ops, by):
            save(*ops, by=by)
            raise OperationalError("disk I/O error")

        self.assert_signs_in_without_upgrading(
            mock.patch("people.models.save", side_effect=save_then_fail)
        )

    def test_nor_does_an_upgrade_that_gets_no_turn(self):
        self.assert_signs_in_without_upgrading(
            mock.patch("people.models.hash_password", side_effect=Busy())
        )


class LongEmailTests(BunnyTestCase):
    def test_one_longer_than_any_account_has_matches_nothing(self):
        make_person(ADA)
        with mock.patch("people.sign_in.tidy_email", wraps=tidy_email) as tidied:
            with counting_hashes() as worked_out:
                self.assertIsNone(attempt(ADA + " " * 300, RIGHT))
        for call in tidied.call_args_list:  # it isn't even tidied
            self.assertLessEqual(len(call.args[0]), 254)
        self.assertEqual((len(worked_out), FailedSignIn.objects.count()), (1, 1))

    def test_they_lock_like_any_other_wrong_email(self):
        for _ in range(5):
            self.assertIsNone(attempt("x" * 400_000, WRONG))
        with self.assertRaises(Locked):
            attempt("y" * 255, WRONG)

    def test_the_longest_an_account_can_have_still_signs_in(self):
        longest = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 57, "org"])
        self.assertEqual(len(longest), 254)
        person = make_person(longest)
        self.assertEqual(attempt(longest, RIGHT), person)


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
        self.assertEqual((self.ada.password, self.ada.must_change_password), self.stored())

    def test_after_a_refusal_the_person_is_as_the_database_has_them(self):
        ahead = timezone.now() + datetime.timedelta(seconds=20)
        # Only this part is newer, so the password itself is written and then undone.
        save(Update(self.ada, {"must_change_password": True}), by=SYSTEM, made_at=ahead)
        before = self.stored()
        with self.assertRaises(Refusal):
            set_password(self.ada, "a brand new password", by=SYSTEM)
        self.assertEqual(self.stored(), before)
        self.assertEqual((self.ada.password, self.ada.must_change_password), before)


    def test_given_a_verified_hash_it_changes_only_that_one(self):
        verified = self.ada.password
        meanwhile = Person.objects.get(pk=self.ada.pk)
        set_password(meanwhile, "set by someone else", by=SYSTEM, must_change=True)
        before = self.stored()
        with self.assertRaisesMessage(Refusal, "changed elsewhere in the meantime"):
            set_password(self.ada, "a brand new password", by=SYSTEM, verified_hash=verified)
        self.assertEqual(self.stored(), before)
        self.assertEqual((self.ada.password, self.ada.must_change_password), before)
        set_password(self.ada, "a brand new password", by=SYSTEM, verified_hash=before[0])
        self.assertTrue(Person.objects.get(pk=self.ada.pk).check_password("a brand new password"))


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


def post(email, password):
    """A whole request to the sign-in page, from a browser of its own."""
    return Client().post("/sign-in/", {"email": email, "password": password})


class AtTheSameMomentTests(BunnyTransactionTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def test_many_requests_at_once_get_no_more_than_five_checks(self):
        tries = 20
        ready, answers = threading.Barrier(tries), []

        def one():
            try:
                ready.wait(timeout=30)
                response = post(ADA, WRONG)
                answers.append((response.status_code, b"15 minutes" in response.content))
            except Exception as error:
                answers.append(type(error))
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
        self.assertCountEqual(answers, [(200, False)] * 5 + [(200, True)] * 15)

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
            post(ADA, WRONG)
            post("nobody@example.org", WRONG)
            self.assertEqual(post(ADA, RIGHT).status_code, 302)
            set_password(self.ada, "a brand new password", by=SYSTEM)
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(could_write, [True] * len(worked_out))
        self.assertEqual(len(worked_out), 4)

    def test_nothing_can_write_between_the_look_at_the_hash_and_the_change(self):
        written, others, got_in = threading.Event(), [], []

        def write():
            try:
                failures.note("someone@example.org", "192.0.2.99")
                written.set()
            finally:
                connection.close()

        def let_another_try_to_write_after_the_look(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if not others and sql.startswith("SELECT") and "people_person" in sql:
                others.append(threading.Thread(target=write))
                others[0].start()
                got_in.append(written.wait(timeout=0.5))  # time enough, if it is let in
            return result

        def save_noting_whether_it_got_in(*ops, by):
            got_in.append(written.is_set())
            return save(*ops, by=by)

        with (
            connection.execute_wrapper(let_another_try_to_write_after_the_look),
            mock.patch("people.sign_in.save", side_effect=save_noting_whether_it_got_in),
        ):
            set_password(
                self.ada, "a brand new password", by=SYSTEM, verified_hash=self.ada.password
            )
        others[0].join(timeout=60)
        self.assertEqual(got_in, [False, False])  # it had to wait, up to the change
        self.assertTrue(written.is_set())  # and then got its turn

    @ours
    def test_nor_is_it_locked_while_a_hash_is_upgraded(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
        in_a_transaction = []
        real = Argon2PasswordHasher.encode

        def encode(hasher, password, salt):
            in_a_transaction.append(connection.in_atomic_block)
            return real(hasher, password, salt)

        with mock.patch.object(Argon2PasswordHasher, "encode", encode):
            self.assertEqual(post(ADA, RIGHT).status_code, 302)
        self.assertEqual(in_a_transaction, [False])  # one hash: the upgraded one
