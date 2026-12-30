import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from bunnyarchives.keys import BadKey, MissingKey, get_key, make

NAMES = ("database", "django-secret", "authenticator", "backup")


class KeyFileTestCase(SimpleTestCase):
    """Each test gets its own folder, and BUNNY_KEYS_FILE points into it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "keys.json"
        patcher = mock.patch.dict(os.environ, {"BUNNY_KEYS_FILE": str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, content, mode=0o600):
        self.path.write_text(content if isinstance(content, str) else json.dumps(content))
        self.path.chmod(mode)


class GetKeyTests(KeyFileTestCase):
    def test_missing_key_names_the_key_only(self):
        with self.assertRaisesMessage(MissingKey, "database"):
            get_key("database")

    def test_no_key_file_setting_is_a_missing_key(self):
        del os.environ["BUNNY_KEYS_FILE"]
        with self.assertRaisesMessage(MissingKey, "BUNNY_KEYS_FILE"):
            get_key("database")

    def test_file_without_that_key(self):
        self.write({})
        with self.assertRaisesMessage(MissingKey, "database"):
            get_key("database")

    def test_key_file_others_can_read_is_refused(self):
        self.write({"database": "ab" * 32}, mode=0o644)
        with self.assertRaisesMessage(BadKey, "0600"):
            get_key("database")

    def test_key_file_group_can_read_is_refused(self):
        self.write({"database": "ab" * 32}, mode=0o640)
        with self.assertRaisesMessage(BadKey, "0600"):
            get_key("database")

    def test_database_key_must_be_64_hex_digits(self):
        self.write({"database": "hunter2"})
        with self.assertRaises(BadKey) as e:
            get_key("database")
        self.assertNotIn("hunter2", str(e.exception))

    def test_the_other_keys_are_checked_too(self):
        self.write({"django-secret": "hunter2", "authenticator": "hunter2"})
        for name in ("django-secret", "authenticator"):
            with self.subTest(name), self.assertRaises(BadKey) as e:
                get_key(name)
            self.assertNotIn("hunter2", str(e.exception))

    def test_the_backup_key_is_43_characters_or_more(self):
        self.write({"backup": "x" * 42})
        with self.assertRaisesMessage(BadKey, "43 or more"):
            get_key("backup")
        self.write({"backup": "x" * 43})
        self.assertEqual(get_key("backup"), "x" * 43)

    def test_a_bad_value_is_not_left_where_an_error_page_would_show_it(self):
        for content in ({"database": "hunter2"}, '{"database": "hunter2"', '["hunter2"]'):
            self.write(content)
            with self.subTest(content):
                try:
                    get_key("database")
                except BadKey as error:  # assertRaises would throw the traceback away
                    frame = error.__traceback__.tb_next  # leave out this test's own frame
                    self.assertIsNotNone(frame)
                    while frame:
                        self.assertNotIn("hunter2", repr(frame.tb_frame.f_locals))
                        frame = frame.tb_next
                    self.assertTrue(error.__suppress_context__ or not error.__context__)
                else:
                    self.fail("the bad value was accepted")

    def test_a_file_that_is_not_json_is_refused(self):
        self.write("database = hunter2")
        with self.assertRaises(BadKey) as e:
            get_key("database")
        self.assertNotIn("hunter2", str(e.exception))

    def test_the_file_is_read_every_time(self):
        self.write({"database": "ab" * 32})
        self.assertEqual(get_key("database"), "ab" * 32)
        self.write({"database": "cd" * 32})
        self.assertEqual(get_key("database"), "cd" * 32)


class MakeTests(KeyFileTestCase):
    def test_new_file_holds_four_usable_keys_only_its_owner_can_read(self):
        make(self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(set(json.loads(self.path.read_text())), set(NAMES))
        for name in NAMES:
            self.assertTrue(get_key(name))
        self.assertEqual(len(get_key("django-secret")), 50)

    def test_each_file_gets_different_keys(self):
        make(self.path)
        first = json.loads(self.path.read_text())
        other = self.path.with_name("other.json")
        make(other)
        second = json.loads(other.read_text())
        for name in NAMES:
            self.assertTrue(first[name] != second[name], name)

    def test_make_never_overwrites(self):
        make(self.path)
        before = self.path.read_bytes()
        self.assertRaises(FileExistsError, make, self.path)
        self.assertTrue(self.path.read_bytes() == before)

    def command(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "bunnyarchives.keys", *args],
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
        )

    def test_command_writes_a_file_without_printing_the_keys(self):
        done = self.command("make", str(self.path))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        for value in json.loads(self.path.read_text()).values():
            self.assertNotIn(value, done.stdout)

    def test_command_says_why_it_left_an_existing_file_alone(self):
        self.write("keep me")
        done = self.command("make", str(self.path))
        self.assertEqual(done.returncode, 1)
        self.assertIn("already exists", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(self.path.read_text(), "keep me")

    def test_command_explains_how_to_use_it(self):
        done = self.command()
        self.assertEqual(done.returncode, 2)
        self.assertIn("make", done.stderr)
