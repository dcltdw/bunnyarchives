import datetime
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import OperationalError, connection, connections, transaction
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from sqlcipher3 import dbapi2 as sqlcipher

from bunnyarchives.keys import MissingKey, get_key
from cipherdb import base as connector
from cipherdb.tests.models import Thing

SECRET_TEXT = "penicillin-allergy-of-ada@example.org"


def thing(number=0, **values):
    values = {
        "text": f"thing {number} é \n line two",
        "amount": Decimal("12345.67"),
        "day": datetime.date(2027, 1, 2),
        "at_time": datetime.time(23, 4, 5, 6),
        "moment": datetime.datetime(2027, 1, 2, 23, 4, 5, 6, tzinfo=datetime.UTC),
        "data": {"list": [number, None, True], "name": "é"},
        "flag": bool(number % 2),
        **values,
    }
    return Thing(id=uuid.uuid4(), **values)


class DatabaseFileTestCase(SimpleTestCase):
    """Each test uses its own database file, through the connector, as the alias "scratch".

    These connections are made here rather than listed in DATABASES, so Django lets a
    SimpleTestCase use them.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "data" / "bunny.sqlite3"
        self.db = self.wrapper(self.path)
        connections["scratch"] = self.db
        self.addCleanup(connections.__delitem__, "scratch")
        self.addCleanup(self.db.close)

    def wrapper(self, path, alias="scratch", **options):
        settings_dict = {**connection.settings_dict, "NAME": str(path)}
        settings_dict["OPTIONS"] = {**settings_dict["OPTIONS"], **options}
        return connector.DatabaseWrapper(settings_dict, alias)

    def open_with(self, key):
        """Open this test's database as if `key` were the key file's database key."""
        other = self.wrapper(self.path, "other")
        self.addCleanup(other.close)
        with mock.patch("bunnyarchives.keys.get_key", return_value=key):
            other.ensure_connection()
        return other

    def create_table(self):
        with self.db.schema_editor() as editor:
            editor.create_model(Thing)

    def one(self, sql, params=None):
        with self.db.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()

    def open_keyed(self, path):
        """A connection made directly with SQLCipher and the right key."""
        opened = sqlcipher.connect(path, check_same_thread=False)
        self.addCleanup(opened.close)
        opened.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
        return opened


class SavingTests(DatabaseFileTestCase):
    def setUp(self):
        super().setUp()
        self.create_table()

    def test_every_column_type_comes_back_equal_and_3000_rows_save_in_one_call(self):
        things = [thing(number) for number in range(3000)]
        # Capturing the queries also makes Django ask the connection for its limits.
        with CaptureQueriesContext(self.db) as queries:
            Thing.objects.using("scratch").bulk_create(things)
        inserts = [q for q in queries if q["sql"].startswith("INSERT")]
        self.assertEqual(len(inserts), 1)
        saved = {row.id: row for row in Thing.objects.using("scratch")}
        self.assertEqual(len(saved), 3000)
        for expected in things:
            for field in Thing._meta.fields:
                name = field.attname
                self.assertEqual(getattr(saved[expected.id], name), getattr(expected, name), name)

    def test_raw_queries_get_real_types_back(self):
        Thing.objects.using("scratch").bulk_create([thing(1)])
        row = self.one("SELECT day, at_time, moment, flag FROM cipherdb_tests_thing")
        self.assertEqual(
            [type(value) for value in row],
            [datetime.date, datetime.time, datetime.datetime, bool],
        )
        row = self.one('SELECT moment AS "m [timestamp]" FROM cipherdb_tests_thing')
        self.assertIsInstance(row[0], datetime.datetime)

    def test_raw_queries_accept_decimals_dates_and_times(self):
        values = [
            Decimal("1.50"),
            datetime.date(2027, 1, 2),
            datetime.datetime(2027, 1, 2, 3, 4),
        ]
        self.assertEqual(
            self.one("SELECT %s, %s, %s", values), ("1.50", "2027-01-02", "2027-01-02 03:04:00")
        )

    def test_named_parameters_and_percent_signs(self):
        self.assertEqual(self.one("SELECT %(a)s, '100%%'", {"a": 7}), (7, "100%"))
        with self.db.cursor() as cursor:
            cursor.execute("CREATE TABLE pairs (a, b)")
            cursor.executemany("INSERT INTO pairs VALUES (%s, %s)", iter([(1, 2), (3, 4)]))
            cursor.executemany("INSERT INTO pairs VALUES (%(a)s, %(b)s)", [{"a": 5, "b": 6}])
        self.assertEqual(self.one("SELECT sum(a), sum(b) FROM pairs"), (9, 12))


class ConnectionTests(DatabaseFileTestCase):
    def test_connection_is_set_up_as_planned(self):
        for pragma, expected in {
            "foreign_keys": 1,
            "legacy_alter_table": 0,
            "journal_mode": "wal",
            "busy_timeout": 20000,
            "temp_store": 2,  # 2 is memory: temporary files would not be encrypted
        }.items():
            with self.subTest(pragma):
                self.assertEqual(self.one(f"PRAGMA {pragma}"), (expected,))

    def test_a_database_that_stays_out_of_wal_mode_is_refused(self):
        # SQLite answers with the mode it is still in, rather than failing.
        real = connector.Connection.execute

        def execute(opened, sql, *args):
            if sql == "PRAGMA journal_mode = WAL":
                sql = "SELECT 'delete'"
            return real(opened, sql, *args)

        with mock.patch.object(connector.Connection, "execute", execute):
            with self.assertRaisesMessage(OperationalError, "WAL"):
                self.db.ensure_connection()
        self.assertIsNone(self.db.connection)

    def test_a_database_in_memory_needs_no_wal(self):
        memory = self.wrapper(":memory:", "memory")
        self.addCleanup(memory.close)
        with memory.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode")
            self.assertEqual(cursor.fetchone(), ("memory",))

    def test_limits_match_the_ones_sqlcipher_was_built_with(self):
        self.db.ensure_connection()
        built = dict(
            row[0].split("=")
            for row in self.db.connection.execute("PRAGMA compile_options")
            if "=" in row[0]
        )
        limits = self.db.connection.getlimit
        self.assertEqual(limits(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER), int(built["MAX_VARIABLE_NUMBER"]))
        self.assertEqual(limits(sqlite3.SQLITE_LIMIT_COLUMN), int(built["MAX_COLUMN"]))

    def test_a_transaction_locks_out_other_writers_as_soon_as_it_starts(self):
        self.create_table()
        other = self.open_keyed(self.path)
        other.execute("PRAGMA busy_timeout = 0")
        with transaction.atomic(using="scratch"):
            Thing.objects.using("scratch").count()  # only reads
            with self.assertRaisesMessage(sqlcipher.OperationalError, "locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")  # and is let in afterwards

    def test_key_is_never_in_the_query_log(self):
        self.db.force_debug_cursor = True
        self.db.ensure_connection()
        self.assertNotIn(get_key("database"), repr(self.db.queries_log))


class KeyTests(DatabaseFileTestCase):
    def test_settings_do_not_contain_the_key(self):
        self.assertNotIn(get_key("database"), repr(settings.DATABASES))

    def test_no_key_means_no_database(self):
        with mock.patch("bunnyarchives.keys.get_key", side_effect=MissingKey("database")):
            self.assertRaises(MissingKey, self.db.connect)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.parent.exists())

    def test_wrong_key_says_so(self):
        self.create_table()
        with self.assertRaisesMessage(OperationalError, "key") as e:
            self.open_with("cd" * 32)
        self.assertNotIn("cd" * 32, str(e.exception))
        self.assertNotIn(get_key("database"), str(e.exception))

    def test_a_refused_key_is_not_left_where_an_error_page_would_show_it(self):
        self.create_table()
        try:
            self.open_with("cd" * 32)
        except OperationalError as error:
            seen = []
            while error:
                frame = error.__traceback__.tb_next if error.__traceback__ else None
                while frame:
                    if frame.tb_frame.f_code.co_filename == connector.__file__:
                        seen.append(repr(frame.tb_frame.f_locals))
                    frame = frame.tb_next
                error = error.__cause__
        else:
            self.fail("the wrong key was accepted")
        self.assertTrue(seen)
        self.assertNotIn("cd" * 32, "".join(seen))


class LookingTests(DatabaseFileTestCase):
    """open_file(read_only=True), for a look that must change nothing, as report_health takes."""

    def look(self):
        opened = connector.open_file(self.path, "database", read_only=True)
        self.addCleanup(opened.close)
        return opened

    def test_it_reads_and_can_write_nothing(self):
        self.create_table()
        Thing.objects.using("scratch").bulk_create([thing()])
        opened = self.look()
        self.assertEqual(
            opened.execute("SELECT count(*) FROM cipherdb_tests_thing").fetchone(), (1,)
        )
        with self.assertRaisesMessage(connector.Database.OperationalError, "readonly"):
            opened.execute("DELETE FROM cipherdb_tests_thing")
        # With the database's own connection gone too, and so its side files.
        opened.close()
        self.db.close()
        self.assertEqual(
            self.look().execute("SELECT count(*) FROM cipherdb_tests_thing").fetchone(), (1,)
        )

    def test_a_missing_database_is_not_made(self):
        self.path.parent.mkdir()
        self.assertRaises(connector.Database.OperationalError, self.look)
        self.assertEqual(list(self.path.parent.iterdir()), [])


class MustExistTests(DatabaseFileTestCase):
    """As on a server, where a new database would be a new, empty site (must_exist)."""

    def open_existing(self, path):
        other = self.wrapper(path, "other", must_exist=True)
        self.addCleanup(other.close)
        other.ensure_connection()
        return other

    def refused(self, path):
        with self.assertRaisesMessage(OperationalError, "BUNNY_DATA_DIR") as refused:
            self.open_existing(path)
        self.assertIn(str(path), str(refused.exception))

    def test_a_missing_database_is_not_made_when_it_must_exist(self):
        self.refused(self.path)  # no folder either
        self.assertEqual(list(self.folder.iterdir()), [])
        self.path.parent.mkdir()
        self.refused(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_an_empty_file_is_not_made_into_a_database(self):
        # SQLite would take it as a new one, such as after a restore that failed.
        self.path.parent.mkdir()
        self.path.touch()
        self.refused(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.stat().st_size, 0)

    def test_one_removed_just_after_it_was_seen_is_not_made_again(self):
        self.create_table()
        self.db.close()
        real = sqlcipher.connect

        def gone(*args, **kwargs):
            self.path.unlink()
            return real(*args, **kwargs)

        with mock.patch.object(connector.Database, "connect", gone):
            with self.assertRaisesMessage(OperationalError, "unable to open"):
                self.open_existing(self.path)
        self.assertFalse(self.path.exists())

    def refused_as_not_allowed(self, closed):
        """With no permission for `closed`, a good database is there but can't be reached."""
        if os.geteuid() == 0:
            self.skipTest("root may read anything")
        self.create_table()
        self.db.close()
        mode = stat.S_IMODE(closed.stat().st_mode)
        closed.chmod(0)
        self.addCleanup(closed.chmod, mode)  # or the folder couldn't be cleared away
        with self.assertRaisesMessage(OperationalError, "isn't allowed") as refused:
            self.open_existing(self.path)
        # Nothing that would have someone put an old backup over it. The temporary folder's
        # name is random, so it is left out of the search.
        said = str(refused.exception).replace(str(self.folder), "").lower()
        for words in ("no database", "restore", "backup", "lost"):
            self.assertNotIn(words, said)

    def test_a_folder_this_user_cannot_read_is_not_a_missing_database(self):
        self.refused_as_not_allowed(self.path.parent)

    def test_a_file_this_user_cannot_read_is_not_a_missing_database(self):
        self.refused_as_not_allowed(self.path)

    def test_one_that_is_there_opens(self):
        # In a folder whose name means something in an address, as the path is given as one.
        path = self.folder / "data ?#%20&" / "bunny.sqlite3"
        first = self.wrapper(path, "first")
        self.addCleanup(first.close)
        with first.cursor() as cursor:
            cursor.execute("CREATE TABLE kept (a)")
            cursor.execute("INSERT INTO kept VALUES (7)")
        first.close()
        with self.open_existing(path).cursor() as cursor:
            cursor.execute("SELECT a FROM kept")
            self.assertEqual(cursor.fetchall(), [(7,)])
        self.assertEqual(sorted(self.folder.iterdir()), [path.parent])


