"""Hourly backups (operations.backup), with the real restic and a folder in place of S3.

These need restic on PATH. Without it they are skipped, unless BUNNY_NEED_TOOLS=1, when they fail.

Nothing here can reach real storage: every test names a folder in a temporary folder, or, where it
asks what would be used on a server, asks only for the name.
"""

import fcntl
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.test import override_settings

from bunnyarchives.keys import get_key
from cipherdb.base import open_file
from core.testing import BunnyTransactionTestCase
from first_run.testing import set_up_site
from operations import backup, closed, copy, health
from operations.backup import AlreadyRunning, BackupFailed, Refused, back_up, fetch, last_good
from operations.backup import newest_copies
from operations.copy import BadCopy, CopyFailed, check_copy

RESTIC = shutil.which("restic")
DATABASE = "bunnyarchives.sqlite3"
MARKER = "penicillin-allergy-of-ada@example.org"
ROWS = 1000
REAL_LOOK_BACK_DAYS = backup.LOOK_BACK_DAYS


def at(day, hour=12, minute=0):
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


class BackupTestCase(BunnyTransactionTestCase):
    """A set-up site with a table of our own, a data folder, and storage in a folder."""

    @classmethod
    def setUpClass(cls):
        if not RESTIC:
            if os.environ.get("BUNNY_NEED_TOOLS") == "1":
                raise AssertionError("BUNNY_NEED_TOOLS=1, but restic isn't on PATH.")
            raise unittest.SkipTest("restic isn't installed")
        super().setUpClass()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-backup-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.data = self.folder / "data"
        self.data.mkdir(mode=0o700)
        self.storage = self.folder / "daily"
        self.settings_file = self.folder / "site.env"
        self.settings_file.write_text("BUNNY_SITE_ADDRESS=bunny.example.test\n")
        for patch in (
            mock.patch.dict(os.environ),
            override_settings(DATA_DIR=self.data),
            mock.patch.object(backup, "SETTINGS_FILE", self.settings_file),
            mock.patch.object(backup, "_today", lambda: date(2026, 3, 5)),
            # Every day looked at costs a few runs of restic, so only those the tests use.
            mock.patch.object(backup, "LOOK_BACK_DAYS", 6),
        ):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        for name in ("BUNNY_BACKUPS_BUCKET", "BUNNY_PRACTICE"):
            os.environ.pop(name, None)
        os.environ["BUNNY_BACKUPS"] = str(self.storage)
        connection.ensure_connection()
        self.sql("CREATE TABLE ledger (id integer PRIMARY KEY, amount integer, note text)")
        self.addCleanup(self.sql, "DROP TABLE ledger")
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO ledger VALUES (%s, %s, %s)",
                [(number, 1, MARKER + "." * 2000) for number in range(ROWS)],
            )

    def sql(self, statement, params=None):
        with connection.cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall()

    def add(self, amount):
        self.sql("UPDATE ledger SET amount = amount + %s WHERE id = 1", [amount])

    def total(self, path):
        opened = open_file(path, "database")
        try:
            return opened.execute("SELECT sum(amount) FROM ledger").fetchone()[0]
        finally:
            opened.close()

    def sets(self):
        return sorted(path.name for path in self.storage.iterdir()) if self.storage.exists() else []

    def stored_files(self, under=None):
        return [path for path in (under or self.storage).rglob("*") if path.is_file()]

    def stored_bytes(self):
        return sum(path.stat().st_size for path in self.stored_files())

    def fetched(self, snapshot, name="fetched"):
        into = self.folder / name
        fetch(snapshot, into)
        return into

    def restic_stand_in(self, script):
        """A "restic" of the test's own, ahead of the real one. $REAL is the real one."""
        folder = self.folder / "stand-in"
        folder.mkdir(exist_ok=True)
        path = folder / "restic"
        path.write_text(f"#!/bin/sh\nREAL='{RESTIC}'\n{script}\nexec \"$REAL\" \"$@\"\n")
        path.chmod(0o755)
        return mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})


