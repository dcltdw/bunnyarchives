"""Keeping and reading uploaded files, and forgetting those that nothing uses (files.store)."""

import datetime
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, connections, models, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.operations import AddField, AddIndex, CreateModel
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from sqlcipher3 import dbapi2 as sqlcipher

from bunnyarchives.keys import get_key
from core import tidy
from core.models import Role
from core.save import SYSTEM, Create, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from files import store
from files.models import FileBytes, StoredFile

SECRET = b"penicillin-allergy-of-ada@example.org " * 200
DAY = datetime.timedelta(days=1)


def files_path() -> Path:
    return Path(connections["files"].settings_dict["NAME"])


def raw(sql, params=None, alias="files"):
    with connections[alias].cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def wrote_something(when):
    """A save made at `when`, which is how the site knows its clock had got there."""
    with mock.patch("django.utils.timezone.now", return_value=when):
        save(Create(Role(name=f"Made Up {uuid.uuid4()}", tags=[])), by=SYSTEM)


class InUseTestCase(BunnyTransactionTestCase):
    """With a way of its own of saying which files are in use: those in `self.used`."""

    def setUp(self):
        self.used = []
        self.enterContext(mock.patch.object(store, "_users", []))
        store.add_user(lambda: list(self.used))


class KeepingTests(BunnyTransactionTestCase):
    def test_what_is_kept_is_read_back(self):
        kept = store.keep(SECRET)
        self.assertEqual(store.read(kept), SECRET)
        row = StoredFile.objects.get(pk=kept)
        self.assertEqual(row.size, len(SECRET))
        self.assertIsNone(row.unused_since)
        self.assertLess(timezone.now() - row.stored_at, datetime.timedelta(minutes=1))

    def test_the_bytes_are_in_a_table_of_their_own(self):
        # So that looking through the files, which the tidy does each day, reads none of them.
        kept = store.keep(SECRET)
        self.assertEqual(
            [field.column for field in StoredFile._meta.concrete_fields],
            ["id", "size", "sha256", "stored_at", "unused_since", "lost_at"],
        )
        self.assertEqual(bytes(FileBytes.objects.get(file_id=kept).data), SECRET)

    def test_if_the_bytes_cannot_be_written_nothing_is_kept(self):
        raw(
            "CREATE TEMP TRIGGER made_up BEFORE INSERT ON files_filebytes "
            "BEGIN SELECT RAISE(ABORT, 'made up'); END"
        )
        self.addCleanup(raw, "DROP TRIGGER made_up")
        with self.assertRaisesMessage(DatabaseError, "made up"):
            store.keep(SECRET)
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_one_with_no_bytes_is_damaged(self):
        kept = store.keep(SECRET)
        FileBytes.objects.all().delete()
        with self.assertLogs("files", "ERROR"), self.assertRaises(store.Damaged):
            store.read(kept)
        connections["files"].ensure_connection()
        self.assertEqual(store.damaged_in(connections["files"].connection), [str(kept)])

    def test_keeping_inside_a_transaction_on_the_main_database_is_refused(self):
        # It would hold off all saving for as long as the file takes to be written.
        with transaction.atomic(), self.assertRaisesMessage(RuntimeError, "outside it"):
            store.keep(SECRET)
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_each_is_kept_apart_even_if_the_same(self):
        self.assertNotEqual(store.keep(SECRET), store.keep(SECRET))

    def test_one_that_is_not_there_is_missing_and_logged(self):
        gone = uuid.uuid4()
        with self.assertLogs("files", "ERROR") as logs, self.assertRaises(store.Missing):
            store.read(gone)
        self.assertIn(str(gone), " ".join(logs.output))

    def test_one_whose_bytes_are_not_what_was_kept_is_refused_and_logged(self):
        for table, column, key, value in (
            ("files_filebytes", "data", "file_id", SECRET[:-1] + b"!"),
            ("files_storedfile", "size", "id", 1),
        ):
            with self.subTest(column):
                kept = store.keep(SECRET)
                raw(f"UPDATE {table} SET {column} = %s WHERE {key} = %s", [value, kept.hex])
                with self.assertLogs("files", "ERROR") as logs:
                    with self.assertRaises(store.Damaged) as refused:
                        store.read(kept)
                self.assertIsInstance(refused.exception, store.Missing)
                said = " ".join(logs.output)
                self.assertIn(str(kept), said)
                self.assertNotIn("penicillin", said + str(refused.exception))

    def test_the_damaged_ones_are_found_in_a_copy_of_the_database(self):
        good, bad = store.keep(b"good"), store.keep(b"bad")
        raw("UPDATE files_filebytes SET data = %s WHERE file_id = %s", [b"mad", bad.hex])
        connections["files"].ensure_connection()
        self.assertEqual(store.damaged_in(connections["files"].connection), [str(bad)])
        self.assertNotEqual(good, bad)

    def test_it_is_in_a_database_of_its_own(self):
        store.keep(SECRET)
        tables = {
            alias: set(connections[alias].introspection.table_names())
            for alias in ("default", "files")
        }
        for table in ("files_storedfile", "files_filebytes"):
            self.assertIn(table, tables["files"])
            self.assertNotIn(table, tables["default"])
        self.assertNotIn("people_person", tables["files"])
        self.assertNotIn("core_change", tables["files"])
        self.assertNotEqual(files_path(), Path(connection.settings_dict["NAME"]))

    def test_it_cannot_be_read_without_the_key(self):
        store.keep(SECRET)
        path = files_path()
        wal = Path(f"{path}-wal")
        text = b"penicillin-allergy"
        # It really is in there, and these really are the files that hold it.
        self.assertEqual(raw("SELECT count(*) FROM files_storedfile"), [(1,)])
        for file in (path, wal):
            with self.subTest(file.name):
                if file.exists():
                    self.assertNotIn(text, file.read_bytes())
        self.assertGreater(path.stat().st_size + wal.stat().st_size, len(SECRET))
        self.assertFalse(path.read_bytes().startswith(b"SQLite format 3"))

        def wrong_key(path):
            opened = sqlcipher.connect(path)
            opened.execute(f"""PRAGMA key = "x'{"cd" * 32}'" """)
            return opened

        for name, opener, error in (
            ("plain SQLite", sqlite3.connect, sqlite3.DatabaseError),
            ("no key", sqlcipher.connect, sqlcipher.DatabaseError),
            ("a wrong key", wrong_key, sqlcipher.DatabaseError),
        ):
            with self.subTest(name):
                opened = opener(path)
                self.addCleanup(opened.close)
                with self.assertRaisesMessage(error, "file is not a database"):
                    opened.execute("SELECT count(*) FROM sqlite_master")

    def test_nothing_of_it_can_reach_the_disk_unencrypted(self):
        # SQLCipher doesn't encrypt temporary files, so SQLite must make none.
        store.keep(SECRET)
        for pragma, expected in (("temp_store", 2), ("journal_mode", "wal")):
            with self.subTest(pragma):
                self.assertEqual(raw(f"PRAGMA {pragma}"), [(expected,)])

    def test_its_key_is_the_database_key_and_never_in_the_settings(self):
        options = settings.DATABASES["files"]["OPTIONS"]
        self.assertEqual(options["key_name"], "database")
        self.assertNotIn(get_key("database"), repr(settings.DATABASES))

    def test_only_the_files_app_goes_there(self):
        from django.db import router

        self.assertEqual(router.db_for_read(StoredFile), "files")
        self.assertEqual(router.db_for_write(StoredFile), "files")
        self.assertEqual(router.db_for_write(Role), "default")
        self.assertTrue(router.allow_migrate("files", "files"))
        self.assertFalse(router.allow_migrate("default", "files"))
        self.assertFalse(router.allow_migrate("files", "core"))
        self.assertTrue(router.allow_migrate("default", "core"))


