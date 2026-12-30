"""Copies of the database, made while the site runs (operations.copy)."""

import os
import random
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import connection, transaction
from sqlcipher3 import dbapi2 as sqlcipher

from bunnyarchives.keys import get_key
from cipherdb import base as connector
from core.testing import BunnyTransactionTestCase
from operations import copy
from operations.copy import BadCopy, CopyFailed, check_copy, copy_database

ACCOUNTS = 200
OPENING = 1000  # in each account
MARKER = "penicillin-allergy-of-ada@example.org"

# Which files this process opens by name, while a test is watching. An audit hook can't be taken
# out again, so there is one for good, and it does nothing unless there is a list to fill.
_opened = None


def _audit(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        _opened.append(os.path.realpath(os.fsdecode(args[0])))


sys.addaudithook(_audit)


class CopyTestCase(BunnyTransactionTestCase):
    """Copies of the test database, which is a file like any other, with a table of our own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.target = self.folder / "copy.sqlite3"
        connection.ensure_connection()
        self.source = Path(connection.settings_dict["NAME"])
        self.sql("CREATE TABLE ledger (id integer PRIMARY KEY, amount integer, note text)")
        self.addCleanup(self.sql, "DROP TABLE ledger")
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO ledger VALUES (%s, %s, %s)",
                [(number, OPENING, MARKER + "." * 2000) for number in range(ACCOUNTS)],
            )

    def sql(self, statement, params=None):
        with connection.cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall()

    def other_connection(self, path=None):
        """A connection of its own, as another process would have."""
        other = connector.open_file(path or self.source, "database")
        other.isolation_level = None  # it says when a transaction starts and ends
        self.addCleanup(other.close)
        return other

    def total(self, path):
        opened = self.other_connection(path)
        try:
            return opened.execute("SELECT count(*), sum(amount) FROM ledger").fetchone()
        finally:
            opened.close()

    def files(self):
        return sorted(path.name for path in self.folder.iterdir())

    def umask(self, value):
        self.addCleanup(os.umask, os.umask(value))

    def assert_no_lock(self):
        other = self.other_connection()
        other.execute("PRAGMA busy_timeout = 0")
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")

    def around_the_copying(self, before=None, after=None):
        """Have `before` and `after` run just before and after the bytes are copied."""
        real = copy._copy_bytes

        def copying(pairs):
            if before:
                before(pairs)
            real(pairs)
            if after:
                after(pairs)

        return mock.patch.object(copy, "_copy_bytes", copying)


class CopyTests(CopyTestCase):
    def test_the_copy_has_what_the_database_has(self):
        copy_database(self.target)
        self.assertEqual(self.total(self.target), (ACCOUNTS, ACCOUNTS * OPENING))
        self.assertEqual(self.files(), ["copy.sqlite3"])  # nothing left beside it

    def test_a_copy_made_while_others_save_is_whole(self):
        # Something big after the rows that change, so that there is time, while it is being
        # copied, for a saved page to be moved and the -wal begun again: and writers that move
        # pages out of the -wal as often as they can.
        self.sql("CREATE TABLE filler (x blob)")
        self.addCleanup(self.sql, "DROP TABLE filler")
        self.sql("INSERT INTO filler VALUES (zeroblob(8000000))")
        stop = threading.Event()
        moves = [0, 0, 0]
        problems = []

        def move(number):
            randomly = random.Random(number)
            try:
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA wal_autocheckpoint = 4")
                while not stop.is_set():
                    one, other = randomly.sample(range(ACCOUNTS), 2)
                    amount = randomly.randrange(1, 100)
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute(
                            "UPDATE ledger SET amount = amount - %s, note = %s WHERE id = %s",
                            [amount, "-" * randomly.randrange(1000, 3000), one],
                        )
                        cursor.execute(
                            "UPDATE ledger SET amount = amount + %s WHERE id = %s", [amount, other]
                        )
                    moves[number] += 1
                    time.sleep(0.001)
            except Exception as problem:
                problems.append(problem)
            finally:
                connection.close()

        threads = [threading.Thread(target=move, args=(number,)) for number in range(3)]
        for thread in threads:
            thread.start()
        totals, before = [], 0
        try:
            while not all(moves) and not problems:
                time.sleep(0.01)
            before = sum(moves)
            for number in range(20):
                made = self.folder / f"copy-{number}.sqlite3"
                try:
                    copy_database(made)
                    totals.append(self.total(made))
                    made.unlink()
                except CopyFailed as failed:
                    totals.append(str(failed))
                time.sleep(0.02)
        finally:
            during = sum(moves) - before
            stop.set()
            for thread in threads:
                thread.join()
        self.assertEqual(problems, [])
        self.assertGreater(during, 20, "nothing was being saved, so this showed nothing")
        self.assertEqual(totals, [(ACCOUNTS, ACCOUNTS * OPENING)] * 20)

    def test_saving_is_held_off_while_the_bytes_are_copied(self):
        other = self.other_connection()
        other.execute("PRAGMA busy_timeout = 0")
        seen = []

        def try_to_save(pairs):
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                seen.append("saved")
            except sqlcipher.OperationalError as error:
                seen.append(str(error))

        with self.around_the_copying(before=try_to_save, after=try_to_save):
            copy_database(self.target)
        self.assertEqual(seen, ["database is locked"] * 2)
        self.assert_no_lock()

    def test_the_database_is_copied_first_and_its_wal_second(self):
        pairs = []
        with self.around_the_copying(before=pairs.extend):
            copy_database(self.target)
        sources = [str(source) for source, destination in pairs]
        self.assertEqual(sources, [str(self.source), f"{self.source}-wal"])
        (_, database), (_, wal) = pairs
        self.assertEqual(str(wal), f"{database}-wal")

    def test_this_process_never_opens_the_database_itself(self):
        # Closing a file drops every POSIX lock that the process holds on it, SQLite's
        # among them: https://sqlite.org/howtocorrupt.html section 2.2.
        global _opened
        _opened = []
        try:
            copy_database(self.target)
            with open(self.target, "rb"):  # the control: what this process opens is seen
                pass
            opened = _opened
        finally:
            _opened = None
        theirs = {os.path.realpath(f"{self.source}{ending}") for ending in ("", "-wal", "-shm")}
        self.assertEqual(theirs & set(opened), set())
        self.assertIn(os.path.realpath(self.target), opened)

    def test_the_process_that_copies_is_given_no_key_and_no_settings(self):
        real = subprocess.run
        calls = []

        def run(*args, **kwargs):
            calls.append((args, kwargs))
            return real(*args, **kwargs)

        with mock.patch.object(subprocess, "run", run):
            copy_database(self.target)
        ((args, kwargs),) = calls
        self.assertEqual(kwargs["env"], {})
        self.assertNotIn(get_key("database"), repr((args, kwargs)))
        self.assertNotIn("input", kwargs)
        command = args[0]
        self.assertEqual(command[0], sys.executable)
        # Isolated, and without site packages: it can't import this program, so it can't
        # fetch a key or open the database as one.
        self.assertIn("-I", command)
        self.assertIn("-S", command)

    def test_an_unchanged_database_copies_to_the_same_bytes(self):
        copy_database(self.target)
        first = self.target.read_bytes()
        copy_database(self.target)
        self.assertEqual(self.target.read_bytes(), first)
        # And when SQLite has meanwhile moved what was in the -wal into the database file.
        self.sql("PRAGMA wal_checkpoint(TRUNCATE)")
        copy_database(self.target)
        self.assertEqual(self.target.read_bytes(), first)

    def test_changes_still_in_the_wal_are_in_the_copy(self):
        self.sql("PRAGMA wal_checkpoint(TRUNCATE)")
        self.sql("PRAGMA wal_autocheckpoint = 0")
        self.addCleanup(self.sql, "PRAGMA wal_autocheckpoint = 1000")
        self.sql("UPDATE ledger SET amount = amount + 7 WHERE id = 1")
        # The database file alone doesn't have the change yet, so this shows something.
        alone = self.folder / "alone.sqlite3"
        subprocess.run(["cp", str(self.source), str(alone)], check=True)
        self.assertEqual(self.total(alone), (ACCOUNTS, ACCOUNTS * OPENING))
        alone.unlink()

        copy_database(self.target)
        self.assertEqual(self.total(self.target), (ACCOUNTS, ACCOUNTS * OPENING + 7))
        self.assertEqual(self.files(), ["copy.sqlite3"])

    def test_the_copy_is_encrypted_and_mode_0600(self):
        self.umask(0)
        modes = []

        def look(pairs):
            made = Path(pairs[0][1])
            modes.append(stat.S_IMODE(made.parent.stat().st_mode))
            modes.extend(
                stat.S_IMODE(Path(to).stat().st_mode) for _, to in pairs if Path(to).exists()
            )

        with self.around_the_copying(after=look):
            copy_database(self.target)
        self.assertEqual(modes, [0o700, 0o600, 0o600])  # before anything was checked
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)

        data = self.target.read_bytes()
        self.assertNotEqual(data[:16], b"SQLite format 3\x00")
        self.assertNotIn(MARKER.encode(), data)
        plain = sqlite3.connect(self.target)
        self.addCleanup(plain.close)
        with self.assertRaisesMessage(sqlite3.DatabaseError, "file is not a database"):
            plain.execute("SELECT count(*) FROM sqlite_master")

    def test_an_earlier_copy_is_replaced_whole(self):
        copy_database(self.target)
        self.sql("UPDATE ledger SET amount = amount + 1")
        copy_database(self.target)
        self.assertEqual(self.total(self.target), (ACCOUNTS, ACCOUNTS * OPENING + ACCOUNTS))

    def test_a_wal_left_beside_an_earlier_copy_does_not_get_into_the_new_one(self):
        # SQLite would replay it onto whatever database file it lies beside.
        copy_database(self.target)
        opened = self.other_connection(self.target)
        opened.execute("PRAGMA wal_autocheckpoint = 0")
        opened.execute("CREATE TABLE left_behind (x)")
        kept = self.folder / "kept-wal"
        subprocess.run(["cp", f"{self.target}-wal", str(kept)], check=True)
        opened.close()
        kept.rename(f"{self.target}-wal")

        copy_database(self.target)
        self.assertEqual(self.files(), ["copy.sqlite3"])
        opened = self.other_connection(self.target)
        self.assertEqual(
            opened.execute("SELECT count(*) FROM sqlite_master WHERE name = 'left_behind'").fetchone(),
            (0,),
        )


class RefusalTests(CopyTestCase):
    def test_a_copy_that_is_damaged_missing_or_not_ours_is_refused(self):
        copy_database(self.target)
        check_copy(self.target)  # the control: it is whole
        whole = self.target.read_bytes()

        def flipped(at):
            damaged = bytearray(whole)
            damaged[at] ^= 1
            return bytes(damaged)

        plain = self.folder / "plain.sqlite3"
        opened = sqlite3.connect(plain)
        opened.execute("CREATE TABLE django_migrations (id)")
        opened.commit()
        opened.close()
        damaged = {
            "a byte of the first page": flipped(100),
            "a byte of the salt": flipped(3),
            "a byte in the middle": flipped(len(whole) // 2),
            "the last byte": flipped(len(whole) - 1),
            "cut short": whole[: len(whole) // 2],
            "cut short by a page": whole[:-4096],
            "empty": b"",
            "not encrypted": plain.read_bytes(),
            "not a database": b"not a database " * 1000,
        }
        for what, data in damaged.items():
            with self.subTest(what):
                bad = self.folder / "bad.sqlite3"
                bad.write_bytes(data)
                with self.assertRaises(BadCopy) as refused:
                    check_copy(bad)
                self.assertNotIn(get_key("database"), str(refused.exception))
                self.assertEqual(bad.read_bytes(), data, "checking must not change it")
                bad.unlink()
        with self.assertRaises(BadCopy):
            check_copy(self.folder / "missing.sqlite3")
        self.assertFalse((self.folder / "missing.sqlite3").exists())

    def test_damage_to_a_page_that_holds_nothing_is_found(self):
        # SQLite's own check doesn't read such a page: only the pages' checksums show it.
        copy_database(self.target)
        opened = self.other_connection(self.target)
        opened.execute("CREATE TABLE gone (x blob)")
        opened.execute("INSERT INTO gone VALUES (zeroblob(200000))")
        opened.execute("DROP TABLE gone")
        opened.close()
        data = bytearray(self.target.read_bytes())
        data[-100] ^= 1  # in the last page, which the table left behind
        self.target.write_bytes(data)
        opened = self.other_connection(self.target)
        self.assertEqual(opened.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        opened.close()
        with self.assertRaises(BadCopy):
            check_copy(self.target)

    def test_a_database_that_is_wrong_inside_is_refused(self):
        # Every page is as SQLCipher wrote it, but what they say doesn't add up.
        copy_database(self.target)
        opened = self.other_connection(self.target)
        opened.execute("CREATE TABLE odd (x)")
        opened.execute("INSERT INTO odd VALUES (NULL)")
        opened.execute("PRAGMA writable_schema = ON")
        opened.execute("UPDATE sqlite_master SET sql = 'CREATE TABLE odd (x NOT NULL)' WHERE name = 'odd'")
        opened.close()
        opened = self.other_connection(self.target)
        self.assertEqual(opened.execute("PRAGMA cipher_integrity_check").fetchall(), [])
        opened.close()
        with self.assertRaises(BadCopy):
            check_copy(self.target)

    def test_a_copy_made_with_another_key_is_refused(self):
        copy_database(self.target)
        with mock.patch("bunnyarchives.keys.get_key", return_value="cd" * 32):
            with self.assertRaises(BadCopy) as refused:
                check_copy(self.target)
        self.assertNotIn("cd" * 32, str(refused.exception))

    def test_a_database_without_our_tables_is_refused(self):
        # Such as one that SQLite made new because it was given the wrong name.
        other = self.folder / "other.sqlite3"
        opened = sqlcipher.connect(other)
        opened.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
        opened.execute("CREATE TABLE something (x)")
        opened.commit()
        opened.close()
        with self.assertRaises(BadCopy):
            check_copy(other)

    def test_checking_makes_no_temporary_files(self):
        opened = self.other_connection()
        self.assertEqual(opened.execute("PRAGMA temp_store").fetchone(), (2,))  # memory

    def test_a_damaged_copy_is_refused(self):
        # One byte flipped on the way: nothing gets the target's name.
        def flip(pairs):
            made = Path(pairs[0][1])
            data = bytearray(made.read_bytes())
            data[len(data) // 2] ^= 1
            made.write_bytes(data)

        self.sql("PRAGMA wal_checkpoint(TRUNCATE)")  # so that it is all in the database file
        with self.around_the_copying(after=flip):
            with self.assertRaises(BadCopy):
                copy_database(self.target)
        self.assertEqual(self.files(), [])

    def test_a_failed_copy_leaves_no_file_and_releases_the_lock(self):
        def full(pairs):
            Path(pairs[0][1]).write_bytes(b"half of it")
            raise CopyFailed("No space left on device")

        def interrupted(pairs):
            raise KeyboardInterrupt

        for what, patch in (
            ("disk full", self.around_the_copying(after=full)),
            ("interrupted", self.around_the_copying(after=interrupted)),
            ("check fails", mock.patch.object(copy, "check_copy", side_effect=BadCopy("no"))),
            ("rename fails", mock.patch.object(copy.os, "replace", side_effect=OSError("no"))),
        ):
            with self.subTest(what):
                with patch, self.assertRaises((CopyFailed, KeyboardInterrupt, OSError)):
                    copy_database(self.target)
                self.assertEqual(self.files(), [])
                self.assertFalse(connection.in_atomic_block)
                self.assert_no_lock()
        # And an earlier copy under the same name is left as it was.
        copy_database(self.target)
        earlier = self.target.read_bytes()
        self.sql("UPDATE ledger SET amount = amount + 1")
        with self.around_the_copying(after=full), self.assertRaises(CopyFailed):
            copy_database(self.target)
        self.assertEqual(self.files(), ["copy.sqlite3"])
        self.assertEqual(self.target.read_bytes(), earlier)

    def test_the_process_that_copies_says_why_it_failed(self):
        with self.assertRaisesMessage(CopyFailed, "No such file or directory"):
            copy._copy_bytes([(self.folder / "missing", self.folder / "to")])
        self.assertEqual(self.files(), [])

    def test_the_process_that_copies_never_writes_over_a_file(self):
        (self.folder / "from").write_bytes(b"new")
        (self.folder / "to").write_bytes(b"kept")
        with self.assertRaises(CopyFailed):
            copy._copy_bytes([(self.folder / "from", self.folder / "to")])
        self.assertEqual((self.folder / "to").read_bytes(), b"kept")

    def test_it_refuses_to_run_inside_another_transaction(self):
        with transaction.atomic():
            with self.assertRaisesMessage(CopyFailed, "transaction"):
                copy_database(self.target)
        self.assertEqual(self.files(), [])

    def test_a_missing_database_is_not_made_or_copied(self):
        for name, data in (("missing.sqlite3", None), ("empty.sqlite3", b"")):
            path = self.folder / name
            if data is not None:
                path.write_bytes(data)
            with mock.patch.dict(connection.settings_dict, NAME=str(path)):
                with self.assertRaisesMessage(CopyFailed, "no database"):
                    copy_database(self.target)
            self.assertEqual(path.exists(), data is not None)
            self.assertFalse(self.target.exists())

    def test_the_database_cannot_be_the_target(self):
        link = self.folder / "link"
        link.symlink_to(self.source)
        for target in (self.source, Path(f"{self.source}-wal"), Path(f"{self.source}-shm"), link):
            with self.subTest(target.name):
                with self.assertRaisesMessage(CopyFailed, "the database itself"):
                    copy_database(target)
        self.assertEqual(self.sql("SELECT count(*) FROM ledger"), [(ACCOUNTS,)])

    def test_a_target_that_cannot_be_made_is_refused(self):
        for target in (self.folder, self.folder / "no-such-folder" / "copy.sqlite3"):
            with self.subTest(target.name):
                with self.assertRaises(CopyFailed):
                    copy_database(target)
        self.assertEqual(self.files(), [])


class CommandTests(CopyTestCase):
    def test_the_command_copies(self):
        out = StringIO()
        call_command("copy_database", str(self.target), stdout=out)
        self.assertIn(str(self.target), out.getvalue())
        check_copy(self.target)

    def test_the_command_says_why_it_failed(self):
        with self.assertRaisesMessage(CommandError, "no-such-folder"):
            call_command("copy_database", str(self.folder / "no-such-folder" / "copy.sqlite3"))

    def test_the_check_command_takes_a_whole_copy_and_refuses_a_damaged_one(self):
        copy_database(self.target)
        out = StringIO()
        call_command("check_copy", str(self.target), stdout=out)
        self.assertIn(str(self.target), out.getvalue())
        self.target.write_bytes(self.target.read_bytes()[:-100])
        with self.assertRaisesMessage(CommandError, "damaged"):
            call_command("check_copy", str(self.target))
