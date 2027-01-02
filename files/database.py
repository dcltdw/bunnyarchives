"""Bringing the file database up to date along with the main one.

Every install and update runs a plain "manage.py migrate", which is for the main database alone.
So after it has migrated that one, it migrates this one too. A server from before there were
files runs the same command with an older bunny, and gets the file database from it.
"""

import os

from django.core.management import CommandError, call_command
from django.db import connections

from files import store
from files.router import APP, DATABASE


def migrate_files(sender, using, verbosity, **kwargs):
    """After "migrate" of the main database (post_migrate)."""
    # A flush, as the tests do, sends this signal too, and gives no plan.
    if using != "default" or "plan" not in kwargs:
        return
    database = connections[DATABASE]
    missing = _missing(database)
    if missing and store.in_use():
        raise CommandError(
            f"There is no database of uploaded files at {database.settings_dict['NAME']}, and "
            "some of them are in use, so an empty one was not made in its place. Restore from a "
            "backup, which puts both databases back: sudo bunny restore --replace "
            "(docs/running/restore.md)."
        )
    options = database.settings_dict["OPTIONS"]
    must_exist = options.get("must_exist", False)
    if missing:
        options["must_exist"] = False  # this once: nothing is lost
    try:
        call_command(
            "migrate", APP, database=DATABASE, interactive=False, verbosity=verbosity
        )
    finally:
        options["must_exist"] = must_exist


def _missing(database) -> bool:
    """Whether there is no file database yet. One that can't be looked at is not missing."""
    if database.is_in_memory_db():
        return False
    try:
        return not os.stat(database.settings_dict["NAME"]).st_size
    except FileNotFoundError:
        return True