class NewDatabaseTests(DatabaseFileTestCase):
    SECONDS_ALLOWED = 120  # it takes a few

    def test_several_processes_can_open_a_new_database_at_once(self):
        openers = [
            subprocess.Popen(
                [sys.executable, "-m", "cipherdb.tests.opener"],
                cwd=settings.BASE_DIR,
                env={**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(6)
        ]
        for opener in openers:
            self.addCleanup(opener.communicate, timeout=120)
            self.addCleanup(opener.kill)
        # Reading from a stuck one would wait for ever. Stopped, it answers with nothing.
        watchdog = threading.Timer(
            self.SECONDS_ALLOWED, lambda: [opener.kill() for opener in openers]
        )
        watchdog.start()
        self.addCleanup(watchdog.cancel)
        for opener in openers:
            self.assertEqual(opener.stdout.readline(), "ready\n")
        for round_ in range(10):
            path = self.folder / f"new-{round_}" / "bunny.sqlite3"
            for opener in openers:  # all are loaded, so start them together
                opener.stdin.write(f"{path}\n")
                opener.stdin.flush()
            answers = [opener.stdout.readline().rstrip("\n") for opener in openers]
            self.assertEqual(answers, ["ok"] * 6, f"round {round_}")

    def about_to_change_to_wal(self):
        """A database not yet in WAL mode, with another connection in the middle of writing."""
        self.path.parent.mkdir()
        other = self.open_keyed(self.path)
        other.execute("CREATE TABLE kept (a)")
        other.commit()
        other.execute("BEGIN IMMEDIATE")
        return other

    def test_the_change_to_wal_waits_for_another_writer(self):
        other = self.about_to_change_to_wal()
        finish = threading.Timer(0.5, other.rollback)
        finish.start()
        self.addCleanup(finish.join)
        self.assertEqual(self.one("PRAGMA journal_mode"), ("wal",))

    def test_the_change_to_wal_gives_up_in_the_end(self):
        self.about_to_change_to_wal()
        started = time.monotonic()
        with mock.patch.object(connector, "LOCK_WAIT_SECONDS", 0.3):
            with self.assertRaisesMessage(OperationalError, "locked"):
                self.db.ensure_connection()
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_the_database_and_its_wal_are_mode_0600(self):
        self.path.parent.mkdir()
        self.path.parent.chmod(0o755)
        before = os.umask(0o022)  # a usual one, which lets others read a new file
        self.addCleanup(os.umask, before)
        self.create_table()
        Thing.objects.using("scratch").bulk_create([thing()])
        for name in ("bunny.sqlite3", "bunny.sqlite3-wal", "bunny.sqlite3-shm"):
            with self.subTest(name):
                mode = stat.S_IMODE((self.path.parent / name).stat().st_mode)
                self.assertEqual(oct(mode), oct(0o600))


class UnreadableTests(DatabaseFileTestCase):
    def test_database_wal_and_backup_cannot_be_read_without_the_key(self):
        self.create_table()
        Thing.objects.using("scratch").bulk_create([thing(text=SECRET_TEXT)])
        copy = self.folder / "copy.sqlite3"
        self.db.connection.backup(self.open_keyed(copy))
        wal = Path(f"{self.path}-wal")

        # The text really is in there, and these really are the files that hold it.
        self.assertEqual(
            self.open_keyed(copy).execute("SELECT text FROM cipherdb_tests_thing").fetchone(),
            (SECRET_TEXT,),
        )
        for file in (self.path, wal, copy):
            with self.subTest(file.name):
                self.assertGreater(file.stat().st_size, 0)
                self.assertNotIn(SECRET_TEXT.encode(), file.read_bytes())

        def no_key(path):
            return sqlcipher.connect(path)

        def wrong_key(path):
            opened = sqlcipher.connect(path)
            opened.execute(f"""PRAGMA key = "x'{"cd" * 32}'" """)
            return opened

        for name, opener, error in (
            ("plain SQLite", sqlite3.connect, sqlite3.DatabaseError),
            ("SQLCipher with no key", no_key, sqlcipher.DatabaseError),
            ("SQLCipher with a wrong key", wrong_key, sqlcipher.DatabaseError),
        ):
            for file in (self.path, copy):
                with self.subTest(name, file=file.name):
                    opened = opener(file)
                    self.addCleanup(opened.close)
                    with self.assertRaisesMessage(error, "file is not a database"):
                        opened.execute("SELECT count(*) FROM sqlite_master")


class ManyAtOnceTests(DatabaseFileTestCase):
    def test_two_processes_with_four_threads_each_add_200_rows(self):
        self.create_table()
        command = [sys.executable, "-m", "cipherdb.tests.writer", str(self.path), "4", "25"]
        writers = [
            subprocess.Popen(
                command,
                cwd=settings.BASE_DIR,
                env={**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(2)
        ]
        for writer in writers:
            self.addCleanup(writer.kill)
        for writer in writers:
            self.assertEqual(writer.stdout.readline(), "ready\n")
        for writer in writers:  # both are loaded, so start them together
            writer.stdin.write("go\n")
            writer.stdin.flush()
        for writer in writers:
            _, errors = writer.communicate(timeout=120)
            self.assertEqual((writer.returncode, errors), (0, ""))
        self.assertEqual(Thing.objects.using("scratch").count(), 200)


class BackupTests(DatabaseFileTestCase):
    def setUp(self):
        super().setUp()
        self.create_table()
        Thing.objects.using("scratch").bulk_create(
            [thing(number, text=f"{SECRET_TEXT} {number} " + "x" * 500) for number in range(3000)]
        )

    def test_backup_into_a_keyed_file_finishes_while_another_thread_keeps_saving(self):
        stop = threading.Event()
        saved = threading.Semaphore(0)
        failures = []

        def keep_saving():
            connections["writer"] = writer = self.wrapper(self.path, "writer")
            try:
                while not stop.is_set():
                    Thing.objects.using("writer").bulk_create([thing()])
                    saved.release()
            except Exception as error:
                failures.append(error)
            finally:
                writer.close()
                del connections["writer"]

        thread = threading.Thread(target=keep_saving)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(stop.set)
        self.assertTrue(saved.acquire(timeout=30))

        copy = self.folder / "copy.sqlite3"
        target = self.open_keyed(copy)
        self.db.ensure_connection()
        self.db.connection.backup(target)

        while saved.acquire(blocking=False):
            pass
        self.assertTrue(saved.acquire(timeout=30), "the writer stopped saving")
        stop.set()
        thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(target.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(target.execute("PRAGMA cipher_integrity_check").fetchall(), [])
        count = target.execute("SELECT count(*) FROM cipherdb_tests_thing").fetchone()[0]
        self.assertGreater(count, 3000)

    def test_backup_into_a_file_with_no_key_is_refused(self):
        self.db.ensure_connection()
        keyed = self.open_keyed(self.folder / "keyed.sqlite3")
        self.db.connection.backup(keyed)  # the same backup works with a key
        self.assertEqual(
            keyed.execute("SELECT count(*) FROM cipherdb_tests_thing").fetchone(), (3000,)
        )

        folder = self.folder / "unkeyed"
        folder.mkdir()
        target = sqlcipher.connect(folder / "copy.sqlite3")
        self.addCleanup(target.close)
        with self.assertRaises(sqlcipher.OperationalError):
            self.db.connection.backup(target)
        target.close()
        for file in folder.iterdir():
            self.assertEqual(file.read_bytes(), b"", file.name)