class KeepingInATestTests(BunnyTestCase):
    """Each such test runs in a transaction of the test's own, which holds nobody up."""

    def test_keeping_works_and_is_still_refused_in_one_of_the_program_s(self):
        self.assertEqual(store.read(store.keep(SECRET)), SECRET)
        with transaction.atomic(), self.assertRaisesMessage(RuntimeError, "outside it"):
            store.keep(SECRET)


class MigrationTests(BunnyTransactionTestCase):
    def test_they_only_ever_add(self):
        # An update that goes back leaves the files as the newer version made them, so the
        # older one has to go on working with them: new tables, and new columns it can leave
        # out. SQLite would remake the whole table for a column with a default.
        loader = MigrationLoader(None, ignore_no_migrations=True)
        ours = [m for (app, _), m in loader.disk_migrations.items() if app == "files"]
        self.assertTrue(ours)
        for migration in ours:
            for operation in migration.operations:
                with self.subTest(migration.name, operation=operation.describe()):
                    self.assertIsInstance(operation, (CreateModel, AddField, AddIndex))
                    if isinstance(operation, AddField):
                        self.assertTrue(operation.field.null)
                        self.assertFalse(operation.field.unique)
                        self.assertFalse(operation.field.has_default())
                        self.assertIs(operation.field.db_default, models.NOT_PROVIDED)


