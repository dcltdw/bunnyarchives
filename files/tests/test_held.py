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

class WaitingTests(BunnyTransactionTestCase):
    """Reading a file holds up only those who want that file."""

    def setUp(self):
        self.enterContext(mock.patch.object(held, "_held", {}))
        self.file = store.keep(DATA)
        self.other = store.keep(DATA)
        self.reading, self.go = threading.Event(), threading.Event()
        self.addCleanup(self.go.set)
        self.reads, self.answers, self.failed = [], [], []

    def slow(self, first_fails=False):
        """store.read, which for self.file waits until it is told to go on."""
        real = store.read

        def read(file_id):
            if file_id == self.file:
                self.reads.append(file_id)
                self.reading.set()
                self.go.wait(20)
                if first_fails and len(self.reads) == 1:
                    raise store.Missing
            return real(file_id)

        return mock.patch.object(store, "read", side_effect=read)

    def in_a_thread(self, file_id):
        """Start asking for a file, and give back the thread that does."""

        def ask():
            answer = HttpResponse()
            try:
                self.answers.append((answer, held.hold(file_id, answer)))
            except store.Missing:
                self.failed.append(answer)

        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        return thread

    def test_one_in_memory_is_not_held_up_by_the_reading_of_another(self):
        held.hold(self.other, kept := HttpResponse())
        with self.slow():
            reader = self.in_a_thread(self.file)
            self.assertTrue(self.reading.wait(10))
            second = self.in_a_thread(self.other)
            second.join(5)
            waited = second.is_alive()
            held.let_go(kept)
            self.go.set()
            reader.join(10)
            second.join(10)
        self.assertFalse(waited, "it waited for another file to be read")

    def test_a_second_who_asks_while_it_is_read_waits_and_shares_it(self):
        with self.slow():
            readers = [self.in_a_thread(self.file)]
            self.assertTrue(self.reading.wait(10))
            readers.append(self.in_a_thread(self.file))
            readers[1].join(0.2)
            self.assertTrue(readers[1].is_alive())
            # Its room is taken from the start of the reading.
            self.assertEqual(held.held_bytes(), 1000)
            self.go.set()
            for reader in readers:
                reader.join(10)
        self.assertEqual(len(self.reads), 1)
        self.assertIs(self.answers[0][1], self.answers[1][1])

    def test_when_the_reading_fails_the_one_waiting_asks_again(self):
        with self.slow(first_fails=True):
            readers = [self.in_a_thread(self.file)]
            self.assertTrue(self.reading.wait(10))
            readers.append(self.in_a_thread(self.file))
            readers[1].join(0.2)
            self.go.set()
            for reader in readers:
                reader.join(10)
        self.assertEqual((len(self.reads), len(self.failed)), (2, 1))
        self.assertEqual([data for _, data in self.answers], [DATA])
        held.let_go(self.answers[0][0])
        self.assertEqual(held.held_bytes(), 0)
