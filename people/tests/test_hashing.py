"""Every password hash goes through one function for its form and one limit on how many at once."""

import threading
import time
from unittest import mock

from django.contrib.auth.hashers import MD5PasswordHasher
from django.core.management import call_command
from django.db import connection
from django.test import Client, override_settings

from core.save import SYSTEM, Create, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people import hashing
from people.models import FailedSignIn, Person
from people.sign_in import set_password
from people.tests.helpers import RIGHT, WRONG, counting_hashes, every_turn_taken, make_person
from people.tests.test_passwords import attempt

ADA = "ada@example.org"
DECOMPOSED, COMPOSED = "cafe\u0301 by the sea", "caf\u00e9 by the sea"


class HashPasswordTests(BunnyTestCase):
    def test_hashes_the_standard_form(self):
        person = make_person(ADA)
        person.password = hashing.hash_password(DECOMPOSED)
        self.assertTrue(person.check_password(COMPOSED))

    def test_an_empty_or_over_long_password_is_refused(self):
        for bad in ("", None, "x" * 201):
            with self.subTest(bad and len(bad)), self.assertRaises(ValueError):
                hashing.hash_password(bad)

    def test_djangos_own_set_password_takes_the_same_form(self):
        person = Person(email=ADA)
        person.set_password(DECOMPOSED)
        save(Create(person), by=SYSTEM)
        self.assertEqual(attempt(ADA, COMPOSED), person)
        self.assertEqual(attempt(ADA, DECOMPOSED), person)

    def test_and_has_the_same_limits(self):
        person = Person(email=ADA)
        for bad in ("", "x" * 201):
            with self.subTest(len(bad)), self.assertRaises(ValueError):
                person.set_password(bad)
        self.assertEqual(person.password, "")

    def test_check_password_takes_the_password_as_typed(self):
        person = make_person(ADA)
        person.set_password(COMPOSED)
        self.assertTrue(person.check_password(DECOMPOSED))
        with counting_hashes() as worked_out:
            self.assertFalse(person.check_password("x" * 201))
        self.assertEqual(len(worked_out), 0)

    @override_settings(DEBUG=True)
    def test_dev_person_hashes_the_same_way(self):
        with mock.patch(
            "people.management.commands.dev_person.hash_password", wraps=hashing.hash_password
        ) as hash_password:
            call_command("dev_person", ADA, stdout=mock.Mock())
        hash_password.assert_called_once()


class EveryHashTakesATurnTests(BunnyTestCase):
    def setUp(self):
        self.ada = make_person(ADA)

    def assert_busy(self, work):
        with every_turn_taken(), counting_hashes() as worked_out:
            with self.assertRaises(hashing.Busy) as raised:
                work()
        self.assertEqual(len(worked_out), 0)
        return str(raised.exception)

    def test_the_limit(self):
        self.assertEqual((hashing.HASHES_AT_ONCE, hashing.WAIT_SECONDS), (4, 5))

    def test_nothing_is_hashed_without_a_turn(self):
        nobody = Person(email="nobody@example.org")
        for name, work in {
            "a wrong password": lambda: attempt(ADA, WRONG),
            "the right one": lambda: attempt(ADA, RIGHT),
            "an unknown email": lambda: attempt("nobody@example.org", WRONG),
            "check_password": lambda: self.ada.check_password(RIGHT),
            "hash_password": lambda: hashing.hash_password(RIGHT),
            "Person.set_password": lambda: nobody.set_password(RIGHT),
            "set_password": lambda: set_password(self.ada, "a brand new password", by=SYSTEM),
        }.items():
            with self.subTest(name):
                self.assert_busy(work)

    @override_settings(DEBUG=True)
    def test_not_even_by_dev_person(self):
        self.assert_busy(lambda: call_command("dev_person", "bea@example.org"))

    def test_a_busy_try_does_not_count(self):
        for email in (ADA, "nobody@example.org"):
            for _ in range(6):
                self.assert_busy(lambda: attempt(email, WRONG))
        self.assertFalse(FailedSignIn.objects.exists())

    def test_a_turn_is_given_back_after_an_error(self):
        for _ in range(hashing.HASHES_AT_ONCE + 1):
            with self.assertRaises(RuntimeError), hashing.turn():
                raise RuntimeError
        with every_turn_taken():
            pass

    def test_the_busy_message_says_to_try_again(self):
        self.assertIn("try again", self.assert_busy(lambda: hashing.hash_password(RIGHT)))


class ManyAtOnceTests(BunnyTransactionTestCase):
    def test_no_more_than_the_limit_are_worked_out_at_once(self):
        make_person(ADA)
        counting, running, most, answers = threading.Lock(), [0], [0], []
        real = MD5PasswordHasher.encode

        def encode(hasher, password, salt):
            with counting:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.2)
            try:
                return real(hasher, password, salt)
            finally:
                with counting:
                    running[0] -= 1

        # A few for an account that exists, which mustn't lock, and the rest each for a new one.
        emails = [ADA] * 4 + [f"nobody{number}@example.org" for number in range(16)]
        ready = threading.Barrier(len(emails))

        def one(email):
            try:
                ready.wait(timeout=30)
                response = Client().post("/sign-in/", {"email": email, "password": WRONG})
                answers.append(response.status_code)
            except Exception as error:
                answers.append(type(error))
            finally:
                connection.close()

        with mock.patch.object(MD5PasswordHasher, "encode", encode):
            threads = [threading.Thread(target=one, args=(email,)) for email in emails]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        self.assertEqual(most[0], 4)
        self.assertEqual(answers, [200] * len(emails))
