"""The test runner, and the base classes every database test uses."""

import os
import re
import tempfile
from contextlib import contextmanager

from django.apps import apps
from django.conf import settings
from django.db import connections
from django.db.backends.signals import connection_created
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.runner import DiscoverRunner
from django.utils.module_loading import import_string

from core.records import Guarded, UseSave, is_writing

# The table an INSERT, UPDATE or DELETE names, with or without quotes or "main." before it.
_WRITE = re.compile(
    r"""\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)
    (?=[\s"'`\[]) \s* (?:["'`\[]?\w+["'`\]]?\s*\.\s*)? ["'`\[]?(\w+)""",
    re.IGNORECASE | re.VERBOSE,
)
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)

_watching = True


def _watch(execute, sql, params, many, context):
    """Catches writing that gets past the record classes, such as raw SQL."""
    if _watching and not is_writing():
        guarded = {m._meta.db_table.lower() for m in apps.get_models() if issubclass(m, Guarded)}
        # Both with and without comments, as "--" can also be inside a quoted value.
        for text in (sql, _COMMENT.sub(" ", sql)):
            for table in _WRITE.findall(text):
                if table.lower() in guarded:
                    raise UseSave(f"{table} is written only by core.save.save.")
    return execute(sql, params, many, context)


def _start_watching(*, connection, **kwargs):
    if _watch not in connection.execute_wrappers:
        # First in the list: Django's execute_wrapper() removes whichever is last.
        connection.execute_wrappers.insert(0, _watch)


@contextmanager
def unwatched():
    """For a test that has to write a table directly."""
    global _watching
    before, _watching = _watching, False
    try:
        yield
    finally:
        _watching = before


class Runner(DiscoverRunner):
    """Each run has its own encrypted database files, named after its process ID.

    So several `manage.py test <app>` commands can run side by side. That is used instead
    of --parallel, whose worker processes open the database without a key.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        # The tests make databases of their own, here and in processes they start, so a
        # shell with the server's settings must not have new ones refused.
        self.must_exist = os.environ.pop("BUNNY_DATABASE_MUST_EXIST", None)
        # Nor may one send email: a test of sending sets it up for itself.
        self.no_mail = override_settings(MAIL="")
        self.no_mail.enable()
        # And with the server's, no test may find real storage to write to.
        self.storage = {
            name: os.environ.pop(name)
            for name in (
                "BUNNY_BACKUPS",
                "BUNNY_BACKUPS_BUCKET",
                "BUNNY_MAIL",
                "BUNNY_PRACTICE",
                "BUNNY_REMOVALS",
                "BUNNY_REMOVALS_BUCKET",
            )
            if name in os.environ
        }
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
        self.no_mail.disable()
        if self.must_exist is not None:
            os.environ["BUNNY_DATABASE_MUST_EXIST"] = self.must_exist
        os.environ.update(self.storage)
        super().teardown_test_environment(**kwargs)

    def setup_databases(self, **kwargs):
        self.database_folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-test-")
        for alias, ending in (("default", ""), ("files", "-files")):
            database = connections[alias].settings_dict
            database["TEST"]["NAME"] = os.path.join(
                self.database_folder.name, f"test-{os.getpid()}{ending}.sqlite3"
            )
            database["OPTIONS"]["must_exist"] = False
        # The file database first: migrating the main one brings it up to date too
        # (files.database), so it has to be a test one by then.
        connections["files"].settings_dict["TEST"]["DEPENDENCIES"] = []
        connections["default"].settings_dict["TEST"]["DEPENDENCIES"] = ["files"]
        if "default" in (kwargs.get("aliases") or {}):
            kwargs["aliases"] = {"files": False, **kwargs["aliases"]}
        old_config = super().setup_databases(**kwargs)
        # Only now: setting up the database runs migrations, which may move rows about.
        connection_created.connect(_start_watching)
        for connection in connections.all():
            _start_watching(connection=connection)
        return old_config

    def teardown_databases(self, old_config, **kwargs):
        connection_created.disconnect(_start_watching)
        for connection in connections.all():
            if _watch in connection.execute_wrappers:
                connection.execute_wrappers.remove(_watch)
        super().teardown_databases(old_config, **kwargs)
        self.database_folder.cleanup()


class _Site:
    """Each test starts on a site that has been set up, as most of the program needs.

    Set set_up_site to False for a database nobody has set up. How a site is set up is for
    the settings to name (TEST_SET_UP_SITE), as core can't import the app that does it.
    """

    set_up_site = True
    databases = {"default", "files"}

    def _callSetUp(self):  # before setUp, whether or not that calls the one above it
        if self.set_up_site:
            import_string(settings.TEST_SET_UP_SITE)()
        super()._callSetUp()


class BunnyTestCase(_Site, TestCase):
    """For most database tests. Each test is undone when it ends."""


class BunnyTransactionTestCase(_Site, TransactionTestCase):
    """For tests that need real commits. Tables are emptied after each test.

    Not for one that writes the root log: the database won't let that table be emptied.
    """

    def _fixture_teardown(self):
        with unwatched():
            super()._fixture_teardown()
