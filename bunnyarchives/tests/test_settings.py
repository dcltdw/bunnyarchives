import os
import subprocess
import sys

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase


class SettingsTests(SimpleTestCase):
    def load(self, code="", **environment):
        """Load the settings in a new process, then run `code`. None unsets a variable."""
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"}
        for name in ("BUNNY_MODE", "BUNNY_DEBUG", "BUNNY_HOSTS", "BUNNY_DATA_DIR"):
            env.pop(name, None)
        for name, value in environment.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        setup = "import django; django.setup()\nfrom django.conf import settings\n"
        return subprocess.run(
            [sys.executable, "-c", setup + code],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
        )

    def output(self, code, **environment):
        done = self.load(code, **environment)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.strip()

    def refusal(self, **environment):
        done = self.load(**environment)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("ImproperlyConfigured", done.stderr)
        return done.stderr

    def test_only_site_mode_starts(self):
        for mode in ("laptop", "personal", "Site", ""):
            with self.subTest(mode):
                self.assertIn("BUNNY_MODE", self.refusal(BUNNY_MODE=mode))
        self.assertEqual(self.output("print(settings.MODE)", BUNNY_MODE="site"), "site")
        self.assertEqual(self.output("print(settings.MODE)"), "site")

    def test_debug_is_off_unless_turned_on(self):
        code = "print(settings.DEBUG)"
        self.assertEqual(self.output(code), "False")
        for value in ("0", "off", ""):
            self.assertEqual(self.output(code, BUNNY_DEBUG=value), "False")
        for value in ("1", "on"):
            self.assertEqual(self.output(code, BUNNY_DEBUG=value), "True")
        self.assertIn("BUNNY_DEBUG", self.refusal(BUNNY_DEBUG="yes please"))

    def test_cookies_are_secure_and_hidden_from_scripts(self):
        code = (
            "print(settings.SESSION_COOKIE_SECURE, settings.SESSION_COOKIE_HTTPONLY,"
            " settings.CSRF_COOKIE_SECURE, settings.CSRF_COOKIE_HTTPONLY)"
        )
        self.assertEqual(self.output(code), "True True True True")
        # Debugging is done over plain http, where a Secure cookie is never sent back.
        self.assertEqual(self.output(code, BUNNY_DEBUG="1"), "False True False True")

    def test_hosts_come_from_the_environment(self):
        code = "print(settings.ALLOWED_HOSTS)"
        self.assertEqual(self.output(code), "['localhost', '127.0.0.1', '[::1]']")
        self.assertEqual(
            self.output(code, BUNNY_HOSTS="example.org, www.example.org,"),
            "['example.org', 'www.example.org']",
        )

    def test_database_is_in_the_data_folder(self):
        code = "print(settings.DATABASES['default']['NAME'])"
        self.assertEqual(self.output(code), str(settings.BASE_DIR / "data" / "bunnyarchives.sqlite3"))
        self.assertEqual(
            self.output(code, BUNNY_DATA_DIR="/somewhere"), "/somewhere/bunnyarchives.sqlite3"
        )

    def test_loading_the_settings_does_not_read_the_key_file(self):
        self.output("", BUNNY_KEYS_FILE="/nowhere/keys.json")
        self.output("", BUNNY_KEYS_FILE=None)

    def test_secret_key_is_the_one_in_the_key_file(self):
        code = (
            "from bunnyarchives.keys import get_key\n"
            "print(str(settings.SECRET_KEY) == get_key('django-secret'))"
        )
        self.assertEqual(self.output(code), "True")
        done = self.load("str(settings.SECRET_KEY)", BUNNY_KEYS_FILE="/nowhere/keys.json")
        self.assertIn("MissingKey", done.stderr)

    def test_django_parts_installed(self):
        for name in ("contenttypes", "auth", "sessions"):
            self.assertTrue(apps.is_installed(f"django.contrib.{name}"), name)
        self.assertFalse(apps.is_installed("django.contrib.admin"))

    def test_transactions_are_immediate(self):
        self.assertEqual(settings.DATABASES["default"]["OPTIONS"]["transaction_mode"], "IMMEDIATE")

    def test_content_security_policy(self):
        self.assertEqual(
            settings.SECURE_CSP,
            {
                "default-src": ["'self'"],
                "img-src": ["'self'", "data:"],
                "form-action": ["'self'"],
                "base-uri": ["'self'"],
            },
        )
