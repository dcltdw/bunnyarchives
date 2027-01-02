import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth.hashers import get_hasher
from django.db import connection, connections

from core.testing import BunnyTestCase, BunnyTransactionTestCase


class RunnerTests(BunnyTestCase):
    def test_database_is_a_file_named_after_this_process(self):
        name = Path(connection.settings_dict["NAME"])
        self.assertEqual(name.name, f"test-{os.getpid()}.sqlite3")
        self.assertTrue(name.is_file())

    def test_database_is_kept_well_away_from_the_real_one(self):
        folder = Path(connection.settings_dict["NAME"]).parent
        self.assertTrue(folder.is_relative_to(tempfile.gettempdir()))
        self.assertFalse(folder.is_relative_to(settings.DATA_DIR))

    def test_the_database_of_files_is_one_of_the_run_s_own_too(self):
        name = Path(connections["files"].settings_dict["NAME"])
        self.assertEqual(name.name, f"test-{os.getpid()}-files.sqlite3")
        self.assertTrue(name.is_file())
        self.assertEqual(name.parent, Path(connection.settings_dict["NAME"]).parent)

    def test_database_needs_the_key(self):
        name = Path(connection.settings_dict["NAME"])
        self.assertFalse(name.read_bytes().startswith(b"SQLite format 3"))

    def test_passwords_use_a_fast_hasher(self):
        self.assertEqual(get_hasher().algorithm, "md5")


class TransactionRunnerTests(BunnyTransactionTestCase):
    def test_can_use_the_database_without_a_wrapping_transaction(self):
        self.assertFalse(connection.in_atomic_block)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM django_session")
            self.assertEqual(cursor.fetchone(), (0,))
