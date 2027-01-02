import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase

from bunnyarchives.hosts import is_local


class SettingsTests(SimpleTestCase):
    def load(self, code="", **environment):
        """Load the settings in a new process, then run `code`. None unsets a variable."""
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"}
        for name in (
            "BUNNY_MODE",
            "BUNNY_DEBUG",
            "BUNNY_HOSTS",
            "BUNNY_DATA_DIR",
            "BUNNY_DATABASE_MUST_EXIST",
            "BUNNY_MAIL",
            "BUNNY_SITE_ADDRESS",
        ):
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

    def test_email_goes_nowhere_unless_told_where(self):
        code = "print(repr(settings.MAIL), repr(settings.SITE_ADDRESS))"
        self.assertEqual(self.output(code), "'' ''")
        self.assertEqual(
            self.output(code, BUNNY_MAIL="ses:us-east-2", BUNNY_SITE_ADDRESS="a.example.test"),
            "'ses:us-east-2' 'a.example.test'",
        )
        for mail in ("ses:", "ses:Ohio", "ses:us-east-2 ", "smtp:example.org", "SES:us-east-2"):
            with self.subTest(mail):
                self.assertIn("BUNNY_MAIL", self.refusal(BUNNY_MAIL=mail))

    def test_email_is_only_printed_while_developing(self):
        code = "print(settings.MAIL)"
        self.assertEqual(self.output(code, BUNNY_MAIL="print", BUNNY_DEBUG="1"), "print")
        self.assertIn("BUNNY_DEBUG", self.refusal(BUNNY_MAIL="print"))

    def test_starting_the_program_loads_no_mail_client(self):
        # What mail adds mustn't slow a start. operations loads boto3 for the removal list.
        code = "import mail.sending, sys; print('sesv2' in str(sys.modules))"
        self.assertEqual(self.output(code), "False")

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

    def test_browsers_are_told_to_use_https_for_thirty_days(self):
        code = (
            "print(settings.SECURE_HSTS_SECONDS, settings.SECURE_HSTS_INCLUDE_SUBDOMAINS,"
            " settings.SECURE_HSTS_PRELOAD)"
        )
        # Nothing about subdomains or preloading, which can't be undone quickly.
        self.assertEqual(self.output(code), "2592000 False False")
        # A browser told so by a developer's computer would refuse it over plain http.
        self.assertEqual(self.output(code, BUNNY_DEBUG="1"), "0 False False")

    def test_hosts_come_from_the_environment(self):
        code = "print(settings.ALLOWED_HOSTS)"
        self.assertEqual(self.output(code), "['localhost', '127.0.0.1', '[::1]']")
        self.assertEqual(
            self.output(code, BUNNY_HOSTS="example.org, www.example.org,"),
            "['example.org', 'www.example.org']",
        )

    def test_no_debugging_on_a_site_with_a_public_address(self):
        for hosts in ("example.org", ".example.org", "*", "localhost,127.0.0.1,example.org"):
            with self.subTest(hosts):
                told = self.refusal(BUNNY_DEBUG="1", BUNNY_HOSTS=hosts)
                self.assertIn("BUNNY_DEBUG", told)
                self.assertIn(repr(hosts.split(",")[-1]), told)
        # Without debugging, any address may be served.
        self.output("", BUNNY_HOSTS="example.org,*")

    def test_a_port_in_the_hosts_is_said_to_be_the_trouble(self):
        for host in ("localhost:8000", "192.168.1.23:8000", "[::1]:8000"):
            with self.subTest(host):
                told = self.refusal(BUNNY_DEBUG="1", BUNNY_HOSTS=f"localhost,{host}")
                self.assertIn("Leave the port out", told)
                self.assertIn(repr(host), told)
                self.assertNotIn("public web address", told)

    def test_debugging_from_a_phone_on_the_home_network(self):
        code = "print(settings.DEBUG, settings.ALLOWED_HOSTS)"
        self.assertEqual(
            self.output(code, BUNNY_DEBUG="1", BUNNY_HOSTS="localhost,127.0.0.1,192.168.1.23"),
            "True ['localhost', '127.0.0.1', '192.168.1.23']",
        )
        self.output(code, BUNNY_DEBUG="1")  # and with the hosts it has by itself

    def test_database_is_in_the_data_folder(self):
        code = "print(settings.DATABASES['default']['NAME'])"
        self.assertEqual(self.output(code), str(settings.BASE_DIR / "data" / "bunnyarchives.sqlite3"))
        self.assertEqual(
            self.output(code, BUNNY_DATA_DIR="/somewhere"), "/somewhere/bunnyarchives.sqlite3"
        )
        code = "print(settings.DATABASES['files']['NAME'])"
        self.assertEqual(
            self.output(code, BUNNY_DATA_DIR="/somewhere"),
            "/somewhere/bunnyarchives-files.sqlite3",
        )

    def test_a_new_database_is_made_unless_told_not_to(self):
        code = (
            "print(*{each['OPTIONS']['must_exist'] for each in settings.DATABASES.values()})"
        )
        self.assertEqual(self.output(code), "False")
        for value in ("0", "off", ""):
            self.assertEqual(self.output(code, BUNNY_DATABASE_MUST_EXIST=value), "False")
        for value in ("1", "on"):
            self.assertEqual(self.output(code, BUNNY_DATABASE_MUST_EXIST=value), "True")
        for value in ("yes", "true"):
            told = self.refusal(BUNNY_DATABASE_MUST_EXIST=value)
            self.assertIn("BUNNY_DATABASE_MUST_EXIST", told)

    def test_no_command_makes_a_database_that_must_exist(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "data"
            done = subprocess.run(
                [sys.executable, "manage.py", "migrate"],
                cwd=settings.BASE_DIR,
                env={**os.environ, "BUNNY_DATA_DIR": str(data), "BUNNY_DATABASE_MUST_EXIST": "1"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("BUNNY_DATA_DIR", done.stderr)
            self.assertFalse(data.exists())

    def test_the_tests_run_where_databases_must_exist(self):
        # As in a shell on the server, or one that has the server's settings. The tests make
        # databases of their own, here and in other processes, and see no real storage.
        # Only tests that show those things: the whole of operations takes minutes.
        done = subprocess.run(
            [
                sys.executable,
                "manage.py",
                "test",
                "operations.tests.test_up",
                "operations.tests.test_removals.RunnerTests",
                "cipherdb.tests.test_base.NewDatabaseTests"
                ".test_several_processes_can_open_a_new_database_at_once",
            ],
            cwd=settings.BASE_DIR,
            env={
                **os.environ,
                "BUNNY_DATABASE_MUST_EXIST": "1",
                "BUNNY_REMOVALS": "folder:/nowhere",
                "BUNNY_REMOVALS_BUCKET": "made-up-bunnyarchives-removals",
            },
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(done.returncode, 0, done.stderr)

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
        for database in settings.DATABASES.values():
            self.assertEqual(database["OPTIONS"]["transaction_mode"], "IMMEDIATE")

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


class LocalHostTests(SimpleTestCase):
    """Which entries of BUNNY_HOSTS keep the site to this computer and its own network."""

    def test_this_computer_and_its_own_network(self):
        for host in (
            "localhost",
            "LocalHost",
            "localhost.",
            "app.localhost",
            ".localhost",
            "stoneharbor.local",
            ".local",
            "stoneharbor",
            "stone-harbor2",
            "127.0.0.1",
            "127.1.2.3",
            "10.0.0.5",
            "172.16.0.1",
            "192.168.1.23",
            "169.254.10.10",
            "::1",
            "[::1]",
            "fe80::1",
            "[fe80::1]",
            "fd12:3456::1",
            "[fd12:3456::1]",
            "fc00::1",
            "172.31.255.255",
        ):
            with self.subTest(host):
                self.assertTrue(is_local(host))

    def test_everywhere_else(self):
        for host in (
            "*",
            ".example.org",
            "*.example.org",
            "example.org",
            "www.example.org",
            "localhost.example.org",
            "example.local.org",
            "notlocalhost.org",
            ".org",
            ".stoneharbor",
            "8.8.8.8",
            "172.32.0.1",
            "192.169.0.1",
            "2606:4700::1111",
            "[2606:4700::1111]",
            "::ffff:8.8.8.8",
            "[::1",
            "192.168.1.23:8000",
            "",
            # Python calls these private, but none is a home network's.
            "[2002:808:808::1]",  # 6to4 of 8.8.8.8
            "2001:db8::1",
            "0.0.0.0",
            "192.0.2.1",
            "198.18.0.1",
            "240.0.0.1",
            "100.64.0.1",
        ):
            with self.subTest(host):
                self.assertFalse(is_local(host))
