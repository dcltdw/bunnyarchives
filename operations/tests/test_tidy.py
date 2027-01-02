"""The daily tidy and a damaged database: the old copies may then be all the good data left, so
every one is kept. The damage here is real: whole pages of an encrypted database overwritten.
"""

import datetime
import os
import shutil
import subprocess
import sys
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.db import DatabaseError, OperationalError, connection, connections
from django.test import override_settings
from django.utils import timezone
from sqlcipher3 import dbapi2 as sqlcipher

from bunnyarchives.keys import get_key
from cipherdb import base as connector
from core import tidy
from core.testing import BunnyTransactionTestCase
from operations import closed, restore
from operations.copy import copy_database

PAGE = 4096  # SQLCipher's page
MONTH = datetime.timedelta(days=30)
ADVICE = "tell whoever writes the program"
JOBS = (restore.clear_aside, restore.clear_update_copies)


def overwrite_page(path, number):
    """Ruin one whole page, the first being 0, as a failing disk might."""
    data = bytearray(path.read_bytes())
    assert len(data) % PAGE == 0 and 0 <= number < len(data) // PAGE
    data[number * PAGE : (number + 1) * PAGE] = bytes([0xA5]) * PAGE
    path.write_bytes(data)


class DamageCase(BunnyTransactionTestCase):
    """A real database of its own, a whole copy of the test one, with one of everything that
    the tidy deletes, long past its time.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.database = self.data / "bunnyarchives.sqlite3"
        copy_database(self.database)
        copy_database(self.data / "bunnyarchives-files.sqlite3", "files")
        self.whole = self.database.read_bytes()
        self.pages = len(self.whole) // PAGE
        self.now = timezone.now()
        self.old = self.make_old_copies()

    def make_old_copies(self):
        """Anew: a test that goes through several kinds of damage makes them for each."""
        long_ago = self.now - MONTH * 10
        copy = f"{long_ago:%Y%m%dT%H%M%S}.123456789Z-0123456789ab.sqlite3"
        files = [
            f"before-update/{copy}",
            f"before-update/.{copy}.copying-abc_1234/copy.sqlite3",
            f"before-restore/{long_ago:%Y%m%dT%H%M%SZ}-abc_1234/bunnyarchives.sqlite3",
            "restoring/daily/bunnyarchives.sqlite3",
        ]
        for name in files:
            path = self.data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"made up")
        os.utime(self.data / "restoring", (long_ago.timestamp(), long_ago.timestamp()))
        return [self.data / name for name in files]

    def pointed_here(self):
        """Has the jobs, run in this process, look at this database and these folders."""
        self.enterContext(override_settings(DATA_DIR=self.data))
        self.enterContext(mock.patch.dict(connection.settings_dict, NAME=str(self.database)))
        files = str(self.data / "bunnyarchives-files.sqlite3")
        connections["files"].close()
        self.enterContext(mock.patch.dict(connections["files"].settings_dict, NAME=files))
        self.addCleanup(connections["files"].close)  # before the name is put back

    def assert_all_kept(self, *said):
        self.assertEqual([path for path in self.old if not path.is_file()], [], said)

    def refused_by_both(self):
        said = []
        for job in JOBS:
            with self.assertRaises(tidy.Kept) as kept:
                job(self.now)
            said.append(str(kept.exception))
        self.assert_all_kept(*said)
        return said


class DamagedDatabaseTests(DamageCase):
    def setUp(self):
        super().setUp()
        self.pointed_here()

    def test_with_a_whole_database_they_go(self):  # the control
        self.assertEqual([job(self.now) for job in JOBS], [2, 2])
        self.assertEqual([path for path in self.old if path.exists()], [])

    def test_one_damaged_page_keeps_every_copy(self):
        for what, number in (
            ("a single page", self.pages // 2),
            ("the last page", self.pages - 1),
            ("the first page", 0),
        ):
            with self.subTest(what):
                self.database.write_bytes(self.whole)
                self.old = self.make_old_copies()
                overwrite_page(self.database, number)
                self.refused_by_both()

    def test_whichever_page_it_is(self):
        self.assertGreater(self.pages, 10)
        for number in range(self.pages):
            with self.subTest(number):
                self.database.write_bytes(self.whole)
                self.old = self.make_old_copies()
                overwrite_page(self.database, number)
                self.refused_by_both()

    def test_damage_that_only_the_pages_checksums_show(self):
        opened = connector.open_file(self.database, "database")
        opened.execute("CREATE TABLE gone (x blob)")
        opened.execute("INSERT INTO gone VALUES (zeroblob(200000))")
        opened.execute("DROP TABLE gone")
        opened.commit()
        opened.close()
        overwrite_page(self.database, self.database.stat().st_size // PAGE - 1)
        opened = connector.open_file(self.database, "database")
        self.assertEqual(opened.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        opened.close()
        self.refused_by_both()

    def test_damage_that_only_sqlites_check_shows(self):
        opened = connector.open_file(self.database, "database")
        opened.isolation_level = None
        opened.execute("CREATE TABLE odd (x)")
        opened.execute("INSERT INTO odd VALUES (NULL)")
        opened.execute("PRAGMA writable_schema = ON")
        opened.execute(
            "UPDATE sqlite_master SET sql = 'CREATE TABLE odd (x NOT NULL)' WHERE name = 'odd'"
        )
        opened.close()
        for said in self.refused_by_both():
            self.assertIn("is damaged", said)
            self.assertNotIn("busy", said)  # the check ran, and found it wrong

    def test_a_database_without_our_tables(self):
        self.database.unlink()
        other = sqlcipher.connect(self.database)
        other.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
        other.execute("CREATE TABLE something (x)")
        other.commit()
        other.close()
        self.refused_by_both()

    def test_a_missing_or_empty_database(self):
        for what, make_it_so in (("missing", self.database.unlink), ("empty", self.database.touch)):
            with self.subTest(what):
                make_it_so()
                for said in self.refused_by_both():
                    self.assertIn("There is no database", said)
        self.assertEqual(self.database.stat().st_size, 0, "nothing was made of it")

    def test_a_check_that_cant_be_run(self):
        for failure in (
            sqlcipher.OperationalError("database is locked"),
            OSError("no more files can be opened"),
            RuntimeError("anything at all"),
        ):
            with self.subTest(failure=failure):
                with mock.patch("operations.copy.open_file", side_effect=failure):
                    for said in self.refused_by_both():
                        self.assertIn("busy", said)
                        self.assertIn("damaged", said)

    def test_the_wrong_key(self):
        with mock.patch("bunnyarchives.keys.get_key", return_value="cd" * 32):
            for said in self.refused_by_both():
                self.assertNotIn("cd" * 32, said)

    def test_it_says_what_was_kept_why_and_who_to_tell(self):
        overwrite_page(self.database, self.pages - 1)
        aside, copies = self.refused_by_both()
        names = {
            aside: (self.old[2].parent.name, "restoring"),
            copies: (self.old[0].name, self.old[1].parent.name),
        }
        for said, expected in names.items():
            self.assertIn("Nothing was deleted", said)
            self.assertIn("2 ", said)
            self.assertIn("damaged", said)
            self.assertIn(ADVICE, said.lower())
            self.assertIn(str(self.data), said)
            for name in expected:  # each by the name of what would have gone
                self.assertIn(name, said)
            self.assertNotIn(get_key("database"), said)

    def test_nothing_is_checked_or_said_while_nothing_is_due(self):
        overwrite_page(self.database, 0)
        with mock.patch("operations.restore.check_live", side_effect=AssertionError) as check:
            self.assertEqual([job(self.now - MONTH * 20) for job in JOBS], [0, 0])
        check.assert_not_called()

    def test_while_the_site_is_closed_after_a_restore_every_copy_is_kept(self):
        closed.close()
        for said in self.refused_by_both():
            for part in ("Nothing was deleted", "closed after a restore", "sudo bunny open"):
                self.assertIn(part, said)
            self.assertIn(ADVICE, said.lower())
            self.assertNotIn("damaged", said)
        closed.open_site()
        self.assertEqual([job(self.now) for job in JOBS], [2, 2])
        self.assertEqual([path for path in self.old if path.exists()], [])

    def test_a_closed_site_with_nothing_due_says_nothing(self):
        closed.close()
        self.assertEqual([job(self.now - MONTH * 20) for job in JOBS], [0, 0])

    def test_an_unfinished_restore_still_keeps_them_without_a_word(self):
        closed.begin_restore(self.now - MONTH * 11)
        overwrite_page(self.database, 0)
        self.assertEqual([job(self.now) for job in JOBS], [0, 0])
        self.assert_all_kept()


class WholeTidyTests(DamageCase):
    """`manage.py tidy`, run as the server runs it, on a damaged database of its own."""

    def tidy(self, **environment):
        return subprocess.run(
            [sys.executable, "manage.py", "tidy"],
            cwd=settings.BASE_DIR,
            env={**os.environ, "BUNNY_DATA_DIR": str(self.data), "BUNNY_DATABASE_MUST_EXIST": "1"}
            | environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # one stream, as in the server's log
            text=True,
            timeout=300,
        )

    def test_with_a_whole_database_the_old_copies_go(self):  # the control
        done = self.tidy()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual([path for path in self.old if path.exists()], [], done.stdout)

    def test_a_damaged_page_keeps_every_copy_and_says_so(self):
        for what, number in (
            ("a single page", self.pages // 2),
            ("the last page", self.pages - 1),
            ("the first page", 0),
        ):
            with self.subTest(what):
                self.database.write_bytes(self.whole)
                for ending in ("-wal", "-shm"):
                    Path(f"{self.database}{ending}").unlink(missing_ok=True)
                self.old = self.make_old_copies()
                overwrite_page(self.database, number)
                done = self.tidy()
                self.assert_all_kept(done.stdout)
                self.assertIn(ADVICE, done.stdout.lower(), done.stdout)
                self.assertIn("damaged", done.stdout, done.stdout)
                self.assertIn(ADVICE, done.stdout.strip().splitlines()[-1].lower(), done.stdout)

    def test_a_database_that_cant_be_read_ends_with_the_plain_message(self):
        """The guide has a volunteer read the last lines of the log, so it must be there."""
        other_key = self.data / "other-keys.json"
        subprocess.run(
            [sys.executable, "-m", "bunnyarchives.keys", "make", str(other_key)],
            cwd=settings.BASE_DIR,
            check=True,
            capture_output=True,
        )
        first_page = bytearray(self.whole)
        first_page[:PAGE] = bytes([0xA5]) * PAGE
        for what, content, environment in (
            ("the first page", bytes(first_page), {}),
            ("cut short", self.whole[: len(self.whole) // 2], {}),
            ("the wrong key", self.whole, {"BUNNY_KEYS_FILE": str(other_key)}),
        ):
            with self.subTest(what):
                self.database.write_bytes(content)
                for ending in ("-wal", "-shm"):
                    Path(f"{self.database}{ending}").unlink(missing_ok=True)
                self.old = self.make_old_copies()
                done = self.tidy(**environment)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assert_all_kept(done.stdout)
                lines = done.stdout.strip().splitlines()
                last = "\n".join(lines[-3:])
                self.assertIn("CommandError: Tidying stopped on an error", last, done.stdout)
                self.assertIn("none was deleted", last)
                self.assertIn(ADVICE, last.lower())
                self.assertLess(len(lines), 12, done.stdout)  # a short trace, no more
                self.assertNotIn("Traceback", done.stdout)
                self.assertNotIn(get_key("database"), done.stdout)


class OtherJobsTests(DamageCase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(DATA_DIR=self.data))
        Session.objects.create(
            session_key="x" * 32, session_data="", expire_date=self.now - MONTH
        )

    def test_a_failed_check_stops_nothing_else(self):
        # The job's own look finds the database damaged; everything else goes on as usual.
        out = StringIO()
        with mock.patch("operations.copy.open_file", side_effect=sqlcipher.DatabaseError):
            call_command("tidy", stdout=out)
        said = out.getvalue()
        self.assertEqual(said.count("Nothing was deleted"), 2, said)
        self.assertIn("Expired sign-ins cleared: 1", said)
        self.assertIn("Old databases that restores set aside cleared: 0", said)
        self.assertIn("Old copies of the database from before updates cleared: 0", said)
        self.assert_all_kept(said)

    def test_a_closed_site_keeps_the_copies_and_tidies_the_rest(self):
        closed.close()
        out = StringIO()
        call_command("tidy", stdout=out)
        said = out.getvalue()
        self.assert_all_kept(said)
        self.assertIn("Expired sign-ins cleared: 1", said)
        # What was kept is said last, after the counts: one message of three lines a job.
        last = "\n".join(said.strip().splitlines()[-6:])
        self.assertEqual(last.count("closed after a restore"), 2, said)
        self.assertEqual(last.count("Nothing was deleted"), 2, said)

        closed.open_site()
        out = StringIO()
        call_command("tidy", stdout=out)
        self.assertNotIn("Nothing was deleted", out.getvalue())
        self.assertEqual([path for path in self.old if path.exists()], [])

    def test_what_was_kept_is_said_even_if_a_later_job_fails(self):
        def keeps(now):
            raise tidy.Kept("made up, and kept")

        def fails(now):
            raise OSError("made up")

        out = StringIO()
        with mock.patch.object(tidy, "_file_jobs", {"one": keeps, "two": fails}):
            with self.assertRaisesMessage(OSError, "made up"):
                call_command("tidy", stdout=out)
        self.assertIn("made up, and kept", out.getvalue())

    def test_saving_goes_on_while_the_database_is_checked(self):
        """The check must not hold the write lock: no one could save meanwhile."""
        from operations import copy

        saved = []
        real = copy._check_whole

        def save_meanwhile(opened, path, damaged, database):
            other = connector.open_file(path, "database")
            other.isolation_level = None
            other.execute("PRAGMA busy_timeout = 0")
            other.execute("BEGIN IMMEDIATE")  # fails if anyone else has the write lock
            other.execute("ROLLBACK")
            other.close()
            saved.append(database)
            real(opened, path, damaged, database)

        with mock.patch("operations.copy._check_whole", save_meanwhile):
            tidy.run(self.now)
        # Both databases, before each of the two deletions.
        self.assertEqual(saved, ["default", "files"] * 2)
        self.assertEqual([path for path in self.old if path.exists()], [])

    def test_when_the_tidying_of_the_database_fails_no_copy_is_deleted(self):
        said = []
        with mock.patch.object(tidy, "_clear_old", side_effect=DatabaseError("malformed")):
            with self.assertRaises(DatabaseError):
                tidy.run(self.now, say=said.append)
        self.assert_all_kept()
        self.assertEqual(len(said), 1, said)
        self.assertIn("none was deleted", said[0])
        self.assertIn(ADVICE, said[0].lower())

    def test_a_busy_database_isnt_taken_for_a_damaged_one(self):
        """And where no copy was due, none is said to have been kept."""
        shutil.rmtree(self.data)
        self.data.mkdir()
        out, errors = StringIO(), StringIO()
        locked = OperationalError("database is locked")
        with mock.patch.object(tidy, "_clear_old", side_effect=locked):
            with self.assertRaises(CommandError) as stopped:
                call_command("tidy", stdout=out, stderr=errors)
        said = str(stopped.exception)
        for part in ("busy", "damaged", "none was deleted", "sudo bunny tidy"):
            self.assertIn(part, said)
        self.assertNotIn("kept", said)
        self.assertIn("OperationalError: database is locked", errors.getvalue())

    def test_a_failure_in_deleting_isnt_said_to_be_before_it(self):
        def fails(now):
            raise OSError("made up")

        with mock.patch.object(tidy, "_file_jobs", {"files": fails}):
            with self.assertRaisesMessage(OSError, "made up"):
                call_command("tidy", stdout=StringIO())

    def test_the_copies_are_cleared_outside_any_transaction(self):
        seen = []

        def look(now):
            seen.append(connection.in_atomic_block)
            return 0

        with mock.patch.object(tidy, "_file_jobs", {"files": look}):
            tidy.run(self.now)
        self.assertEqual(seen, [False])

    def test_two_jobs_cant_have_one_name(self):
        with mock.patch.object(tidy, "_jobs", {}), mock.patch.object(tidy, "_file_jobs", {}):
            job = lambda now: 0
            tidy.add_job("things", job, files_only=True)
            tidy.add_job("things", job, files_only=True)
            for files_only in (False, True):
                with self.assertRaises(ValueError):
                    tidy.add_job("things", lambda now: 0, files_only=files_only)
            with self.assertRaises(ValueError):
                tidy.add_job("things", job)
