"""The second database, which holds the files (files): copied, backed up, restored and kept
along with the main one. Losing or mismatching either loses people's work.

Those that need restic are skipped without it, unless BUNNY_NEED_TOOLS=1.
"""

import datetime
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from unittest import mock

from django.db import connection, connections
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from cipherdb.base import open_file
from core import tidy
from core.models import Role
from core.save import SYSTEM, Create, save
from core.testing import BunnyTransactionTestCase
from files import store
from operations import backup, copy, restore
from operations.backup import BackupFailed, back_up, last_good, newest_copies
from operations import copy as operations_copy
from operations.copy import BadCopy, CopyFailed, check_copy, check_live, copy_database
from operations.tests import test_restore, test_tidy
from operations.tests.test_backup import DATABASE, BackupTestCase, at

FILES = "bunnyarchives-files.sqlite3"


def in_copy(path, statement):
    opened = open_file(path, "database", read_only=True)
    try:
        return opened.execute(statement).fetchall()
    finally:
        opened.close()


def ids_in(path) -> set:
    return {str(uuid.UUID(row[0])) for row in in_copy(path, "SELECT id FROM files_storedfile")}


def spoil(file_id):
    """Change the bytes kept, and nothing else, as damage that SQLite can't see would."""
    with connections["files"].cursor() as cursor:
        cursor.execute(
            "UPDATE files_filebytes SET data = %s WHERE file_id = %s", [b"changed", file_id.hex]
        )


class CopyTests(BunnyTransactionTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.target = self.folder / "copy.sqlite3"
        self.kept = store.keep(b"made up notes of ada@example.org " * 300)
        save(Create(Role(name="Made Up", tags=[])), by=SYSTEM)

    def path(self, alias):
        return Path(connections[alias].settings_dict["NAME"])

    def test_the_file_database_is_copied_and_checked_like_the_main_one(self):
        copy_database(self.target, "files")
        check_copy(self.target, "files")
        self.assertEqual(ids_in(self.target), {str(self.kept)})
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"made up notes", self.target.read_bytes())

    def test_one_database_is_not_taken_for_the_other(self):
        for copied, wanted in (("files", "default"), ("default", "files")):
            with self.subTest(wanted):
                copy_database(self.target, copied)
                why = "lacks our tables" if wanted == "files" else "of uploaded files"
                with self.assertRaisesMessage(BadCopy, why):
                    check_copy(self.target, wanted)
                with self.assertRaisesMessage(BadCopy, why):
                    check_live(self.path(copied), wanted)

    def test_neither_database_is_written_over_by_a_copy_of_the_other(self):
        for copied, other in (("default", "files"), ("files", "default")):
            for ending in ("", "-wal"):
                with self.subTest(copied, ending=ending):
                    target = Path(f"{self.path(other)}{ending}")
                    with self.assertRaisesMessage(CopyFailed, "is the database itself"):
                        copy_database(target, copied)
        self.assertEqual(store.read(self.kept), b"made up notes of ada@example.org " * 300)

    def test_a_file_that_is_not_as_it_was_kept_makes_the_database_in_use_bad(self):
        check_live(self.path("files"), "files")
        spoil(self.kept)
        with self.assertRaises(BadCopy) as bad:
            check_live(self.path("files"), "files")
        self.assertIn(str(self.kept), str(bad.exception))
        self.assertNotIn("changed", str(bad.exception))