class MigrateTests(BunnyTransactionTestCase):
    """Plain "manage.py migrate", as a server's bunny runs it, in a process of its own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name) / "data"
        self.main = self.data / "bunnyarchives.sqlite3"
        self.files = self.data / "bunnyarchives-files.sqlite3"

    def manage(self, *arguments, must_exist=False, ends=0):
        env = {
            name: value
            for name, value in os.environ.items()
            if name == "BUNNY_KEYS_FILE" or not name.startswith("BUNNY_")
        }
        env["BUNNY_DATA_DIR"] = str(self.data)
        if must_exist:
            env["BUNNY_DATABASE_MUST_EXIST"] = "1"
        done = subprocess.run(
            [sys.executable, "manage.py", *arguments],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(done.returncode, ends, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def shell(self, code, **how):
        return self.manage("shell", "-v", "0", "--no-imports", "-c", code, **how)

    def lose_the_files(self):
        for path in self.data.glob("bunnyarchives-files.sqlite3*"):
            path.unlink()

    def a_server_from_before_files(self):
        """A main database that has no file database and no record of one, on a set-up site."""
        self.manage("migrate", "-v", "0")
        self.shell(
            "from django.db import connection\n"
            "connection.cursor().execute(\"DELETE FROM django_migrations WHERE app = 'files'\")\n"
            "from first_run.testing import set_up_site\n"
            "set_up_site()\n"
        )
        self.lose_the_files()

    def tables(self, path):
        opened = sqlcipher.connect(path)
        try:
            opened.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
            return {row[0] for row in opened.execute("SELECT name FROM sqlite_master")}
        finally:
            opened.close()

    def test_migrate_makes_it(self):
        self.manage("migrate", "-v", "0")
        self.assertIn("files_storedfile", self.tables(self.files))
        self.assertNotIn("people_person", self.tables(self.files))
        self.assertIn("people_person", self.tables(self.main))
        self.assertNotIn("files_storedfile", self.tables(self.main))
        for path in (self.main, self.files):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path.name)
        # And again, as every later update does.
        self.manage("migrate", "-v", "0", must_exist=True)

    def test_migrate_makes_it_on_a_server_from_before_files(self):
        # Such a server has the main database, and makes no database again by itself.
        self.a_server_from_before_files()
        self.manage("migrate", "-v", "0", must_exist=True)
        self.assertIn("files_storedfile", self.tables(self.files))

    def test_a_first_update_cut_off_anywhere_can_be_run_again(self):
        # Killed as the change is noted: in the main database, then in the file one.
        for alias in ("default", "files"):
            with self.subTest(alias):
                self.data = self.data.with_name(f"cut-off-{alias}")
                self.main = self.data / "bunnyarchives.sqlite3"
                self.files = self.data / "bunnyarchives-files.sqlite3"
                self.a_server_from_before_files()
                self.shell(
                    "import os\n"
                    "from django.core.management import call_command\n"
                    "from django.db.migrations.recorder import MigrationRecorder\n"
                    "real = MigrationRecorder.record_applied\n"
                    "def die(self, app, name):\n"
                    f"    if app == 'files' and self.connection.alias == '{alias}':\n"
                    "        os._exit(9)\n"
                    "    real(self, app, name)\n"
                    "MigrationRecorder.record_applied = die\n"
                    "call_command('migrate', verbosity=0)\n",
                    must_exist=True,
                    ends=9,
                )
                self.manage("migrate", "-v", "0", must_exist=True)
                self.assertIn("files_filebytes", self.tables(self.files))

    def test_one_lost_from_a_server_that_is_set_up_is_not_made_again(self):
        self.a_server_from_before_files()
        self.manage("migrate", "-v", "0", must_exist=True)
        # A document that names a file, which the site says is in use as it starts.
        self.shell(
            "from core.save import SYSTEM, Create, save\n"
            "from files import store\n"
            "from writing.models import Document\n"
            "kept = store.keep(b'%PDF- made up')\n"
            "save(Create(Document(title='Made up', file_id=kept)), by=SYSTEM)\n",
            must_exist=True,
        )
        self.lose_the_files()
        said = self.manage("migrate", "-v", "0", must_exist=True, ends=1)
        self.assertIn("sudo bunny restore --replace", said)
        self.assertFalse(self.files.exists())

    def test_migrate_brings_an_older_file_database_up_to_date(self):
        self.manage("migrate", "-v", "0")
        opened = sqlcipher.connect(self.files)
        opened.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
        opened.execute("DROP TABLE files_filebytes")
        opened.execute("DROP TABLE files_storedfile")
        opened.execute("DELETE FROM django_migrations WHERE app = 'files'")
        opened.commit()
        opened.close()
        self.manage("migrate", "-v", "0", must_exist=True)
        self.assertIn("files_storedfile", self.tables(self.files))


class LostCase(BunnyTransactionTestCase):
    """The file database gone, on a server (must_exist), with "manage.py migrate" run."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "bunnyarchives-files.sqlite3"
        files = connections["files"]
        files.close()
        self.enterContext(mock.patch.dict(files.settings_dict, NAME=str(self.path)))
        self.enterContext(mock.patch.dict(files.settings_dict["OPTIONS"], must_exist=True))
        self.addCleanup(files.close)  # before the names are put back
        self.used = []
        self.enterContext(mock.patch.object(store, "_users", []))

    def say_what_is_in_use(self):
        store.add_user(lambda: list(self.used))

    def make_one_without_tables(self):
        opened = sqlcipher.connect(self.path)
        opened.execute(f"""PRAGMA key = "x'{get_key("database")}'" """)
        opened.execute("PRAGMA journal_mode=WAL")
        opened.execute("CREATE TABLE made_up (at)")
        opened.execute("DROP TABLE made_up")
        opened.commit()
        opened.close()
        self.assertGreater(self.path.stat().st_size, 0)

    def assert_refused(self):
        before = self.path.read_bytes() if self.path.exists() else None
        with self.assertRaises(CommandError) as refused:
            call_command("migrate", verbosity=0)
        said = str(refused.exception)
        for part in (str(self.path), "whoever writes the program", "sudo bunny restore --replace"):
            self.assertIn(part, said)
        connections["files"].close()
        # Still gone, or still as it was.
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)

    def assert_made(self):
        call_command("migrate", verbosity=0)
        self.assertIs(connections["files"].settings_dict["OPTIONS"]["must_exist"], True)
        kept = store.keep(b"made up")
        self.assertEqual(store.read(kept), b"made up")


