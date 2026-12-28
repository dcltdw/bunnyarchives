"""The test runner, and the base classes every database test uses."""

import os
import tempfile

from django.conf import settings
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.runner import DiscoverRunner


class Runner(DiscoverRunner):
    """Each run has its own encrypted database file, named after its process ID.

    So several `manage.py test <app>` commands can run side by side. That is used instead
    of --parallel, whose worker processes open the database without a key.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        self.fast_hashing = override_settings(
            PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
        )
        self.fast_hashing.enable()
        # Record types only the tests have. Installed here, they never reach a real database.
        self.test_apps = override_settings(
            INSTALLED_APPS=[*settings.INSTALLED_APPS, "core.tests.apps.CoreTestsConfig"]
        )
        self.test_apps.enable()

    def teardown_test_environment(self, **kwargs):
        self.test_apps.disable()
        self.fast_hashing.disable()
        super().teardown_test_environment(**kwargs)

    def setup_databases(self, **kwargs):
        self.database_folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-test-")
        connections["default"].settings_dict["TEST"]["NAME"] = os.path.join(
            self.database_folder.name, f"test-{os.getpid()}.sqlite3"
        )
        return super().setup_databases(**kwargs)

    def teardown_databases(self, old_config, **kwargs):
        super().teardown_databases(old_config, **kwargs)
        self.database_folder.cleanup()


class BunnyTestCase(TestCase):
    """For most database tests. Each test is undone when it ends."""


class BunnyTransactionTestCase(TransactionTestCase):
    """For tests that need real commits. Tables are emptied after each test."""