class BothBackedUpTests(BackupTestCase):
    """With the real restic."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(restore, "RETRY_PAUSE_SECONDS", 0))
        self.kept = store.keep(b"made up notes")
        self.sql("CREATE TABLE named (file text)")
        self.addCleanup(self.sql, "DROP TABLE named")
        self.name(self.kept)

    def name(self, file_id):
        """As a document will: the file is kept first, and then the main database names it."""
        self.sql("INSERT INTO named VALUES (%s)", [str(file_id)])

    def named(self, path):
        return {row[0] for row in in_copy(path, "SELECT file FROM named")}

    def newest(self, into="fetched"):
        snapshot = next(iter(newest_copies()))
        return self.fetched(snapshot, into)

    def find(self):
        work = self.folder / "work"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        return restore.find_backup(work)

    def send(self, day, names, change=lambda folder: None):
        """A backup of the test's own making, holding copies of what is here now."""
        folder = self.folder / f"sent-{day}"
        folder.mkdir()
        for name in names:
            copy_database(folder / name, backup.ALIASES[name])
        change(folder)
        give_up = time.monotonic() + 120
        repository = backup._set_to_write(str(self.storage), at(day).date(), give_up)
        backup._send(repository, folder, list(names), at(day), give_up)
        backup._note_as_ours(str(self.storage))  # this server's, as one of the hourly ones is

    def before_files(self, folder):
        """Makes the main database in `folder` one from before there were files."""
        opened = open_file(folder / DATABASE, "database")
        try:
            opened.execute("DELETE FROM django_migrations WHERE app = 'files'")
            opened.commit()
            opened.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            opened.close()

    def test_neither_passes_for_the_other_in_a_backup(self):
        real = operations_copy._copy_bytes
        main, files = (connections[alias].settings_dict["NAME"] for alias in backup.ALIASES.values())
        for wanted, other in ((main, files), (files, main)):
            with self.subTest(wanted):

                def the_other(pairs, wanted=wanted, other=other):
                    if str(pairs[0][0]) == str(wanted):
                        pairs = [
                            (str(source).replace(str(wanted), str(other)), target)
                            for source, target in pairs
                        ]
                    real(pairs)

                with mock.patch.object(operations_copy, "_copy_bytes", the_other):
                    with self.assertRaises(BadCopy):
                        back_up(at(1))
                self.assertIsNone(last_good())

    def test_neither_passes_for_the_other_in_a_restore(self):
        for number, (there, other) in enumerate(((DATABASE, FILES), (FILES, DATABASE))):
            with self.subTest(there):
                folder = self.folder / f"swapped-{number}"
                folder.mkdir()
                for name in (DATABASE, FILES):
                    copy_database(folder / name, backup.ALIASES[name])
                self.assertEqual(backup.check_fetched(folder), (DATABASE, FILES))
                shutil.copy(folder / other, folder / there)
                with self.assertRaises(BadCopy):
                    backup.check_fetched(folder)

    def test_a_backup_holds_both(self):
        # The main one is copied first, so that every file it names is in the other: one
        # kept and named between the two copies is not named in the backup, and one named
        # before the first is in the second.
        real, copied, later = backup.copy_database, [], []

        def then_another(target, database="default"):
            real(target, database)
            copied.append(database)
            if database == "default":
                later.append(store.keep(b"kept between the two copies"))
                self.name(later[0])

        with mock.patch.object(backup, "copy_database", then_another):
            back_up(at(1))
        self.assertEqual(copied, ["default", "files"])
        into = self.newest()
        self.assertEqual(
            sorted(path.name for path in into.iterdir()),
            ["Caddyfile", FILES, DATABASE, "site.env"],
        )
        for name, alias in ((DATABASE, "default"), (FILES, "files")):
            check_copy(into / name, alias)
        self.assertEqual(self.named(into / DATABASE), {str(self.kept)})
        self.assertLessEqual(self.named(into / DATABASE), ids_in(into / FILES))
        self.assertEqual(ids_in(into / FILES), {str(self.kept), str(later[0])})
        self.assertEqual(last_good(), at(1))

    def test_a_file_that_stops_being_used_while_a_backup_is_made_is_in_it(self):
        with connections["files"].cursor() as cursor:
            cursor.execute(
                "UPDATE files_storedfile SET stored_at = %s", ["2026-01-02 00:00:00"]
            )
        used = [self.kept]
        save(Create(Role(name="Made Up", tags=[])), by=SYSTEM)
        real = backup.copy_database

        def then_it_is_dropped(target, database="default"):
            real(target, database)
            if database == "default":
                used.clear()
                self.assertEqual(store.forget_unused(timezone.now()), 0)

        with (
            mock.patch.object(store, "_users", []),
            mock.patch.object(backup, "copy_database", then_it_is_dropped),
        ):
            store.add_user(lambda: list(used))
            back_up(at(1))
        into = self.newest()
        self.assertLessEqual(self.named(into / DATABASE), ids_in(into / FILES))

    def test_with_no_file_database_there_is_no_backup(self):
        # Never one of the main database alone: it would take the place of one that has both.
        files = connections["files"]
        files.close()
        gone = self.data / "no-such-file.sqlite3"
        with mock.patch.dict(files.settings_dict, NAME=str(gone)):
            with self.assertRaisesMessage(CopyFailed, "There is no database"):
                back_up(at(1))
        self.assertFalse(gone.exists())
        self.assertIsNone(last_good())
        self.assertEqual(list(newest_copies()), [])

    def test_a_file_not_as_it_was_kept_is_stored_but_does_not_count_as_good(self):
        spoil(self.kept)
        with self.assertRaises(BackupFailed) as failed:
            back_up(at(1))
        said = str(failed.exception)
        for part in ("stored", "doesn't count as good", str(self.kept)):
            self.assertIn(part, said)
        self.assertIsNone(last_good())
        # The main database is still backed up, and everything in it can be had.
        into = self.newest()
        self.assertEqual(self.named(into / DATABASE), {str(self.kept)})

    def assert_stored_but_not_good(self, *words):
        with self.assertRaises(BackupFailed) as failed:
            back_up(at(2))
        said = str(failed.exception)
        for part in ("stored", "doesn't count as good", *words):
            self.assertIn(part, said)
        self.assertEqual(last_good(), at(1))
        self.assertEqual(next(newest_copies()).day, datetime.date(2026, 3, 2))

    def test_a_file_in_use_that_is_not_in_the_backup_does_not_count_as_good(self):
        # As when the file database has been replaced by an older one.
        back_up(at(1))
        gone = uuid.uuid4()
        with mock.patch.object(store, "_users", []):
            store.add_user(lambda: [self.kept, gone])
            self.assert_stored_but_not_good(str(gone))

    def test_if_what_is_in_use_cannot_be_asked_the_backup_does_not_count(self):
        back_up(at(1))

        def broken():
            raise RuntimeError("made up secret in the message")

        with mock.patch.object(store, "_users", []):
            store.add_user(broken)
            with self.assertRaises(BackupFailed) as failed:
                back_up(at(2))
        said = str(failed.exception)
        self.assertIn("RuntimeError", said)
        self.assertNotIn("made up secret", said)
        self.assertEqual(last_good(), at(1))
        self.assertEqual(next(newest_copies()).day, datetime.date(2026, 3, 2))

    def test_what_is_in_use_is_asked_before_the_main_database_is_copied(self):
        # Asked later, a file added meanwhile would look lost.
        order = []
        real = backup.copy_database

        def copying(target, database="default"):
            order.append(database)
            real(target, database)

        def in_use():
            order.append("asked")
            return [self.kept]

        with mock.patch.object(store, "_users", []):
            store.add_user(in_use)
            with mock.patch.object(backup, "copy_database", copying):
                back_up(at(1))
        self.assertEqual(order, ["asked", "default", "files"])
        self.assertEqual(last_good(), at(1))

    def test_once_a_damaged_one_is_given_up_backups_count_again(self):
        back_up(at(1))
        spoil(self.kept)
        with mock.patch.object(store, "_users", []):
            store.add_user(lambda: [self.kept])
            with self.assertRaisesMessage(BackupFailed, "accept_lost_file"):
                back_up(at(2))
            store.give_up(self.kept)
            back_up(at(3))
        self.assertEqual(last_good(), at(3))
        check_live(connections["files"].settings_dict["NAME"], "files")

    def test_a_damaged_file_database_makes_the_backup_bad(self):
        back_up(at(1))

        def ruin(folder):
            (folder / FILES).write_bytes(b"not a database" * 100)

        self.send(3, backup.BACKED_UP, ruin)
        found = self.find()
        self.assertEqual(found.snapshot.made_at, at(1))
        self.assertEqual(found.names, backup.BACKED_UP)
        self.assertIn(f"{at(3):%Y-%m-%d %H:%M}", " ".join(found.skipped))
        self.assertIn("damaged", " ".join(found.skipped))

    def test_a_backup_without_the_files_it_should_hold_is_bad(self):
        back_up(at(1))
        self.send(3, [DATABASE])  # from a site that has files, and without them
        found = self.find()
        self.assertEqual(found.snapshot.made_at, at(1))
        self.assertIn(f"{at(3):%Y-%m-%d %H:%M}", " ".join(found.skipped))

    def test_one_with_the_wrong_database_under_the_name_is_bad(self):
        back_up(at(1))

        def twice_the_main_one(folder):
            shutil.copyfile(folder / DATABASE, folder / FILES)

        self.send(3, backup.BACKED_UP, twice_the_main_one)
        self.assertEqual(self.find().snapshot.made_at, at(1))

    def test_a_backup_from_before_files_still_restores(self):
        self.send(3, [DATABASE], self.before_files)
        found = self.find()
        self.assertEqual((found.snapshot.made_at, found.skipped), (at(3), ()))
        self.assertEqual(found.names, (DATABASE,))

    def test_the_day_after_the_update_yesterdays_backup_still_passes(self):
        self.send(1, [DATABASE], self.before_files)
        back_up(at(2))
        self.assertEqual(last_good(), at(2))

    def test_yesterdays_backup_with_a_damaged_file_database_is_found_out(self):
        def ruin(folder):
            (folder / FILES).write_bytes(b"not a database" * 100)

        self.send(1, backup.BACKED_UP, ruin)
        with self.assertRaisesMessage(BackupFailed, "couldn't be fetched and opened"):
            back_up(at(2))