class BackUpTests(BackupTestCase):
    def test_the_first_of_a_day_starts_a_new_set(self):
        back_up(at(1, 23, 30))
        self.assertEqual(self.sets(), ["2026-03-01"])
        self.assertTrue((self.storage / "2026-03-01" / "config").is_file())
        # Days go by UTC, whatever clock the time was read from.
        ahead = timezone(timedelta(hours=2))
        back_up(datetime(2026, 3, 2, 1, 45, tzinfo=ahead))  # 23:45 UTC on the 1st
        self.assertEqual(self.sets(), ["2026-03-01"])
        behind = timezone(timedelta(hours=-5))
        back_up(datetime(2026, 3, 1, 19, 30, tzinfo=behind))  # 00:30 UTC on the 2nd
        self.assertEqual(self.sets(), ["2026-03-01", "2026-03-02"])
        self.assertEqual(
            [(snapshot.day, snapshot.made_at) for snapshot in newest_copies()],
            [
                (date(2026, 3, 2), at(2, 0, 30)),
                (date(2026, 3, 1), at(1, 23, 45)),
                (date(2026, 3, 1), at(1, 23, 30)),
            ],
        )

    def test_a_time_with_no_zone_is_refused(self):
        with self.assertRaisesMessage(ValueError, "time zone"):
            back_up(datetime(2026, 3, 1, 12))
        self.assertEqual(self.sets(), [])

    def test_later_ones_the_same_day_add_little(self):
        back_up(at(1, 10))
        first = self.stored_bytes()
        # So that the test can fail: sending the database again would add far more than 1 MB.
        self.assertGreater(first, 1_500_000)
        back_up(at(1, 11))
        self.assertLess(self.stored_bytes() - first, 1_000_000)
        self.assertEqual(len(list(newest_copies())), 2)

    def test_a_backup_can_be_fetched_and_opened(self):
        back_up(at(1, 10))
        self.add(7)
        back_up(at(1, 11))
        newest, older = list(newest_copies())
        self.assertEqual((newest.made_at, older.made_at), (at(1, 11), at(1, 10)))
        into = self.fetched(newest)
        check_copy(into / DATABASE)
        self.assertEqual(self.total(into / DATABASE), ROWS + 7)
        self.assertEqual(stat.S_IMODE(into.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((into / DATABASE).stat().st_mode), 0o600)
        self.assertEqual(self.total(self.fetched(older, "older") / DATABASE), ROWS)

    def test_fetching_never_writes_over_what_is_there(self):
        back_up(at(1, 10))
        (snapshot,) = newest_copies()
        into = self.folder / "there"
        into.mkdir()
        (into / DATABASE).write_bytes(b"kept")
        with self.assertRaisesMessage(BackupFailed, "empty folder"):
            fetch(snapshot, into)
        self.assertEqual((into / DATABASE).read_bytes(), b"kept")

    def test_it_holds_the_settings_and_never_the_keys(self):
        back_up(at(1, 10))
        (snapshot,) = newest_copies()
        into = self.fetched(snapshot)
        self.assertEqual(
            sorted(path.name for path in into.iterdir()),
            ["Caddyfile", backup.FILES, DATABASE, "site.env"],
        )
        self.assertEqual((into / "site.env").read_text(), self.settings_file.read_text())
        self.assertEqual(
            (into / "Caddyfile").read_bytes(), (settings.BASE_DIR / "deploy" / "Caddyfile").read_bytes()
        )
        keys = [
            get_key(name).encode()
            for name in ("database", "django-secret", "authenticator", "backup")
        ]
        looked_at = [*self.stored_files(), *self.stored_files(into), *self.stored_files(self.data)]
        self.assertGreater(len(looked_at), 8)
        for path in looked_at:
            data = path.read_bytes()
            self.assertEqual([key for key in keys if key in data], [], path)
            self.assertNotIn(MARKER.encode(), data, f"{path} holds what should be encrypted")

    def test_what_is_left_on_the_disk_is_its_owners_alone(self):
        self.addCleanup(os.umask, os.umask(0))
        back_up(at(1, 10))
        kept = self.data / "backup"
        for path in [kept, *kept.rglob("*")]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path)
        self.assertTrue((kept / "files" / DATABASE).is_file(), "the copy is kept for the next run")

    def test_what_a_run_that_was_killed_left_is_cleared_away(self):
        back_up(at(1, 10))
        kept = self.data / "backup"
        half_copy = kept / "files" / f".{DATABASE}.copying-abc"
        half_copy.mkdir()
        (half_copy / "copy.sqlite3").write_bytes(b"half")
        (kept / "checking").mkdir()
        (kept / "checking" / DATABASE).write_bytes(b"half")
        back_up(at(1, 11))
        self.assertFalse(half_copy.exists())
        self.assertFalse((kept / "checking").exists())

    def test_only_a_checked_backup_counts_as_good(self):
        self.assertIsNone(last_good())
        back_up(at(1, 10))
        self.assertEqual(last_good(), at(1, 10))

        def flip(pairs):
            real(pairs)
            made = Path(pairs[0][1])
            data = bytearray(made.read_bytes())
            data[len(data) // 2] ^= 1
            made.write_bytes(data)

        real = copy._copy_bytes
        self.sql("PRAGMA wal_checkpoint(TRUNCATE)")
        with self.subTest("a damaged copy"):
            with mock.patch.object(copy, "_copy_bytes", flip), self.assertRaises(CopyFailed):
                back_up(at(1, 11))
            self.assertEqual(last_good(), at(1, 10))

        failing = 'for a in "$@"; do if [ "$a" = backup ]; then echo "no room" >&2; exit 1; fi; done'
        with self.subTest("restic failing"):
            with self.restic_stand_in(failing), self.assertRaisesMessage(BackupFailed, "no room"):
                back_up(at(1, 12))
            self.assertEqual(last_good(), at(1, 10))

        # Some of the files couldn't be read: restic says so with 3.
        partly = (
            'for a in "$@"; do if [ "$a" = backup ]; then "$REAL" "$@"; exit 3; fi; done'
        )
        with self.subTest("restic only partly succeeding"):
            with self.restic_stand_in(partly), self.assertRaises(BackupFailed):
                back_up(at(1, 13))
            self.assertEqual(last_good(), at(1, 10))

        unlisted = (
            'for a in "$@"; do if [ "$a" = backup ]; then '
            """echo '{"message_type":"summary","snapshot_id":"0123456789abcdef"}'; exit 0; """
            "fi; done"
        )
        with self.subTest("a snapshot that isn't listed"):
            with self.restic_stand_in(unlisted):
                with self.assertRaisesMessage(BackupFailed, "doesn't list"):
                    back_up(at(1, 14))
            self.assertEqual(last_good(), at(1, 10))

        with self.subTest("storage gone"):
            self.storage.rename(self.folder / "away")
            self.storage.write_text("not a folder")
            with self.assertRaises(BackupFailed):
                back_up(at(1, 15), within=5)
            self.assertEqual(last_good(), at(1, 10))
            self.storage.unlink()
            (self.folder / "away").rename(self.storage)

        back_up(at(1, 16))  # the control: with all put right, it counts again
        self.assertEqual(last_good(), at(1, 16))

    def test_the_first_backup_of_a_day_checks_the_newest_of_the_day_before(self):
        checked = []
        real = backup.check_copy

        def look(path, database):
            checked.append(self.total(path) if database == "default" else database)
            real(path, database)

        with mock.patch.object(backup, "check_copy", look):
            back_up(at(1, 10))
            self.add(3)
            back_up(at(1, 11))
            self.assertEqual(checked, [])  # there was no day before
            self.add(4)
            back_up(at(2, 0))
            back_up(at(2, 1))
            self.assertEqual(checked, [ROWS + 3, "files"])  # once, and the newest of the 1st
            back_up(at(4, 0))  # the 3rd had none
            self.assertEqual(len(checked), 2)
        self.assertFalse((self.data / "backup" / "checking").exists())

    def test_a_day_is_not_good_until_the_day_befores_newest_can_be_fetched(self):
        back_up(at(1, 10))
        back_up(at(1, 11))
        packs = self.stored_files(self.storage / "2026-03-01" / "data")
        self.assertTrue(packs)
        whole = {path: path.read_bytes() for path in packs}
        for path, data in whole.items():
            damaged = bytearray(data)
            damaged[len(damaged) // 2] ^= 1
            path.chmod(0o600)
            path.write_bytes(damaged)

        with self.assertRaisesMessage(BackupFailed, "2026-03-01"):
            back_up(at(2, 0))
        self.assertEqual(last_good(), at(1, 11))
        self.assertFalse((self.data / "backup" / "checking").exists())
        # Today's was still stored, and the next run tries the check again.
        self.assertEqual(next(newest_copies()).made_at, at(2, 0))
        with self.assertRaises(BackupFailed):
            back_up(at(2, 1))
        self.assertEqual(last_good(), at(1, 11))

        for path, data in whole.items():
            path.write_bytes(data)
        back_up(at(2, 2))
        self.assertEqual(last_good(), at(2, 2))

    def test_the_day_befores_newest_must_also_open(self):
        back_up(at(1, 10))
        with mock.patch.object(backup, "check_copy", side_effect=BadCopy("it is damaged")):
            with self.assertRaisesMessage(BackupFailed, "it is damaged"):
                back_up(at(2, 0))
        self.assertEqual(last_good(), at(1, 10))

    def test_a_set_whose_making_was_cut_off_does_not_cost_the_day(self):
        # restic won't finish making a set that has its key and no settings file, and the
        # server can't delete it.
        back_up(at(1, 10))
        shutil.copytree(self.storage / "2026-03-01", self.storage / "2026-03-02")
        (self.storage / "2026-03-02" / "config").unlink()
        shutil.rmtree(self.storage / "2026-03-02" / "snapshots")
        (self.storage / "2026-03-02" / "snapshots").mkdir()
        self.add(5)
        back_up(at(2, 10))
        self.assertEqual(self.sets(), ["2026-03-01", "2026-03-02", "2026-03-02-2"])
        back_up(at(2, 11))
        self.assertEqual(self.sets(), ["2026-03-01", "2026-03-02", "2026-03-02-2"])
        self.assertEqual(last_good(), at(2, 11))
        newest = next(newest_copies())
        self.assertEqual((newest.day, newest.made_at), (date(2026, 3, 2), at(2, 11)))
        self.assertEqual(self.total(self.fetched(newest) / DATABASE), ROWS + 5)

    def test_two_never_run_at_once(self):
        seen = []

        def meanwhile():
            with self.assertRaises(AlreadyRunning):
                back_up(at(1, 11))
            out = StringIO()
            call_command("backup", stdout=out)  # no error
            seen.append(out.getvalue())

        back_up(at(1, 10), copied=meanwhile)
        self.assertEqual(len(seen), 1)
        self.assertIn("already running", seen[0])
        self.assertEqual(len(list(newest_copies())), 1)
        back_up(at(1, 12))  # and once it has ended, another runs
        self.assertEqual(len(list(newest_copies())), 2)

    def test_the_lock_on_the_database_is_let_go_once_it_is_copied(self):
        held = self.folder / "data.lock"
        descriptor = os.open(held, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        other = os.open(held, os.O_RDWR)
        self.addCleanup(os.close, other)
        seen = []

        def free():
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(other, fcntl.LOCK_UN)
            return True

        real_copy, real_run = backup.copy_database, backup._restic

        def copying(target, database):
            seen.append(("copying", free()))
            real_copy(target, database)

        def running(*args, **kwargs):
            seen.append(("restic", free()))
            return real_run(*args, **kwargs)

        with mock.patch.object(backup, "copy_database", copying):
            with mock.patch.object(backup, "_restic", running):
                call_command("backup", lock_fd=descriptor, stdout=StringIO())
        self.assertEqual(seen[:2], [("copying", False)] * 2)  # held until both are copied
        self.assertEqual({free for what, free in seen[2:]}, {True})
        self.assertGreater(len(seen), 2)

    def test_a_day_with_no_backup_is_skipped_over(self):
        back_up(at(1, 10))
        back_up(at(3, 10))
        copies = newest_copies()
        self.assertEqual(next(copies).day, date(2026, 3, 3))
        self.assertEqual([snapshot.day for snapshot in copies], [date(2026, 3, 1)])

    def test_storage_that_cannot_be_read_is_not_taken_for_no_backups(self):
        back_up(at(1, 10))
        with mock.patch.object(backup, "get_key", return_value="x" * 43):
            with self.assertRaises(BackupFailed):
                list(newest_copies())

    def test_it_looks_back_further_than_backups_are_kept(self):
        kept_days = 30  # by the storage: deploy/aws/storage.yaml
        self.assertIn(
            f"ExpirationInDays: {kept_days}",
            (settings.BASE_DIR / "deploy" / "aws" / "storage.yaml").read_text(),
        )
        looked = []
        with mock.patch.object(backup, "LOOK_BACK_DAYS", REAL_LOOK_BACK_DAYS):
            with mock.patch.object(backup, "_newest_of", lambda stored, day: looked.append(day) or []):
                self.assertEqual(list(newest_copies()), [])
        self.assertLessEqual(looked[-1], backup._today() - timedelta(days=kept_days + 5))
        self.assertGreater(looked[0], backup._today())  # for a clock that is behind

    def test_a_practice_server_never_backs_up(self):
        os.environ["BUNNY_PRACTICE"] = "1"
        with mock.patch.object(backup.subprocess, "run", side_effect=AssertionError("ran")):
            with self.assertRaisesMessage(Refused, "practice server"):
                back_up(at(1, 10))
            out = StringIO()
            call_command("backup", stdout=out)
        self.assertIn("practice server", out.getvalue())
        self.assertFalse(self.storage.exists())
        self.assertFalse((self.data / "backup").exists())
        self.assertIsNone(last_good())

    def test_the_restic_password_is_not_in_its_arguments_or_errors(self):
        password = get_key("backup")
        real = subprocess.run
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return real(args, **kwargs)

        os.environ.update(
            AWS_ACCESS_KEY_ID="made-up", AWS_SECRET_ACCESS_KEY="made-up", AWS_PROFILE="made-up",
            RESTIC_PASSWORD="another", RESTIC_REPOSITORY="/elsewhere",
        )
        with mock.patch.object(backup.subprocess, "run", run):
            back_up(at(1, 10))
            (snapshot,) = newest_copies()
            self.fetched(snapshot)
        restic = [(args, kwargs) for args, kwargs in calls if Path(args[0]).name == "restic"]
        self.assertGreater(len(restic), 4)
        for args, kwargs in restic:
            self.assertNotIn(password, repr(args))
            self.assertEqual(kwargs["env"]["RESTIC_PASSWORD"], password)
            # Nothing that could sign in to AWS as whoever runs this, or point restic elsewhere.
            self.assertEqual(kwargs["env"]["HOME"], "/nonexistent")
            self.assertEqual(
                [name for name in kwargs["env"] if name.startswith(("AWS_", "BUNNY_"))], []
            )
            self.assertEqual(
                [name for name in kwargs["env"] if name.startswith("RESTIC_")], ["RESTIC_PASSWORD"]
            )

        # A restic that says the password: it still doesn't reach what is said.
        telling = 'echo "password was $RESTIC_PASSWORD" >&2; exit 1'
        with self.restic_stand_in(telling):
            with self.assertRaises(BackupFailed) as failed:
                back_up(at(1, 11))
            self.assertIn("password was", str(failed.exception))
            self.assertNotIn(password, str(failed.exception))
            self.assertIsNone(failed.exception.__context__)
            out, err = StringIO(), StringIO()
            with self.assertRaises(CommandError) as failed:
                call_command("backup", stdout=out, stderr=err)
            self.assertNotIn(password, str(failed.exception) + out.getvalue() + err.getvalue())
        for path in self.stored_files(self.data):
            self.assertNotIn(password.encode(), path.read_bytes(), path)


class WhereTests(BackupTestCase):
    def test_on_a_server_it_is_worked_out_from_the_buckets_name(self):
        del os.environ["BUNNY_BACKUPS"]
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        os.environ["BUNNY_PRACTICE"] = "0"
        self.assertEqual(
            backup.destination(), "s3:s3.us-west-2.amazonaws.com/made-up-backups/daily"
        )
        os.environ.pop("BUNNY_PRACTICE")
        self.assertIsNotNone(backup.destination())

    def test_a_practice_server_works_nothing_out(self):
        del os.environ["BUNNY_BACKUPS"]
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        os.environ["BUNNY_PRACTICE"] = "1"
        self.assertIsNone(backup.destination())

    def test_with_nothing_set_there_are_no_backups(self):
        del os.environ["BUNNY_BACKUPS"]
        self.assertIsNone(backup.destination())
        with mock.patch.object(backup.subprocess, "run", side_effect=AssertionError("ran")):
            back_up(at(1, 10))
            out = StringIO()
            call_command("backup", stdout=out)
            self.assertIn("aren't set up", out.getvalue())
            with self.assertRaisesMessage(BackupFailed, "aren't set up"):
                list(newest_copies())
        self.assertFalse((self.data / "backup").exists())

    def test_what_is_given_is_what_is_used(self):
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        self.assertEqual(backup.destination(), str(self.storage))

    def test_a_wrong_value_is_refused_with_why(self):
        for name, value, says in (
            ("BUNNY_BACKUPS", "daily", "full path"),
            ("BUNNY_BACKUPS", "rclone:somewhere", "full path"),
            ("BUNNY_PRACTICE", "yes", "BUNNY_PRACTICE"),
        ):
            with self.subTest(value), mock.patch.dict(os.environ, {name: value}):
                with self.assertRaisesMessage(BackupFailed, says):
                    back_up(at(1, 10))
        del os.environ["BUNNY_BACKUPS"]
        os.environ["BUNNY_BACKUPS_BUCKET"] = "Not A Bucket/../x"
        with self.assertRaisesMessage(BackupFailed, "BUNNY_BACKUPS_BUCKET"):
            backup.destination()


class NotSetUpTests(BackupTestCase):
    """A site nobody has set up holds nothing to lose, and its backup would pose as the newest
    good one: on a server built again, before anything has been put back.
    """

    set_up_site = False

    def test_nothing_is_backed_up_until_the_site_is_set_up(self):
        with self.assertRaisesMessage(backup.NotSetUp, "isn't set up yet"):
            back_up(at(1, 10))
        self.assertFalse(self.storage.exists())
        self.assertFalse((self.data / "backup").exists())
        self.assertIsNone(last_good())
        out = StringIO()
        call_command("backup", stdout=out)  # no error
        self.assertIn("isn't set up yet", out.getvalue())
        self.assertNotIn("Backed up", out.getvalue())
        set_up_site()
        back_up(at(1, 11))
        self.assertEqual(last_good(), at(1, 11))

    def test_there_is_nothing_to_confirm_before_setup(self):
        # Else an empty site, set up afterwards, would be backed up over what is stored.
        out = StringIO()
        with mock.patch("builtins.input", side_effect=AssertionError("asked")):
            call_command("backup", "--confirm", stdout=out)
        self.assertIn("isn't set up yet", out.getvalue())
        self.assertFalse((self.data / "backup").exists())

    def test_a_rebuilt_server_adds_nothing_to_what_is_stored(self):
        # What the server before it stored, from a site that was set up.
        with mock.patch.object(backup.policies, "setup_is_finished", return_value=True):
            back_up(at(1, 10))
        stored = {path: path.read_bytes() for path in self.stored_files()}
        # The new one: a data folder with nothing in it, and a database nobody has set up.
        fresh = self.folder / "rebuilt"
        fresh.mkdir(mode=0o700)
        with override_settings(DATA_DIR=fresh):
            with mock.patch.object(backup.subprocess, "run", side_effect=AssertionError("ran")):
                with self.assertRaises(backup.NotSetUp):
                    back_up(at(2, 10))
                call_command("backup", stdout=StringIO())
            self.assertIsNone(last_good())
        self.assertEqual({path: path.read_bytes() for path in self.stored_files()}, stored)
        self.assertEqual([snapshot.made_at for snapshot in newest_copies()], [at(1, 10)])


class OthersBackupsTests(BackupTestCase):
    """A server doesn't back up over, or next to, backups it neither made nor restored from,
    until a person confirms: a server built again starts with an empty database, and its
    backups would be newer than the real ones.
    """

    def setUp(self):
        super().setUp()
        back_up(at(1, 10))  # by the server before
        self.stored = self.everything()
        # The new one: the same settings and storage, and a data folder with nothing in it.
        # Its database is set up, as if somebody had run the setup wizard on it.
        fresh = self.folder / "rebuilt"
        fresh.mkdir(mode=0o700)
        self.enterContext(override_settings(DATA_DIR=fresh))

    def everything(self, storage=None):
        """All that is in storage, folders and what is in the files."""
        return {
            path: path.read_bytes() if path.is_file() else None
            for path in (storage or self.storage).rglob("*")
        }

    def run_command(self, *arguments, typed=None):
        out = StringIO()
        with mock.patch("builtins.input", side_effect=[typed] if typed is not None else EOFError):
            call_command("backup", *arguments, stdout=out)
        return out.getvalue()

    def test_nothing_is_written_and_it_says_what_to_do(self):
        for when in (at(1, 11), at(2, 10)):  # next to them, and on a day of its own
            with self.subTest(when), self.assertRaises(backup.NotOurs) as refused:
                back_up(when)
        said = str(refused.exception)
        for part in (
            "nothing was written",
            "2026-03-01 10:00 UTC",
            "sudo bunny restore --replace",
            "docs/running/restore.md",
            "sudo bunny backup --confirm",
            "hasn't been rebuilt or moved, do neither",
            "tell whoever writes the program",
        ):
            self.assertIn(part, said)
        self.assertEqual(self.everything(), self.stored)
        self.assertIsNone(last_good())

    def test_the_command_fails_and_never_confirms_by_itself(self):
        with mock.patch("builtins.input", side_effect=AssertionError("asked")):
            with self.assertRaisesMessage(CommandError, "nothing was written"):
                call_command("backup", stdout=StringIO())
        self.assertEqual(self.everything(), self.stored)

    def test_the_figure_that_the_alert_goes_by_is_very_old(self):
        with self.assertRaises(backup.NotOurs):
            back_up(at(2, 10))
        figures = health.measure(datetime.now(UTC))
        self.assertEqual(figures["BackupAgeMinutes"], health.VERY_OLD_MINUTES)

    def test_confirming_takes_the_typed_words(self):
        for typed in (None, "", "yes", "restore"):
            with self.subTest(typed=typed):
                with self.assertRaisesMessage(CommandError, "Nothing was confirmed"):
                    self.run_command("--confirm", typed=typed)
                self.assertEqual(self.everything(), self.stored)
        with self.assertRaises(backup.NotOurs):
            back_up(at(2, 10))

    def test_once_confirmed_it_is_backed_up_and_carries_on(self):
        said = self.run_command("--confirm", typed="back up here")
        for part in ("2026-03-01 10:00 UTC", "a restore takes the newest", "Backed up."):
            self.assertIn(part, said)
        # The command's backup is dated by the real clock: a day of its own, beside theirs.
        self.assertEqual(len(self.sets()), 2)
        with mock.patch("builtins.input", side_effect=AssertionError("asked")):
            call_command("backup", stdout=StringIO())

    def test_what_confirming_does_is_said_before_it_is_asked(self):
        out = StringIO()

        def asked(prompt):
            self.assertIn("If you confirm", out.getvalue())
            self.assertIn('"back up here"', prompt)
            return "no"

        with mock.patch("builtins.input", asked), self.assertRaises(CommandError):
            call_command("backup", "--confirm", stdout=out)

    def test_storage_that_cannot_be_read_is_not_taken_for_empty(self):
        failing = (
            'for a in "$@"; do if [ "$a" = snapshots ]; then echo "no answer" >&2; exit 1; fi; done'
        )
        with self.restic_stand_in(failing):
            with self.assertRaisesMessage(BackupFailed, "no answer"):
                back_up(at(2, 10))
            with self.assertRaisesMessage(CommandError, "no answer"):
                self.run_command("--confirm", typed="back up here")
        self.assertEqual(self.everything(), self.stored)
        with self.assertRaises(backup.NotOurs):  # and nothing was noted while it couldn't be read
            back_up(at(2, 11))

    def test_other_storage_that_holds_another_servers_backups_is_refused(self):
        elsewhere = self.folder / "elsewhere"
        os.environ["BUNNY_BACKUPS"] = str(elsewhere)
        back_up(at(2, 10))  # by the new one, where there is nothing: nothing to confirm
        self.assertEqual(last_good(), at(2, 10))
        theirs = self.everything(elsewhere)
        with override_settings(DATA_DIR=self.data):  # the server that made the first
            with self.assertRaises(backup.NotOurs):
                back_up(at(3, 10))
        self.assertEqual(self.everything(elsewhere), theirs)

    def test_confirming_does_not_hold_the_data_while_it_looks_and_asks(self):
        held = self.folder / "data.lock"
        descriptor = os.open(held, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        other = os.open(held, os.O_RDWR)
        self.addCleanup(os.close, other)
        seen = []

        def free():
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(other, fcntl.LOCK_UN)
            return True

        real = backup._newest_of

        def looking(*args):
            seen.append(("looking", free()))
            return real(*args)

        def typing(prompt):
            seen.append(("asking", free()))
            return "back up here"

        with mock.patch.object(backup, "_newest_of", looking):
            with mock.patch("builtins.input", typing):
                call_command(
                    "backup", "--confirm", "--leave-backup", lock_fd=descriptor, stdout=StringIO()
                )
        self.assertEqual({what for what, _ in seen}, {"looking", "asking"})
        self.assertEqual({free for _, free in seen}, {True})
        self.assertEqual(self.everything(), self.stored)  # the backup is left to the next run
        back_up(at(2, 10))  # which is refused nothing

    def test_what_stops_every_backup_is_left_for_the_next_run_to_say(self):
        closed.close()
        self.assertEqual(self.run_command("--confirm", "--leave-backup"), "")

    def test_asked_when_the_last_was_it_says_why_there_is_none(self):
        self.assertNotIn("nothing was written", self.run_command("--last"))  # none tried yet
        with self.assertRaises(backup.NotOurs):
            back_up(at(2, 10))
        with mock.patch.object(backup.subprocess, "run", side_effect=AssertionError("ran")):
            said = self.run_command("--last")
        for part in (
            "Last good backup: none yet",
            "nothing was written",
            "2026-03-01 10:00 UTC",
            "sudo bunny backup --confirm",
        ):
            self.assertIn(part, said)
        # Not said of another setting, and said again of this one.
        os.environ["BUNNY_BACKUPS"] = str(self.folder / "elsewhere")
        self.assertNotIn("nothing was written", self.run_command("--last"))
        os.environ["BUNNY_BACKUPS"] = str(self.storage)
        self.assertIn("nothing was written", self.run_command("--last"))
        backup.claim()
        self.assertNotIn("nothing was written", self.run_command("--last"))

    def test_a_set_with_no_backup_in_it_is_nothing_to_protect(self):
        empty = self.folder / "empty"
        os.environ["BUNNY_BACKUPS"] = str(empty)
        backup._set_to_write(str(empty), date(2026, 3, 2), time.monotonic() + 60)
        back_up(at(2, 10))
        self.assertEqual(last_good(), at(2, 10))

    def test_a_first_backup_that_fails_after_storing_does_not_lock_it_out(self):
        os.environ["BUNNY_BACKUPS"] = str(self.folder / "new")
        partly = 'for a in "$@"; do if [ "$a" = backup ]; then "$REAL" "$@"; exit 3; fi; done'
        with self.restic_stand_in(partly), self.assertRaises(BackupFailed):
            back_up(at(2, 10))
        self.assertEqual(len(list(newest_copies())), 1)
        self.assertIsNone(last_good())
        back_up(at(2, 11))
        self.assertEqual(last_good(), at(2, 11))

    def test_a_server_that_was_backing_up_before_this_was_noted_carries_on(self):
        with override_settings(DATA_DIR=self.data):
            for name in ("backs-up-to", "last-good-to"):  # as the version before leaves it
                (self.data / "backup" / name).unlink(missing_ok=True)
            with mock.patch("builtins.input", side_effect=AssertionError("asked")):
                back_up(at(1, 11))
            self.assertEqual(last_good(), at(1, 11))
            self.assertTrue((self.data / "backup" / "backs-up-to").is_file())

    def test_there_is_nothing_to_confirm_where_it_may_back_up_already(self):
        with override_settings(DATA_DIR=self.data):
            with mock.patch("builtins.input", side_effect=AssertionError("asked")):
                out = StringIO()
                call_command("backup", "--confirm", stdout=out)
        self.assertIn("nothing to confirm", out.getvalue())
        self.assertIn("Backed up.", out.getvalue())

    def test_nothing_is_confirmed_while_the_site_is_closed(self):
        closed.close()
        said = self.run_command("--confirm", typed="back up here")
        self.assertIn("closed", said)
        closed.open_site()
        with self.assertRaises(backup.NotOurs):
            back_up(at(2, 10))

    def test_a_practice_server_confirms_nothing(self):
        os.environ["BUNNY_PRACTICE"] = "1"
        self.assertIn("practice server", self.run_command("--confirm", typed="back up here"))
        backup.claim()
        del os.environ["BUNNY_PRACTICE"]
        with self.assertRaises(backup.NotOurs):
            back_up(at(2, 10))


class OwnBackupsTests(BackupTestCase):
    """A server is never refused over backups that it made. See OthersBackupsTests."""

    def record(self):
        return self.data / "backup" / "backs-up-to"

    def test_every_storage_it_has_backed_up_to_stays_its_own(self):
        back_up(at(1, 10))
        elsewhere = self.folder / "elsewhere"
        for when, where in (
            (at(2, 10), elsewhere),
            (at(2, 11), self.storage),
            (at(2, 12), elsewhere),
        ):
            os.environ["BUNNY_BACKUPS"] = str(where)
            back_up(when)
            self.assertEqual(last_good(), when)
        self.assertEqual(
            self.record().read_text().splitlines(), [str(self.storage), str(elsewhere)]
        )

    def test_a_run_with_a_wrong_setting_does_not_lock_it_out(self):
        back_up(at(1, 10))
        os.environ["BUNNY_BACKUPS"] = str(self.folder / "wrong")
        refusing = 'for a in "$@"; do if [ "$a" = init ]; then echo "denied" >&2; exit 1; fi; done'
        with self.restic_stand_in(refusing), self.assertRaisesMessage(BackupFailed, "denied"):
            back_up(at(1, 11))
        # Nothing could be written there, so it isn't noted.
        self.assertEqual(self.record().read_text().splitlines(), [str(self.storage)])
        os.environ["BUNNY_BACKUPS"] = str(self.storage)
        back_up(at(1, 12))
        self.assertEqual(last_good(), at(1, 12))

    def test_a_damaged_record_does_not_defeat_a_good_backup(self):
        back_up(at(1, 10))
        cut_off = str(self.storage).encode()[:9]
        for minute, damaged in enumerate((b"", cut_off, bytes([0, 255]) + b" altered")):
            with self.subTest(damaged=damaged):
                self.record().write_bytes(damaged)
                back_up(at(1, 11, minute))
                self.assertIn(os.fsencode(self.storage), self.record().read_bytes().split())

    def test_nor_on_a_server_from_before_the_record_whose_first_try_since_was_not_good(self):
        back_up(at(1, 10))
        for name in ("backs-up-to", "last-good-to"):  # as the version before leaves it
            (self.data / "backup" / name).unlink(missing_ok=True)
        failing = 'for a in "$@"; do if [ "$a" = backup ]; then exit 1; fi; done'
        with self.restic_stand_in(failing), self.assertRaises(BackupFailed):
            back_up(at(1, 11))
        self.record().write_bytes(b"")
        back_up(at(1, 12))
        self.assertEqual(last_good(), at(1, 12))


class CommandTests(BackupTestCase):
    def run_command(self, *arguments):
        out = StringIO()
        call_command("backup", *arguments, stdout=out)
        return out.getvalue()

    def test_it_backs_up_and_says_when_the_last_good_one_was(self):
        self.assertIn("none yet", self.run_command("--last"))
        self.assertIn("Backed up", self.run_command())
        made = last_good()
        self.assertLess(datetime.now(UTC) - made, timedelta(minutes=5))
        said = self.run_command("--last")
        self.assertIn(f"{made:%Y-%m-%d %H:%M} UTC", said)
        self.assertIn("ago", said)

    def test_a_saved_time_in_the_future_is_said_to_be(self):
        # As when the clock was wrong while a backup was made.
        (self.data / "backup").mkdir()
        (self.data / "backup" / "last-good").write_text("2999-01-01T12:00:00+00:00")
        said = self.run_command("--last")
        self.assertIn("2999-01-01 12:00 UTC", said)
        self.assertIn("in the future", said)
        self.assertNotIn("ago", said)

    def test_a_failure_says_why(self):
        os.environ["BUNNY_BACKUPS"] = "daily"
        with self.assertRaisesMessage(CommandError, "full path"):
            self.run_command()

    def test_it_says_that_there_are_none_where_there_are_none(self):
        os.environ["BUNNY_PRACTICE"] = "1"
        self.assertIn("practice server", self.run_command("--last"))
        del os.environ["BUNNY_PRACTICE"]
        del os.environ["BUNNY_BACKUPS"]
        self.assertIn("aren't set up", self.run_command("--last"))
