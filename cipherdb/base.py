"""Django's SQLite backend, on SQLCipher instead of Python's own sqlite3.

OPTIONS names the key ("key_name"); the key itself is fetched each time a connection opens,
so it is never part of the settings.

Django's backend refers to the standard sqlite3 module by name, so anything it does to that
module (converters, adapters, the cursor class) has to be done again here for SQLCipher.
"""

import datetime
import decimal
import sqlite3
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


def _unlock(connection, key_name):
    # The key is never held in a variable, so an error page that lists local variables
    # can't show it. It goes straight to SQLCipher, so Django never logs it.
    connection.execute(f"""PRAGMA key = "x'{keys.get_key(key_name)}'" """)


class DatabaseWrapper(base.DatabaseWrapper):
    Database = Database

    @async_unsafe
    def get_new_connection(self, conn_params):
        params = {"timeout": LOCK_WAIT_SECONDS, **conn_params, "factory": Connection}
        key_name = params.pop("key_name")
        keys.get_key(key_name)  # without a key, stop before any file is made
        if not self.is_in_memory_db():
            Path(params["database"]).parent.mkdir(mode=0o700, parents=True, exist_ok=True)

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
            connection.execute("PRAGMA journal_mode = WAL")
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
