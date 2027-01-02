"""Checking and changing passwords. The pages are tested in test_sign_in.py and test_password.py."""

import datetime
import re
import sys
import threading
import time
from io import StringIO
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth.hashers import Argon2PasswordHasher, MD5PasswordHasher
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.core.signals import got_request_exception
from django.db import OperationalError, connection
from django.test import Client, RequestFactory
from django.utils import timezone
from django.utils.html import escape
from django.views.debug import ExceptionReporter
from zxcvbn import matching

from core import ops
from core.models import Change
from core.save import SYSTEM, Actor, Delete, Purge, Refusal, Update, save
from core.records import UseSave
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import failures, strength
from people.forms import check_new_password
from people.hashing import Busy
from people.models import FailedSignIn, Person, tidy_email
from people.sign_in import Locked, set_password, tidy_password, try_password
from people.temporary import make_temporary_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    counting_hashes,
    make_person,
    open_sign_up,
    ours,
    weaker,
)

ADA = "ada@example.org"

# A made-up person, whose name and email have nothing in common.
NAME, EMAIL = "Quenby Zorblatt", "night.owl@example.org"
# Each is strong enough for somebody else.
BUILT_FROM_THEM = ("zorblatt-quenby-2027", "nightowl8352!!", "Qu3nby-Z0rbl4tt-2027")
# 72 characters, and hard to guess.
LONGEST = "ferns quarry lantern mosaic thimble orchard pelican gravel saffron duvet"

TOO_EASY = (
    "This password is too easy to guess. A few words that don't usually go together work well."
)
WITHOUT_YOU = "Without your name and email address in it, this password is too easy to guess."
TOO_LONG = "A password can be 72 characters at the most."
HELP = "12 to 72 characters. Ones that are easy to guess are refused."
# Everything that may be said of a new password: none of it is made from the password.
MESSAGES = {
    TOO_EASY,
    WITHOUT_YOU,
    TOO_LONG,
    "This password is too short. It must contain at least 12 characters.",
    "This password is too common.",
    "The password is too similar to the name.",
    "The password is too similar to the email.",
}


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

    def test_it_takes_effect_over_a_change_dated_days_ahead(self):
        with at(timezone.now() + datetime.timedelta(days=3)):  # as when the clock was wrong
            save(Update(self.ada, {"password": "as made then"}), by=SYSTEM)
        set_password(self.ada, "a brand new password", by=SYSTEM, must_change=True)
        self.assertEqual(self.stored(), (self.ada.password, True))
        self.assertTrue(self.ada.check_password("a brand new password"))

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


def them() -> Person:
    return Person(name=NAME, email=EMAIL)  # unsaved, as at sign-up


def reasons(password, person=None) -> list[str]:
    """Why this new password is refused, or nothing if it isn't."""
    try:
        check_new_password(password, person)
    except ValidationError as error:
        return error.messages
    return []


def refused_as_too_easy(password, person=None) -> bool:
    return bool({TOO_EASY, WITHOUT_YOU} & set(reasons(password, person)))