class LostTests(LostCase):
    """On a site that is set up."""

    def test_a_lost_file_database_is_not_quietly_replaced(self):
        self.say_what_is_in_use()
        self.used = [uuid.uuid4()]
        for name, before in (("gone", None), ("emptied", b"")):
            with self.subTest(name):
                if before is not None:
                    self.path.write_bytes(before)
                self.assert_refused()
        with self.assertRaisesMessage(Exception, "no database"):
            store.read(self.used[0])

    def test_nor_when_there_is_nothing_to_say_what_is_in_use(self):
        self.assert_refused()

    def test_one_without_its_tables_is_missing_too(self):
        self.say_what_is_in_use()
        self.used = [uuid.uuid4()]
        self.make_one_without_tables()
        self.assert_refused()

    def test_reading_from_a_lost_one_does_not_make_it_pass_for_there(self):
        # Without must_exist, as on a developer's computer, reading makes an empty file.
        self.say_what_is_in_use()
        self.used = [uuid.uuid4()]
        with mock.patch.dict(connections["files"].settings_dict["OPTIONS"], must_exist=False):
            with self.assertRaises(DatabaseError):
                store.read(self.used[0])
            connections["files"].close()
            self.assertTrue(self.path.exists())
            self.assert_refused()

    def test_if_what_is_in_use_cannot_be_found_out_none_is_made(self):
        def broken():
            raise RuntimeError("the documents can't be read")

        store.add_user(broken)
        with self.assertRaisesMessage(RuntimeError, "can't be read"):
            call_command("migrate", verbosity=0)
        self.assertFalse(self.path.exists())

    def test_one_that_nothing_names_a_file_in_is_made(self):
        self.say_what_is_in_use()
        self.assert_made()


