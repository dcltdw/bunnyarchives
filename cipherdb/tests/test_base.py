import datetime
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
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

    def wrapper(self, path, alias="scratch"):
        return connector.DatabaseWrapper({**connection.settings_dict, "NAME": str(path)}, alias)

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
