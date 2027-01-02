"""`manage.py accept_lost_file`: giving up on one file that is damaged or missing, so that it
doesn't keep every backup from counting for good.
"""

import datetime
import uuid
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import connections
from django.utils import timezone

from files import store
from files.models import FileBytes, StoredFile
from files.tests.test_store import DAY, InUseTestCase, LostCase, raw, wrote_something

WHEN = datetime.datetime(2026, 5, 4, 13, 30, tzinfo=datetime.UTC)


class AcceptTests(InUseTestCase):
    def setUp(self):
        super().setUp()
        with mock.patch("django.utils.timezone.now", return_value=WHEN):
            self.kept = store.keep(b"made up")
        self.used = [self.kept]
        self.asked = []

    def run_it(self, file_id, typed="yes"):
        def answer(prompt=""):
            self.asked.append(prompt)
            if typed is None:
                raise EOFError
            return typed

        out = StringIO()
        with mock.patch("builtins.input", answer):
            call_command("accept_lost_file", str(file_id), stdout=out)
        return out.getvalue()

    def damage(self):
        raw("UPDATE files_filebytes SET data = %s WHERE file_id = %s", [b"changed", self.kept.hex])

    def found_by_a_backup(self):
        connections["files"].ensure_connection()
        opened = connections["files"].connection
        return store.damaged_in(opened) + store.missing_from(opened, store.in_use())

    def assert_lost(self, file_id):
        row = StoredFile.objects.get(pk=file_id)
        self.assertLess(timezone.now() - row.lost_at, datetime.timedelta(minutes=1))
        self.assertFalse(FileBytes.objects.filter(file_id=file_id).exists())
        with self.assertNoLogs("files", "ERROR"), self.assertRaises(store.Lost) as lost:
            store.read(file_id)
        self.assertIsInstance(lost.exception, store.Missing)

    def test_a_damaged_one_can_be_given_up(self):
        self.damage()
        self.assertEqual(self.found_by_a_backup(), [str(self.kept)])
        with self.assertLogs("files", "WARNING"):
            said = self.run_it(self.kept)
        for part in (str(self.kept), "2026-05-04 13:30 UTC", "7 bytes", "older backup"):
            self.assertIn(part, said)
        self.assertEqual(len(self.asked), 1)
        self.assertIn('"yes"', self.asked[0])
        self.assert_lost(self.kept)
        self.assertEqual(self.found_by_a_backup(), [])

    def test_a_missing_one_is_noted_as_lost(self):
        gone = uuid.uuid4()
        self.used = [self.kept, gone]
        self.assertEqual(self.found_by_a_backup(), [str(gone)])
        said = self.run_it(gone)
        self.assertIn("not in the database", said)
        self.assert_lost(gone)
        self.assertIsNone(StoredFile.objects.get(pk=gone).stored_at)  # not known
        self.assertEqual(self.found_by_a_backup(), [])

    def test_one_with_its_bytes_gone_can_be_given_up(self):
        FileBytes.objects.all().delete()
        self.run_it(self.kept)
        self.assert_lost(self.kept)

    def test_a_sound_one_is_refused(self):
        with self.assertRaisesMessage(CommandError, "is sound"):
            self.run_it(self.kept)
        self.assertEqual(self.asked, [])
        self.assertEqual(store.read(self.kept), b"made up")

    def test_nothing_is_changed_without_a_yes(self):
        self.damage()
        for typed in ("", "y", "no", None):
            with self.subTest(typed), self.assertRaisesMessage(CommandError, "Nothing was changed"):
                self.run_it(self.kept, typed)
        self.assertIsNone(StoredFile.objects.get(pk=self.kept).lost_at)
        self.assertEqual(FileBytes.objects.count(), 1)

    def test_an_id_that_nothing_knows_is_refused(self):
        for file_id, said in ((uuid.uuid4(), "nothing on the site uses"), ("made-up", "not the id")):
            with self.subTest(said), self.assertRaisesMessage(CommandError, said):
                self.run_it(file_id)
        self.assertEqual(StoredFile.objects.count(), 1)

    def test_with_nothing_to_say_what_is_in_use_a_missing_one_may_still_be_given_up(self):
        gone = uuid.uuid4()
        with mock.patch.object(store, "_users", []):
            self.run_it(gone)
        self.assertIsNotNone(StoredFile.objects.get(pk=gone).lost_at)

    def test_one_given_up_already_is_said_to_be(self):
        self.damage()
        self.run_it(self.kept)
        with self.assertRaisesMessage(CommandError, "already"):
            self.run_it(self.kept)
        self.assertEqual(len(self.asked), 1)

    def test_one_given_up_is_forgotten_like_any_other_once_nothing_uses_it(self):
        gone = uuid.uuid4()
        self.used = [gone]
        self.run_it(gone)
        self.used = []
        start = timezone.now()
        wrote_something(start)
        store.forget_unused(start)
        wrote_something(start + 2 * DAY)
        self.assertEqual(store.forget_unused(start + 2 * DAY), 2)
        self.assertEqual(StoredFile.objects.count(), 0)


class NoDatabaseTests(LostCase):
    def test_without_a_file_database_it_says_to_restore(self):
        with self.assertRaisesMessage(CommandError, "restore"):
            call_command("accept_lost_file", str(uuid.uuid4()), stdout=StringIO())
        self.assertFalse(Path(self.path).exists())
