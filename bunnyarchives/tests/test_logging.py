import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from bunnyarchives.keys import make


class LoggingTests(SimpleTestCase):
    """Each request is made in a new process, so what reaches the terminal can be read."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.key_file = self.folder / "keys.json"
        make(self.key_file)

    def get(self, page, debug="", key_file=None):
        """Ask for a page. Returns its status code and everything written to standard error."""
        code = (
            "import django; django.setup()\n"
            "from django.conf import settings\n"
            "from django.test import Client\n"
            "settings.ROOT_URLCONF = 'bunnyarchives.tests.failing_pages'\n"
            "client = Client(raise_request_exception=False, headers={'host': 'localhost'})\n"
            f"print(client.get({page!r}).status_code)\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings",
                "BUNNY_DEBUG": debug,
                "BUNNY_HOSTS": "",
                "BUNNY_DATA_DIR": str(self.folder / "data"),
                "BUNNY_KEYS_FILE": str(key_file or self.key_file),
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return int(done.stdout), done.stderr

    def assert_no_key_in(self, output, *key_files):
        for key_file in key_files:
            for name, value in json.loads(key_file.read_text()).items():
                self.assertFalse(value in output, f"the {name} key is in the output")

    def test_a_failing_page_says_why(self):
        status, errors = self.get("/database/")
        self.assertEqual(status, 500)
        self.assertIn("Internal Server Error: /database/", errors)
        self.assertIn("RuntimeError: the page broke after reading the database", errors)
        self.assert_no_key_in(errors, self.key_file)

    def test_a_missing_key_file_is_explained(self):
        status, errors = self.get("/database/", key_file=self.folder / "nowhere.json")
        self.assertEqual(status, 500)
        self.assertIn("MissingKey", errors)
        self.assertIn("BUNNY_KEYS_FILE names a file that isn't there", errors)

    def test_a_wrong_key_is_explained_without_showing_it(self):
        self.get("/database/")  # makes the database with the first key
        other = self.folder / "other-keys.json"
        make(other)
        status, errors = self.get("/database/", key_file=other)
        self.assertEqual(status, 500)
        self.assertIn("the database key is wrong", errors)
        self.assert_no_key_in(errors, self.key_file, other)

    def test_an_error_is_printed_once_with_debugging_on(self):
        status, errors = self.get("/database/", debug="1")
        self.assertEqual(status, 500)
        self.assertEqual(errors.count("Internal Server Error: /database/"), 1)

    def test_a_page_that_is_not_there_prints_nothing(self):
        self.assertEqual(self.get("/no-such-page/"), (404, ""))