class NewPasswordTests(BunnyTestCase):
    def test_weak_ones_are_refused(self):
        weak = ("aaaaaaaaaaaa", "qwertyuiop123", "password12345", "abcabcabcabc")
        for password in (*weak, "bluedragon12"):  # the last is 2 of zxcvbn's 4, one short
            with self.subTest(password):
                self.assertIn(TOO_EASY, reasons(password))
        self.assertEqual(reasons("correct horse battery"), [])
        self.assertEqual(reasons("correct horse battery", them()), [])

    def test_one_built_from_their_name_or_email_is_refused(self):
        for password in BUILT_FROM_THEM:
            with self.subTest(password):
                self.assertEqual(reasons(password), [])
                self.assertIn(WITHOUT_YOU, reasons(password, them()))
        # Only name and email, however put together.
        self.assertIn(WITHOUT_YOU, reasons("QuenbyZorblatt", them()))
        # Their name among enough else is not what it is built from.
        self.assertEqual(reasons("quenby likes tall green ferns", them()), [])
        # Nor is "org" theirs: nothing of the end of the address is.
        self.assertIn(TOO_EASY, reasons("orgorgorgorg", them()))

    def test_names_typed_the_ordinary_ways_are_still_found(self):
        elsewhere = "night.owl@example.org"
        for name, email, password in (
            ("Zo\u00eb M\u00fcller", elsewhere, "zoe-muller-2027"),
            ("Zo\u00eb M\u00fcller", elsewhere, "ZoeMuller2027!"),
            ("Jos\u00e9 N\u00fa\u00f1ez", elsewhere, "josenunez2027!"),
            ("Zoe Muller", elsewhere, "Zo\u00eb-M\u00fcller-2027"),  # and the other way about
            # Letters that have no accent to take off: o and l with a stroke, and sharp s.
            ("S\u00f8ren \u0141ukasz Strau\u00df", elsewhere, "soren-lukasz-strauss"),
            ('Robyn "Quillon" Vexley', elsewhere, "Quillon-2027!!"),
            ("Robyn (Quillon) Vexley", elsewhere, "Quillon-2027!!"),
            ("Anne\u2011Quillfort Vex", elsewhere, "Quillfort-2027!"),
            ("Anne\u2013Quillfort Vex", elsewhere, "Quillfort-2027!"),
            # Names too short to take out one at a time.
            ("Bo Xu", "bo.xu@example.org", "BoXu-2027-BoXu"),
            ("Bo Xu", elsewhere, "boxuboxu2027!"),
            ("Bo Xu", elsewhere, "bo.xu bo-xu bo_xu"),
            ("Somebody Else", "bo.xu@example.org", "boxuboxu2027!"),
        ):
            with self.subTest(name=name, password=password):
                self.assertIn(WITHOUT_YOU, reasons(password, Person(name=name, email=email)))

    def test_a_year_or_the_sites_name_does_not_make_a_weak_one_strong(self):
        for password in (
            "Password2027!!",
            "Summer2027!!",
            "Qwerty2027!!",
            "Dragon2027!!",
            "bunnyarchives1",
            "BunnyArchives2027",
        ):
            with self.subTest(password):
                # Not the message about their name: nothing of theirs is in these.
                self.assertEqual(reasons(password), [TOO_EASY])
                self.assertEqual(reasons(password, them()), [TOO_EASY])
        self.assertEqual(reasons("thimble orchard pelican 2027", them()), [])
        # Nor with the name, which is one word here, written apart.
        for password in ("bunny-archives-2027", "Bunny Archives!", "b.u.n.n.y archives"):
            with self.subTest(password):
                self.assertEqual(reasons(password), [TOO_EASY])

    def test_the_sites_name_is_the_one_that_is_set(self):
        ops.change("site-name", "Tales of the Vale", by=SYSTEM)
        for password in ("TalesOfTheVale1", "tales-of-the-vale-2027", "Tales of the Vale!"):
            with self.subTest(password):
                self.assertEqual(reasons(password), [TOO_EASY])

    def test_a_short_ending_of_an_address_is_not_theirs_either(self):
        # As "org" isn't: nor the "com" before "au".
        person = Person(name="Somebody Else", email="ada@example.com.au")
        self.assertEqual(reasons("comcomcomcom", person), [TOO_EASY])
        # But a short name before a single ending is a word like any other.
        person = Person(name="Somebody Else", email="ada@vex.example")
        self.assertEqual(reasons("vexvexvexvex", person), [WITHOUT_YOU])

    def test_letters_that_grow_when_made_plain_do_not_break_the_check(self):
        # 72 characters, more than zxcvbn takes once each sharp s is two and the year is gone.
        password = ("stra\u00dfe gr\u00fc\u00dfe fu\u00df wei\u00df " * 4)[:68] + "2027"
        self.assertEqual(len(password), 72)
        self.assertNotIn(TOO_LONG, reasons(password, them()))

    def test_with_nothing_taken_out_it_is_judged_as_typed(self):
        # Accents and all: in some scripts the marks are much of what was typed.
        password = "cr\u00e8me br\u00fbl\u00e9e mosaic thimble"
        with mock.patch.object(matching, "omnimatch", wraps=matching.omnimatch) as judged:
            self.assertEqual(reasons(password, them()), [])
        self.assertEqual(judged.call_args_list[0].args[0], password)

    def test_one_too_like_their_name_or_email_is_refused(self):
        # Letters swapped round, which no list of words finds.
        for password, like in (("Qeunby Zorbaltt", "name"), ("nigth.wol@example.org", "email")):
            with self.subTest(like):
                message = f"The password is too similar to the {like}."
                self.assertIn(message, reasons(password, them()))

    def test_a_long_name_does_not_rule_out_ordinary_words(self):
        # Django's check counts only which letters two texts share, and a long name has most.
        person = Person(name="Christopher Alexander Montgomery", email=ADA)
        self.assertEqual(reasons("thimble orchard pelican saffron mirror", person), [])

    def test_a_name_with_accents_typed_another_way_is_still_found(self):
        person = Person(name="Zoe\u0308 Quillfeather", email=ADA)
        self.assertIn(WITHOUT_YOU, reasons("Zo\u00eb-2027-Zo\u00eb!", person))

    def test_72_characters_is_the_most(self):
        self.assertEqual(len(LONGEST), 72)
        with mock.patch.object(matching, "omnimatch", wraps=matching.omnimatch) as guessed:
            self.assertEqual(reasons(LONGEST), [])
            self.assertTrue(guessed.called)
            guessed.reset_mock()
            # Counted as it is stored: the last one is 72 as typed and 73 then.
            for password in (LONGEST + "x", "x" * 201, "x" * 10_000, LONGEST[:71] + "\ufb01"):
                with self.subTest(len(password)):
                    self.assertEqual(reasons(password, them()), [TOO_LONG])
            self.assertFalse(guessed.called)
        # And the other way: 144 as typed, and 72 as stored.
        self.assertNotIn(TOO_LONG, reasons("e\u0301" * 72))

    def test_temporary_passwords_always_pass(self):
        for _ in range(200):
            password = make_temporary_password()
            self.assertEqual(reasons(password, them()), [], password)

    def test_no_message_quotes_the_password(self):
        weak = ("aaaaaaaaaaaa", "abcabcabcabc", "abcdefghijkl", "asdfghjkl;'", "qwerty123456")
        for password in (*weak, *BUILT_FROM_THEM, "Qeunby Zorbaltt", LONGEST + "x"):
            with self.subTest(password):
                said = reasons(password, them())
                self.assertTrue(said)
                self.assertLessEqual(set(said), MESSAGES)


