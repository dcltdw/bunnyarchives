"""One of the processes in the "new database" test.

Usage: python -m cipherdb.tests.opener

Says "ready". Then for each line on standard input, which is the path of a database, opens it,
closes it and says "ok", or says what went wrong on one line.
"""

import sys

import django


def main():
    django.setup()

    from django.db import connection

    from cipherdb.base import DatabaseWrapper

    print("ready", flush=True)
    for line in sys.stdin:
        opened = DatabaseWrapper({**connection.settings_dict, "NAME": line.rstrip("\n")}, "new")
        try:
            opened.ensure_connection()
        except Exception as error:
            print(f"{type(error).__name__}: {error}".replace("\n", " "), flush=True)
        else:
            print("ok", flush=True)
        finally:
            opened.close()


if __name__ == "__main__":
    main()
