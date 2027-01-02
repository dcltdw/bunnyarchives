"""A file that is being sent is held once, however many are being sent it."""

import gc
import logging
import threading
from unittest import mock

from django.http import HttpResponse

from core.testing import BunnyTransactionTestCase
from files import held, store

DATA = b"x" * 1000


class HeldTests(BunnyTransactionTestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(held, "_held", {}))
        self.file = store.keep(DATA)
        self.other = store.keep(DATA)

    def test_it_is_read_once_for_all_who_are_being_sent_it(self):
        with mock.patch.object(store, "read", wraps=store.read) as read:
            first, second = HttpResponse(), HttpResponse()
            data = held.hold(self.file, first)
            self.assertIs(held.hold(self.file, second), data)
        self.assertEqual(data, DATA)
        read.assert_called_once_with(self.file)
        self.assertEqual(held.held_bytes(), 1000)

    def test_it_is_let_go_when_the_last_of_them_is_done(self):
        first, second = HttpResponse(), HttpResponse()
        held.hold(self.file, first)
        held.hold(self.file, second)
        held.let_go(first)
        held.let_go(first)  # twice is once
        self.assertEqual(held.held_bytes(), 1000)
        held.let_go(second)
        self.assertEqual(held.held_bytes(), 0)

    def test_one_that_is_dropped_without_being_sent_lets_go_too(self):
        held.hold(self.file, HttpResponse())
        gc.collect()
        self.assertEqual(held.held_bytes(), 0)

    def test_no_more_than_so_much_is_held(self):
        first, second = HttpResponse(), HttpResponse()
        with mock.patch.object(held, "MOST_HELD", 1500):
            held.hold(self.file, first)
            with self.assertRaises(held.Busy):
                held.hold(self.other, second)
            # One that is held already takes no more room.
            held.hold(self.file, second)
            held.let_go(first)
            held.let_go(second)
            held.hold(self.other, HttpResponse())

    def test_one_that_cannot_be_read_takes_no_room(self):
        owner = HttpResponse()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        with self.assertRaises(store.Missing):
            held.hold(store.uuid.uuid4(), owner)
        self.assertEqual(held.held_bytes(), 0)

    def test_many_at_once_read_it_once(self):
        answers, owners = [], [HttpResponse() for _ in range(8)]
        real = store.read

        def slow(file_id):
            threading.Event().wait(0.05)
            return real(file_id)

        def ask(owner):
            answers.append(held.hold(self.file, owner))

        with mock.patch.object(store, "read", side_effect=slow) as read:
            threads = [threading.Thread(target=ask, args=[owner]) for owner in owners]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
        self.assertEqual(len(answers), 8)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len({id(each) for each in answers}), 1)