class GuessingTests(BunnyTestCase):
    def test_it_cannot_be_made_to_take_long(self):
        # Every look-alike zxcvbn knows. It would try 736 ways of reading these, and take
        # seconds over each: this counts them, as a time would differ between machines.
        worst = ("4@8({[<369!1|70$5+%2" * 4)[:72]
        # It is asked again about a part that is repeated, so the count is for each time.
        with (
            mock.patch.object(matching, "omnimatch", wraps=matching.omnimatch) as asked,
            mock.patch.object(matching, "translate", wraps=matching.translate) as readings,
        ):
            reasons(worst)
        self.assertGreater(readings.call_count, 0)
        self.assertLessEqual(readings.call_count, 16 * asked.call_count)
        self.assertLess(asked.call_count, 10)

    def test_nor_can_a_name_that_grows_when_written_plainly(self):
        # Each of these letters is written as up to 18, and making a pattern takes time too.
        for letter in ("\u00df", "\ufdfa"):
            with self.subTest(letter):
                person = Person(name=letter * 200, email=f"{letter * 60}@{letter * 60}.example.org")
                with mock.patch.object(strength.re, "sub", wraps=re.sub) as looked_for:
                    reasons("thimble orchard pelican", person)
                longest = max(len(call.args[0]) for call in looked_for.call_args_list)
                self.assertLess(longest, 3_000)

    def test_a_long_name_is_still_taken_out(self):
        person = Person(name="Bartholomew-Maximilian " * 3, email="night.owl@example.org")
        self.assertEqual(reasons("maximilian-2027!", person), [strength.WITHOUT_YOU])

    def test_nothing_between_words_can_be_read_as_a_letter(self):
        # Else a name of many short words could take for ever to look for.
        for letter, look_alikes in matching.L33T_TABLE.items():
            for character in (letter, *look_alikes):
                with self.subTest(character):
                    self.assertIsNone(re.fullmatch(strength.BETWEEN_LETTERS, character))


class TwoAtOnceTests(BunnyTransactionTestCase):
    def test_each_goes_by_its_own_words(self):
        # zxcvbn keeps the words it is given where every call in the process sees them.
        first_in, second_done, seen = threading.Event(), threading.Event(), []
        real = matching.omnimatch

        def wait_for_the_second(password, words=matching.RANKED_DICTIONARIES):
            if threading.current_thread() is first and not first_in.is_set():
                first_in.set()
                second_done.wait(timeout=0.5)  # it comes only if it isn't made to wait
                seen.append(list(words["user_inputs"]))
            return real(password, words)

        def check_the_first():
            try:
                reasons("a made up passphrase", them())
            finally:
                connection.close()

        first = threading.Thread(target=check_the_first)
        with mock.patch.object(matching, "omnimatch", wait_for_the_second):
            first.start()
            self.assertTrue(first_in.wait(timeout=30))
            reasons("a made up passphrase", Person(name="Somebody Else", email="else@example.org"))
            second_done.set()
            first.join(timeout=30)
        self.assertEqual(seen, [[NAME.lower(), EMAIL]])