class PutBothInPlaceTests(SimpleTestCase):
    """`restore.put_in_place` with two made-up databases: neither old one is lost."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.main = self.folder / DATABASE
        self.files = self.folder / FILES
        self.before = self.folder / "before-restore"

    def old_ones(self):
        for path in (self.main, self.files):
            path.write_bytes(f"the old {path.name}".encode())
            Path(f"{path}-wal").write_bytes(f"latest of {path.name}".encode())
            Path(f"{path}-shm").write_bytes(b"an index")

    def put(self, *, files=True):
        new = []
        for path in (self.main, self.files):
            fetched = self.folder / f"fetched-{path.name}"
            fetched.write_bytes(f"the restored {path.name}".encode())
            new.append(fetched)
        restore.put_in_place(
            new[0], self.main, self.before, also=[(new[1] if files else None, self.files)]
        )

    def kept(self, name):
        return [path.read_bytes() for path in sorted(self.before.rglob(name))]

    def failing(self, name, turn):
        """`os.<name>` failing, as on a full disk, the `turn`th time."""
        real, calls = getattr(os, name), []

        def fail(*args, **kwargs):
            calls.append(1)
            if len(calls) == turn:
                raise OSError(28, "No space left on device")
            return real(*args, **kwargs)

        return mock.patch.object(os, name, fail)

    def test_a_failure_while_replacing_is_said_to_be_part_way(self):
        for turn in (1, 2):
            with self.subTest(turn):
                shutil.rmtree(self.before, ignore_errors=True)
                self.old_ones()
                with self.failing("replace", turn):
                    with self.assertRaisesMessage(restore.PartDone, "No space left"):
                        self.put()

    def test_a_failure_while_keeping_replaces_nothing_and_leaves_no_half_folder(self):
        # With a -wal beside each, they are copied: four files.
        for turn in (1, 3):
            with self.subTest(turn):
                self.old_ones()
                real, calls = shutil.copyfile, []

                def fail(*args, turn=turn):
                    calls.append(1)
                    if len(calls) == turn:
                        raise OSError(28, "No space left on device")
                    return real(*args)

                with mock.patch.object(shutil, "copyfile", fail):
                    with self.assertRaises(OSError):
                        self.put()
                self.assertEqual(list(self.before.iterdir()), [])
                for path in (self.main, self.files):
                    self.assertEqual(path.read_bytes(), f"the old {path.name}".encode())

    def test_the_room_to_set_them_aside_is_counted(self):
        for path in (self.main, self.files):
            path.write_bytes(b"x" * 1000)
        databases = [self.main, self.files, self.folder / "not-there"]
        # With nothing beside it, one is kept by a second name, which takes no room.
        self.assertEqual(restore.room_to_set_aside(databases), 0)
        Path(f"{self.files}-wal").write_bytes(b"y" * 10)
        self.assertEqual(restore.room_to_set_aside(databases), 1010)
        Path(f"{self.main}-journal").write_bytes(b"z" * 5)
        self.assertEqual(restore.room_to_set_aside(databases), 2015)

    def test_both_old_ones_go_into_one_folder(self):
        self.old_ones()
        self.put()
        (aside,) = self.before.iterdir()
        for path in (self.main, self.files):
            self.assertEqual(path.read_bytes(), f"the restored {path.name}".encode())
            self.assertFalse(Path(f"{path}-wal").exists())
            self.assertFalse(Path(f"{path}-shm").exists())
            self.assertEqual((aside / path.name).read_bytes(), f"the old {path.name}".encode())
            self.assertEqual(
                (aside / f"{path.name}-wal").read_bytes(), f"latest of {path.name}".encode()
            )

    def test_with_no_new_one_the_old_one_is_only_set_aside(self):
        self.old_ones()
        self.put(files=False)
        self.assertFalse(self.files.exists())
        self.assertFalse(Path(f"{self.files}-wal").exists())
        self.assertEqual(self.kept(FILES), [f"the old {FILES}".encode()])

    def test_with_only_the_file_database_there_it_is_set_aside_too(self):
        self.files.write_bytes(b"the old files")
        self.put()
        self.assertEqual(self.kept(FILES), [b"the old files"])
        self.assertTrue(self.main.is_file())

    def test_cut_off_at_any_step_and_run_again(self):
        for step in ("link", "replace", "unlink", "chmod", "fsync", "open"):
            for turn in range(1, 9):
                with self.subTest(step, turn=turn):
                    shutil.rmtree(self.before, ignore_errors=True)
                    self.old_ones()
                    real, calls = getattr(os, step), []

                    def cut(*args, real=real, calls=calls, turn=turn, **kwargs):
                        calls.append(1)
                        if len(calls) == turn:
                            raise KeyboardInterrupt
                        return real(*args, **kwargs)

                    with mock.patch.object(os, step, cut):
                        try:
                            self.put()
                        except KeyboardInterrupt:
                            pass
                    # Whatever happened, both old ones are somewhere.
                    for path in (self.main, self.files):
                        here = [*self.kept(path.name)]
                        if path.exists():
                            here.append(path.read_bytes())
                        self.assertIn(f"the old {path.name}".encode(), here)
                    self.put()
                    for path in (self.main, self.files):
                        self.assertEqual(
                            path.read_bytes(), f"the restored {path.name}".encode()
                        )
                        self.assertIn(
                            f"latest of {path.name}".encode(), self.kept(f"{path.name}-wal")
                        )


class RestoreBothTests(test_restore.ASiteOfItsOwn):
    """`manage.py`'s commands, as `bunny restore` runs them, each in a process of its own."""

    def setUp(self):
        super().setUp()
        self.files = self.data / FILES

    def keep(self, words):
        said = self.python(f"from files import store; print(store.keep({words!r}.encode()))")
        return said.split()[-1]

    def kept(self, file_id):
        said = self.python(
            "from files import store\n"
            f"try:\n    print('IS holds', store.read({file_id!r}).decode())\n"
            "except store.Missing:\n    print('IS missing')\n"
        )
        # A file that isn't there is logged too, and what is logged comes after.
        (line,) = [line for line in said.splitlines() if line.startswith("IS ")]
        return line.removeprefix("IS ")

    def a_site_with_a_file_in_a_backup(self):
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        first = self.keep("the first file")
        self.assertIn("Backed up.", self.manage("backup"))
        return first

    def aside(self):
        (folder,) = (self.data / "before-restore").iterdir()
        return folder

    def restore_with(self, patch):
        """restore_backup --replace, in a process with `patch` run first. It must fail."""
        code = f"{patch}\nfrom django.core.management import call_command\n"
        code += "call_command('restore_backup', replace=True)\n"
        return self.manage("shell", "-v", "0", "-c", code, expect=1, typed="restore\n")

    def test_an_error_between_the_two_is_not_said_to_have_replaced_nothing(self):
        first = self.a_site_with_a_file_in_a_backup()
        said = self.restore_with(
            "import os\n"
            "real = os.replace\n"
            "def replace(new, path):\n"
            f"    if str(path) == {str(self.files)!r}:\n"
            "        raise OSError(5, 'made up')\n"
            "    return real(new, path)\n"
            "os.replace = replace\n"
        )
        self.assertNotIn("Nothing was replaced", said)
        for part in ("stopped part way", "made up", "before-restore", "sudo bunny restore"):
            self.assertIn(part, said)
        self.assertTrue((self.data / "restore-unfinished").exists())
        self.manage("restore_backup", typed="restore\n")
        self.assertEqual(self.kept(first), "holds the first file")

    def test_a_restore_wants_room_for_what_it_sets_aside(self):
        self.a_site_with_a_file_in_a_backup()
        said = self.restore_with(
            "from operations import restore\n"
            "restore.room_to_set_aside = lambda databases: 10**15\n"
        )
        self.assertIn("too little room", said)
        self.assertIn("Nothing was replaced", said)
        self.assertFalse((self.data / "before-restore").exists())

    def test_restoring_puts_both_back(self):
        first = self.a_site_with_a_file_in_a_backup()
        later = self.keep("a later file")
        said = self.manage("restore_backup", "--replace", typed="restore\n")
        self.assertIn("The backup is in place.", said)
        self.assertEqual(self.kept(first), "holds the first file")
        self.assertEqual(self.kept(later), "missing")
        # And both of the old ones are set aside, together.
        self.assertEqual(ids_in(self.aside() / FILES), {first, later})
        self.assertTrue((self.aside() / DATABASE).is_file())

    def test_a_restore_cut_off_between_the_two_can_be_finished(self):
        first = self.a_site_with_a_file_in_a_backup()
        later = self.keep("a later file")
        # The machine stops as the second database is about to take its place.
        self.manage(
            "shell", "-v", "0", "--no-imports", "-c",
            "import os\n"
            "from django.core.management import call_command\n"
            "real = os.replace\n"
            "def replace(source, target, *args, **kwargs):\n"
            f"    if str(target).endswith({FILES!r}):\n"
            "        os._exit(7)\n"
            "    return real(source, target, *args, **kwargs)\n"
            "os.replace = replace\n"
            "call_command('restore_backup', replace=True)\n",
            typed="restore\n",
            expect=7,
        )
        self.assertTrue((self.data / "restore-unfinished").exists())
        self.assertEqual(ids_in(self.aside() / FILES), {first, later})
        self.assertIn("closed", self.manage("backup"))
        # Run again, as every message says to, without --replace.
        said = self.manage("restore_backup", typed="restore\n")
        self.assertIn("The backup is in place.", said)
        self.assertEqual(self.kept(first), "holds the first file")
        self.assertEqual(self.kept(later), "missing")

    def test_a_backup_from_before_files_sets_the_file_database_aside(self):
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        self.python(
            "from django.db import connection\n"
            "connection.cursor().execute(\"DELETE FROM django_migrations WHERE app = 'files'\")\n"
        )
        self.send_as_an_older_version_did()
        self.manage("migrate", "-v", "0")
        later = self.keep("a later file")
        said = self.manage("restore_backup", "--replace", typed="restore\n")
        self.assertIn("from before the site kept files", said)
        self.assertIn("moved aside", said)
        self.assertFalse(self.files.exists())
        self.assertEqual(ids_in(self.aside() / FILES), {later})
        # bunny restore then runs migrate, which makes it again.
        self.manage("migrate", "-v", "0")
        self.assertTrue(self.files.exists())
        self.assertEqual(self.kept(later), "missing")

    def send_as_an_older_version_did(self):
        """A backup holding the main database alone."""
        folder = self.folder / "older"
        folder.mkdir()
        self.manage("copy_database", str(folder / DATABASE))
        now = datetime.datetime.now(datetime.UTC)
        self.restic(folder, now, DATABASE)

    def test_a_lost_file_database_comes_back_with_a_restore(self):
        first = self.a_site_with_a_file_in_a_backup()
        for path in self.data.glob(f"{FILES}*"):
            path.unlink()
        self.manage("restore_backup", "--replace", typed="restore\n")
        self.assertEqual(self.kept(first), "holds the first file")

    def test_with_only_the_file_database_left_a_restore_needs_no_replace(self):
        first = self.a_site_with_a_file_in_a_backup()
        later = self.keep("a later file")
        for path in self.data.glob(f"{DATABASE}*"):
            path.unlink()
        said = self.manage("restore_backup", typed="restore\n")
        self.assertIn("moved aside", said)
        self.assertEqual(self.kept(first), "holds the first file")
        self.assertEqual(ids_in(self.aside() / FILES), {first, later})


class TidyKeepsOldCopiesTests(test_tidy.DamageCase):
    """The old copies of both may be all that is left of either."""

    def setUp(self):
        super().setUp()
        self.pointed_here()
        self.files = self.data / FILES

    def refused(self):
        for job in test_tidy.JOBS:
            with self.assertRaises(tidy.Kept) as kept:
                job(self.now)
        self.assert_all_kept(str(kept.exception))
        return str(kept.exception)

    def test_with_both_whole_they_go(self):  # the control
        self.assertEqual([job(self.now) for job in test_tidy.JOBS], [2, 2])

    def test_with_the_file_database_damaged_they_stay(self):
        connections["files"].close()
        self.files.write_bytes(b"not a database" * 100)
        self.assertIn(FILES, self.refused())

    def test_with_the_file_database_gone_they_stay(self):
        connections["files"].close()
        for path in self.data.glob(f"{FILES}*"):
            path.unlink()
        self.assertIn("no database", self.refused())
        self.assertFalse(self.files.exists())
