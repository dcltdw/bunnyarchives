"""Django's SQLite backend, on SQLCipher instead of Python's own sqlite3.

OPTIONS names the key ("key_name"); the key itself is fetched each time a connection opens,
so it is never part of the settings. With "must_exist", no database is ever made: one that is
missing is an error.

Django's backend refers to the standard sqlite3 module by name, so anything it does to that
module (converters, adapters, the cursor class) has to be done again here for SQLCipher.
"""

import datetime
import decimal
import os
import sqlite3
import stat
import time
from collections.abc import Mapping
from itertools import chain
from pathlib import Path

from django.db.backends.sqlite3 import base
from django.db.backends.sqlite3._functions import register as register_functions
from django.utils.asyncio import async_unsafe
from django.utils.dateparse import parse_date, parse_datetime, parse_time
from sqlcipher3 import dbapi2 as Database

from bunnyarchives import keys

# The same conversions Django registers on sqlite3.
Database.register_converter("bool", b"1".__eq__)
Database.register_converter("date", base.decoder(parse_date))
Database.register_converter("time", base.decoder(parse_time))
Database.register_converter("datetime", base.decoder(parse_datetime))
Database.register_converter("timestamp", base.decoder(parse_datetime))
Database.register_adapter(decimal.Decimal, str)
Database.register_adapter(datetime.date, base.adapt_date)
Database.register_adapter(datetime.datetime, base.adapt_datetime)

LOCK_WAIT_SECONDS = 20

# sqlcipher3 connections can't report their limits, and Django asks. These are what its
# build of SQLite was compiled with.
_LIMITS = {
    sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER: 250_000,
    sqlite3.SQLITE_LIMIT_COLUMN: 2000,
}


class Connection(Database.Connection):
    def getlimit(self, category):
        return _LIMITS[category]


class Cursor(Database.Cursor):
    """Django's SQLite cursor, rebuilt on SQLCipher's: it takes %s and %(name)s."""

    convert_query = base.SQLiteCursorWrapper.convert_query

    def execute(self, query, params=None):
        if params is None:
            return super().execute(query)
        names = list(params) if isinstance(params, Mapping) else None
        return super().execute(self.convert_query(query, param_names=names), params)

    def executemany(self, query, param_list):
        param_list = iter(param_list)
        first = next(param_list, None)
        if first is not None:
            param_list = chain([first], param_list)
        names = list(first) if isinstance(first, Mapping) else None
        return super().executemany(self.convert_query(query, param_names=names), param_list)


def _make_if_missing(path):
    """Make the file, readable by its owner only, and the folder it goes in.

    SQLite would let others read it, as far as the umask does. It gives the WAL and the other
    files beside a database the database's own mode.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        pass


def _not_allowed(path):
    return Database.OperationalError(
        f"Can't open the database {path}: this user isn't allowed to look in its folder, or "
        "to read and write the file. Run this as the user that the site runs as."
    )


def _without_making(path):
    """The address that has SQLite open the database at `path`, and never make one.

    An empty file counts as no database: SQLite would take it for a new one. One that this
    user may not reach is not missing, and must not be taken for it: whoever was told it was
    might put a backup over it.
    """
    try:
        found = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        found = None
    except PermissionError:
        raise _not_allowed(path) from None
    if found is None or not stat.S_ISREG(found.st_mode) or not found.st_size:
        raise Database.OperationalError(
            f"There is no database at {path}, and BUNNY_DATABASE_MUST_EXIST is on, so none "
            "was made. Check that BUNNY_DATA_DIR names the folder the database is in. If the "
            "database is lost, restore it from a backup."
        )
    if not os.access(path, os.R_OK | os.W_OK):
        raise _not_allowed(path)
    return f"{path.absolute().as_uri()}?mode=rw"  # Django has asked for addresses


def _use_wal(connection):
    """Change to WAL, if the database isn't in it already.

    SQLite doesn't wait for a lock while it changes this, as busy_timeout has it do
    elsewhere, so when several open a new database at once, each has to try again.
    """
    give_up = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            if connection.execute("PRAGMA journal_mode").fetchone() == ("wal",):
                return
            # Where it can't change, SQLite doesn't fail: it answers with the old mode.
            (mode,) = connection.execute("PRAGMA journal_mode = WAL").fetchone()
            if mode != "wal":
                raise Database.OperationalError(
                    f"Can't put the database in WAL mode: it stays in {mode!r} mode."
                )
            return
        except Database.OperationalError as error:
            if "locked" not in str(error) or time.monotonic() >= give_up:
                raise
            time.sleep(0.01)


def _unlock(connection, key_name):
    # The key is never held in a variable, so an error page that lists local variables
    # can't show it. It goes straight to SQLCipher, so Django never logs it.
    connection.execute(f"""PRAGMA key = "x'{keys.get_key(key_name)}'" """)


def open_file(path, key_name, *, read_only=False):
    """A connection of its own, outside Django, to a database file that is there, such as a
    copy of the database. It never makes one. With `read_only` it can't write to it, though
    the folder has to let SQLite make the files it keeps beside a database it is reading.
    """
    address = f"{Path(path).absolute().as_uri()}?mode={'ro' if read_only else 'rw'}"
    connection = Database.connect(address, uri=True, timeout=LOCK_WAIT_SECONDS)
    try:
        _unlock(connection, key_name)
        # As for every connection: SQLCipher doesn't encrypt temporary files.
        connection.execute("PRAGMA temp_store = MEMORY")
    except BaseException:
        connection.close()
        raise
    return connection


class DatabaseWrapper(base.DatabaseWrapper):
    Database = Database

    @async_unsafe
    def get_new_connection(self, conn_params):
        params = {"timeout": LOCK_WAIT_SECONDS, **conn_params, "factory": Connection}
        key_name = params.pop("key_name")
        must_exist = params.pop("must_exist", False)
        keys.get_key(key_name)  # without a key, stop before any file is made
        if not self.is_in_memory_db():
            path = Path(params["database"])
            if must_exist:
                params["database"] = _without_making(path)
            else:
                _make_if_missing(path)

        connection = Database.connect(**params)
        try:
            _unlock(connection, key_name)
            try:
                connection.execute("SELECT count(*) FROM sqlite_master")
            except Database.DatabaseError as error:
                if "file is not a database" not in str(error):
                    raise
                raise Database.OperationalError(
                    "Can't open the database: the database key is wrong, or the file is "
                    "damaged."
                ) from None
            register_functions(connection)
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA legacy_alter_table = OFF")
            if not self.is_in_memory_db():  # which has no WAL
                _use_wal(connection)
            # SQLCipher doesn't encrypt temporary files, so there must be none.
            connection.execute("PRAGMA temp_store = MEMORY")
            for command in self.init_commands:
                if command := command.strip():
                    connection.execute(command)
        except BaseException:
            connection.close()
            raise
        return connection

    def create_cursor(self, name=None):
        return self.connection.cursor(factory=Cursor)