class NewPasswordPageTests(BunnyTestCase):
    """Every page where someone chooses a password of their own."""

    def sign_up(self, password, client=None):
        data = {"name": NAME, "email": EMAIL, "password": password, "password_again": password}
        return (client or self.client_class()).post("/sign-up/", data)

    def change(self, client, current, new):
        data = {"current_password": current, "new_password": new, "new_password_again": new}
        return client.post("/change-password/", data)

    def signed_in(self, temporary=False):
        person = make_person(EMAIL, name=NAME)
        if temporary:
            set_password(person, RIGHT, by=SYSTEM, must_change=True)
        client = self.client_class()
        client.post("/sign-in/", {"email": EMAIL, "password": RIGHT})
        return person, client

    def assert_refused_with_nothing_sent_back(self, response, password):
        content = response.content.decode()
        self.assertTrue(
            escape(TOO_EASY) in content or escape(WITHOUT_YOU) in content, "no reason given"
        )
        self.assertNotIn(password, content)
        for box in response.context["form"]:
            if "password" in box.name:
                self.assertNotIn("value=", str(box))

    def test_signing_up(self):
        open_sign_up(self)
        for password in BUILT_FROM_THEM:
            with self.subTest(password), counting_hashes() as worked_out:
                response = self.sign_up(password)
                self.assert_refused_with_nothing_sent_back(response, password)
                self.assertContains(response, f'value="{NAME}"')
                self.assertContains(response, f'value="{EMAIL}"')
                self.assertContains(response, HELP)
            self.assertEqual(len(worked_out), 0)
        self.assertFalse(Person.all_objects.exists())

    def change_is_refused(self, temporary):
        person, client = self.signed_in(temporary)
        before = Person.objects.values_list("password", flat=True).get(pk=person.pk)
        for password in BUILT_FROM_THEM:
            with self.subTest(password):
                response = self.change(client, RIGHT, password)
                self.assert_refused_with_nothing_sent_back(response, password)
                self.assertContains(response, HELP)
        self.assertEqual(Person.objects.get(pk=person.pk).password, before)
        self.assertEqual(self.change(client, RIGHT, "a made up passphrase").status_code, 302)

    def test_changing_it(self):
        self.change_is_refused(temporary=False)

    def test_after_a_temporary_one(self):
        self.change_is_refused(temporary=True)

    def test_zxcvbn_is_given_their_name_and_email_when_changing_it(self):
        # There request.user stands in for the person.
        _, client = self.signed_in()
        with mock.patch.object(matching, "omnimatch", wraps=matching.omnimatch) as judged:
            self.change(client, RIGHT, "a made up passphrase")
        self.assertEqual(list(judged.call_args_list[0].args[1]["user_inputs"]), [NAME.lower(), EMAIL])

    def test_an_older_longer_password_still_signs_in(self):
        older = "an older, longer password " * 6
        older = older[:150]
        person = make_person(EMAIL, password=older, name=NAME)
        client = self.client_class()
        response = client.post("/sign-in/", {"email": EMAIL, "password": older})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.change(client, older, LONGEST).status_code, 302)
        self.assertTrue(Person.objects.get(pk=person.pk).check_password(LONGEST))

    def test_an_error_while_guessing_is_reported_without_the_password(self):
        open_sign_up(self)
        _, client = self.signed_in()
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        visitor = self.client_class(raise_request_exception=False)
        client.raise_request_exception = False
        secret = "a password to hide"
        for send in (
            lambda: self.change(client, RIGHT, secret),
            lambda: self.sign_up(secret, visitor),
        ):
            reports.clear()
            with (
                mock.patch.object(matching, "omnimatch", side_effect=RuntimeError("broke")),
                self.assertLogs("django.request", "ERROR"),
            ):
                send()
            self.assertEqual(len(reports), 1)
            self.assertIn("RuntimeError", reports[0])
            self.assertNotIn(secret, reports[0])

    def test_djangos_own_command_cannot_store_one(self):
        # It is the one other thing that asks for a password, and it isn't a way to set one.
        person = make_person(EMAIL, name=NAME)
        for password, error in (("nightowl2027!!", CommandError), (LONGEST, UseSave)):
            with (
                self.subTest(password),
                mock.patch("getpass.getpass", return_value=password),
                self.assertRaises(error),
            ):
                call_command("changepassword", EMAIL, stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Person.objects.get(pk=person.pk).password, person.password)
