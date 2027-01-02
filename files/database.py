"""Bringing the file database up to date along with the main one.

Every install and update runs a plain "manage.py migrate", which is for the main database alone.
So this one is migrated with it:

- before, if the main database doesn't yet record that there is a file database: a new server, or
  one from before there were files. Making it first means that one which the main database records
  has been made, however an install or update was cut off;
- after, otherwise. A missing one has then been lost, and is made again only if it can't have held
  a file that is wanted: nothing in use names one, or the site was never set up.

A server from before there were files runs the same command with an older bunny, and gets the
file database from it.
"""

import os

from django.core.management import CommandError, call_command
from django.db import connections
from django.db.migrations.recorder import MigrationRecorder

from files import store
from files.models import FileBytes, StoredFile
from files.router import APP, DATABASE

_FIRST = (APP, "0001_initial")


def make_first(sender, using, verbosity, **kwargs):
    """Before "migrate" of the main database (pre_migrate)."""
    if using != "default":
        return
    if _FIRST not in MigrationRecorder(connections["default"]).applied_migrations():
        _migrate(verbosity)


def migrate_files(sender, using, verbosity, **kwargs):
    """After "migrate" of the main database (post_migrate)."""
    # A flush, as the tests do, sends this signal too, and gives no plan.
    if using != "default" or "plan" not in kwargs:
        return
    if _missing(connections[DATABASE]):
        _refuse_if_it_may_be_wanted(connections[DATABASE].settings_dict["NAME"])
    _migrate(verbosity)


def _refuse_if_it_may_be_wanted(name):
    """Raise CommandError unless the lost file database can't have held a wanted file."""
    from first_run.setup import is_locked  # not as the program starts: it registers rules

    used = store.in_use()
    if used:
        why = "some of its files are in use"
    elif used is None and not is_locked():
        why = "nothing can say that none of its files was in use"
    else:
        return
    raise CommandError(
        f"There is no database of uploaded files at {name}, and {why}, so an empty one was not "
        "made in its place. Tell whoever writes the program first: a restore from a backup puts "
        "both databases back, and loses what has been saved since it. The command is "
        "sudo bunny restore --replace (docs/running/restore.md)."
    )


def _migrate(verbosity):
    database = connections[DATABASE]
    options = database.settings_dict["OPTIONS"]
    must_exist = options.get("must_exist", False)
    if _missing(database):
        options["must_exist"] = False  # this once: it is to be made
    try:
        call_command(
            "migrate", APP, database=DATABASE, interactive=False, verbosity=verbosity
        )
    finally:
        options["must_exist"] = must_exist


def _missing(database) -> bool:
    """Whether there is no file database: no file, an empty one, or one without our tables,
    which is what merely asking after a missing one can leave. One that can't be looked at is
    not taken to be missing: that raises.
    """
    if database.is_in_memory_db():
        return False
    try:
        if not os.stat(database.settings_dict["NAME"]).st_size:
            return True
    except FileNotFoundError:
        return True
    ours = {StoredFile._meta.db_table, FileBytes._meta.db_table}
    return not ours.issubset(database.introspection.table_names())