class LostBeforeSetupTests(LostCase):
    """An install cut off before the site was set up holds no files, and must be able to end."""

    set_up_site = False

    def test_it_is_made(self):
        self.assert_made()

    def test_one_without_its_tables_is_brought_up_to_date(self):
        self.make_one_without_tables()
        self.assert_made()


class ForgettingTests(InUseTestCase):
    def setUp(self):
        super().setUp()
        self.start = timezone.now()
        wrote_something(self.start)

    def keep(self, days_ago=10, data=b"made up"):
        with mock.patch("django.utils.timezone.now", return_value=self.start - days_ago * DAY):
            return store.keep(data)

    def kept(self):
        return set(StoredFile.objects.values_list("pk", flat=True))

    def tidy_at(self, when, *, wrote=True):
        """A tidy at `when`, on a site where something has been saved just before."""
        if wrote:
            wrote_something(when)
        return store.forget_unused(when)

    def test_only_unused_files_are_forgotten(self):
        used, unused, new = self.keep(), self.keep(), self.keep(days_ago=0)
        self.used = [used]
        self.assertEqual(self.tidy_at(self.start), 0)  # seen unused for the first time
        self.assertEqual(self.tidy_at(self.start + DAY / 2), 0)  # never one under a day old
        self.assertEqual(self.kept(), {used, unused, new})
        self.assertEqual(self.tidy_at(self.start + DAY * 1.5), 2)
        self.assertEqual(self.kept(), {used})

    def test_one_stored_less_than_a_day_ago_is_never_forgotten(self):
        new = self.keep(days_ago=0)
        StoredFile.objects.filter(pk=new).update(unused_since=self.start - 5 * DAY)
        self.assertEqual(self.tidy_at(self.start + DAY / 2), 0)
        self.assertEqual(self.kept(), {new})

    def test_a_file_that_stops_being_used_is_kept_for_a_day_so_a_backup_still_has_it(self):
        # Stored long ago, and used until just now: a backup may have copied the main
        # database, which names it, and not yet this one.
        was_used = self.keep(days_ago=100)
        self.used = [was_used]
        self.tidy_at(self.start)
        self.used = []
        for later in (DAY / 24, DAY / 2):
            self.assertEqual(self.tidy_at(self.start + later), 0)
        self.assertEqual(self.kept(), {was_used})
        # Only once it has been seen unused for over a day.
        self.assertEqual(self.tidy_at(self.start + DAY / 24 + DAY), 0)
        self.assertEqual(self.tidy_at(self.start + DAY / 24 + DAY * 1.01), 1)

    def test_looking_and_marking_never_touch_the_bytes(self):
        used, unused = self.keep(), self.keep()
        self.used = [used]
        wrote_something(self.start)
        with CaptureQueriesContext(connections["files"]) as marking:
            self.assertEqual(store.forget_unused(self.start), 0)
        self.assertIsNotNone(StoredFile.objects.get(pk=unused).unused_since)
        self.used = [used, unused]
        with CaptureQueriesContext(connections["files"]) as unmarking:
            self.assertEqual(store.forget_unused(self.start), 0)
        said = " ".join(query["sql"] for query in [*marking, *unmarking])
        self.assertIn("files_storedfile", said)  # the control: these are the queries
        self.assertNotIn("files_filebytes", said)

    def test_the_bytes_go_with_the_file(self):
        used, _ = self.keep(data=b"used"), self.keep(data=b"unused")
        self.used = [used]
        self.tidy_at(self.start)
        self.assertEqual(self.tidy_at(self.start + 2 * DAY), 1)
        self.assertEqual([row.file_id for row in FileBytes.objects.all()], [used])

    def test_the_file_and_its_bytes_go_together_or_not_at_all(self):
        kept = self.keep()
        self.tidy_at(self.start)
        raw(
            "CREATE TEMP TRIGGER made_up BEFORE DELETE ON files_storedfile "
            "BEGIN SELECT RAISE(ABORT, 'made up'); END"
        )
        self.addCleanup(raw, "DROP TRIGGER made_up")
        with self.assertRaises(tidy.Kept):
            self.tidy_at(self.start + 2 * DAY)
        self.assertEqual(store.read(kept), b"made up")

    def test_one_used_again_is_counted_afresh(self):
        again = self.keep()
        self.tidy_at(self.start)
        self.used = [again]
        self.tidy_at(self.start + DAY / 2)
        self.assertIsNone(StoredFile.objects.get(pk=again).unused_since)
        self.used = []
        self.assertEqual(self.tidy_at(self.start + DAY * 2), 0)
        self.assertEqual(self.tidy_at(self.start + DAY * 3.5), 1)

    def test_with_no_way_of_saying_what_is_in_use_nothing_is_forgotten(self):
        # An app that failed to load must not look like "nothing is in use".
        kept = self.keep()
        with mock.patch.object(store, "_users", []):
            self.assertEqual(self.tidy_at(self.start), 0)
            self.assertEqual(self.tidy_at(self.start + 30 * DAY), 0)
        self.assertIsNone(StoredFile.objects.get(pk=kept).unused_since)

    def test_if_one_way_of_saying_fails_nothing_is_forgotten(self):
        kept = self.keep()
        self.tidy_at(self.start)

        def broken():
            raise RuntimeError("made up secret in the message")

        store.add_user(broken)
        with self.assertRaises(tidy.Kept) as said:
            self.tidy_at(self.start + 30 * DAY)
        self.assertIn("RuntimeError", str(said.exception))
        self.assertNotIn("made up secret", str(said.exception))
        self.assertEqual(self.kept(), {kept})

    def test_a_clock_that_jumps_ahead_does_not_forget_early(self):
        kept = self.keep()
        self.tidy_at(self.start)
        # Nothing has been saved since: only this machine's clock says that a year has passed.
        self.assertEqual(self.tidy_at(self.start + 365 * DAY, wrote=False), 0)
        self.assertEqual(self.kept(), {kept})

    def test_one_marked_while_the_clock_was_ahead_is_marked_again(self):
        kept = self.keep()
        self.tidy_at(self.start + 365 * DAY, wrote=False)
        self.tidy_at(self.start + DAY / 2)  # the clock put right
        since = StoredFile.objects.get(pk=kept).unused_since
        self.assertLess(since, self.start + DAY)
        self.assertEqual(self.tidy_at(self.start + DAY * 2), 1)

    def test_a_clock_behind_the_last_save_marks_nothing(self):
        kept = self.keep()
        self.assertEqual(self.tidy_at(self.start - 20 * DAY, wrote=False), 0)
        self.assertIsNone(StoredFile.objects.get(pk=kept).unused_since)

    def test_nothing_goes_while_the_clock_is_behind_the_last_save(self):
        kept = self.keep()
        StoredFile.objects.update(unused_since=self.start - 20 * DAY)
        self.assertEqual(self.tidy_at(self.start - 5 * DAY, wrote=False), 0)
        self.assertEqual(self.kept(), {kept})

    def test_if_the_database_cannot_be_read_it_says_so(self):
        self.keep()
        raw("ALTER TABLE files_storedfile RENAME TO elsewhere")
        self.addCleanup(raw, "ALTER TABLE elsewhere RENAME TO files_storedfile")
        with self.assertRaisesMessage(tidy.Kept, "uploaded files"):
            self.tidy_at(self.start)

    def test_thousands_are_dealt_with_in_one_run(self):
        # More than one statement's worth (store._BATCH).
        with mock.patch.object(store, "_BATCH", 2):
            for number in range(5):
                self.keep()
            self.tidy_at(self.start)
            self.assertEqual(self.tidy_at(self.start + 2 * DAY), 5)
        self.assertEqual(self.kept(), set())

    def test_the_daily_tidy_does_it(self):
        self.keep()
        self.tidy_at(self.start)
        wrote_something(self.start + 2 * DAY)
        done = dict(tidy.run(self.start + 2 * DAY))
        self.assertEqual(done["Unused files"], 1)
