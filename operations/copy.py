"""A copy of a database, still encrypted, made while the site runs.

There are two, and they are named by their aliases in settings.DATABASES: "default", the main
one, and "files", the uploaded files (files). Each is copied and checked by itself.

It is for the copy taken before an update, for backups, and for whatever else wants a
database as it is now. The bytes are copied as they are, so a database that hasn't changed
copies to the same file, which lets a backup send very little. SQLite's own backup would
encrypt every page afresh.

How a copy stays whole while others save:

* It holds the write lock, so nothing new is committed, and the -wal file is not begun again or
  cut short. SQLite may still move pages from the -wal into the database file meanwhile.
* The database file is copied first and the -wal second, so whatever was moved meanwhile is
  also in the copy of the -wal, and SQLite puts the copy right when it is opened.

A separate process copies the bytes. Closing a file drops every POSIX lock that the process
holds on it, SQLite's included, so this process must never open the database or its -wal
itself: others could then move pages, or empty the -wal, in the middle of the copy
(https://sqlite.org/howtocorrupt.html, section 2.2). The other process is given file names and
nothing else: no key, and what it copies stays encrypted.
"""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.db import connections, transaction

from cipherdb.base import Database, open_file
from files import store

# Saving waits while the bytes are copied, and gives up sooner than this (cipherdb). It is only
# so that a copy that is stuck doesn't hold saving off for ever.
COPY_SECONDS = 300

# What a database must hold to be the one that was asked for. One that SQLite made new, say for
# a wrong name, and the other database in this one's place, pass SQLite's own checks. No more
# than this of the main one: an install that was cut off may have made no more, and running it
# again copies what there is.
_TABLES = {
    "default": ("django_migrations",),
    "files": ("django_migrations", "files_storedfile", "files_filebytes"),
}

# Run on its own, with nothing of this program's: pairs of names, each copied in turn.
_COPY = """
import os, sys

try:
    for source, target in zip(sys.argv[1::2], sys.argv[2::2], strict=True):
        try:
            read = os.open(source, os.O_RDONLY)
        except FileNotFoundError:
            if source.endswith("-wal"):  # there may be none
                continue
            raise
        write = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.fchmod(write, 0o600)  # whatever the umask says
        while data := os.read(read, 1 << 20):
            while data:
                data = data[os.write(write, data):]
        os.fsync(write)
        os.close(write)
        os.close(read)
except OSError as error:
    sys.exit(error.strerror)
"""


class CopyFailed(Exception):
    """No copy was made. Its text says why."""


class BadCopy(CopyFailed):
    """The file is not a whole database that this program can open."""


def copy_database(target: Path, database: str = "default") -> None:
    """Write a copy of a database, checked and still encrypted, to `target`, mode 0600.

    Nothing is put under that name until it has been checked. If this fails, whatever was
    there before stays as it was. Not to be called inside a transaction. Raises CopyFailed.
    """
    target = Path(target)
    connection = connections[database]
    source = Path(connection.settings_dict["NAME"])
    if not connection.in_atomic_block:
        # Looked at first: asking a connection anything opens it, which could make a new, empty
        # database where one has been lost.
        _refuse_a_missing_database(source)
    if connection.in_atomic_block or not connection.get_autocommit():
        raise CopyFailed("A copy can't be made inside another transaction.")
    for alias in _TABLES:
        _refuse_the_database_as_target(Path(connections[alias].settings_dict["NAME"]), target)
    try:
        # Beside the target, so that the finished copy can be renamed into place. Only its
        # owner can look in it, and SQLite's other files for the copy are made there too.
        work = Path(tempfile.mkdtemp(prefix=f".{target.name}.copying-", dir=target.parent))
    except OSError as error:
        raise CopyFailed(f"Can't write in {target.parent}: {error.strerror}.") from None
    try:
        made = work / "copy.sqlite3"
        # Holds the write lock (the settings' transaction_mode).
        with transaction.atomic(using=database):
            _copy_bytes([(source, made), (Path(f"{source}-wal"), Path(f"{made}-wal"))])
        check_copy(made, database)
        _put_in_place(made, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def check_copy(path: Path, database: str = "default") -> None:
    """Raise BadCopy unless `path` is a whole bunnyarchives database, encrypted with our key,
    and the kind named by `database`.

    What is in a -wal file beside it is first moved into it, as whoever opened it next
    would do.
    """
    path = Path(path)
    damaged = f"{path} is damaged, or is not a database made with this key."
    try:
        opened = open_file(path, "database")
        try:
            busy, _, _ = opened.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                raise BadCopy(f"{path} is in use, so it couldn't be checked.")
            _check_whole(opened, path, damaged, database)
        finally:
            opened.close()
    except (Database.Error, UnicodeDecodeError):
        raise BadCopy(damaged) from None


def check_live(path: Path, database: str = "default") -> None:
    """Raise BadCopy unless the database in use, at `path`, is whole, by the same checks as a
    copy. Of the files, each must also be as it was kept. Anything that stops a check from
    running raises it too: what isn't known to be whole isn't taken to be. That may be no more
    than another program holding it, so what is said then doesn't call it damaged.

    It reads on a connection of its own that can't write, so saving goes on meanwhile. Not to
    be called while this process holds the write lock, which would hold saving off.
    """
    path = Path(path)
    try:
        if not path.stat().st_size:
            raise BadCopy(f"There is no database at {path}: the file is empty.")
        with contextlib.closing(open_file(path, "database", read_only=True)) as opened:
            _check_whole(opened, path, f"The database at {path} is damaged.", database)
            if database == "files" and (damaged := store.damaged_in(opened)):
                raise BadCopy(f"Damaged files in the database at {path}: {', '.join(damaged)}.")
    except BadCopy:
        raise
    except FileNotFoundError:
        raise BadCopy(f"There is no database at {path}.") from None
    except Exception:
        raise BadCopy(
            f"The database at {path} couldn't be checked: it may only have been busy, or it may "
            "be damaged."
        ) from None


def _check_whole(opened, path, damaged, database):
    """SQLite's check, SQLCipher's, and that the tables are ours."""
    if opened.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise BadCopy(damaged)
    # Every page's checksum, those that hold nothing just now too.
    if opened.execute("PRAGMA cipher_integrity_check").fetchall():
        raise BadCopy(damaged)
    tables = {
        name for (name,) in opened.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if not tables.issuperset(_TABLES[database]):
        raise BadCopy(f"{path} is not a bunnyarchives database: it lacks our tables.")
    if database == "default" and "files_storedfile" in tables:
        raise BadCopy(f"{path} is the database of uploaded files, not the main one.")


def _refuse_a_missing_database(source):
    """Before anything connects to it, which could make a new, empty one and copy that."""
    try:
        size = source.stat().st_size
    except FileNotFoundError:
        size = 0
    except OSError as error:
        raise CopyFailed(f"Can't look at the database {source}: {error.strerror}.") from None
    if not size:
        raise CopyFailed(
            f"There is no database at {source}, so there is nothing to copy. Check that "
            "BUNNY_DATA_DIR names the folder the database is in."
        )


def _refuse_the_database_as_target(source, target):
    if target.is_dir():
        raise CopyFailed(f"{target} is a folder. Name the file to write.")
    for ending in ("", "-wal", "-shm", "-journal"):
        theirs = Path(f"{source}{ending}")
        # By name, and, where both are there, by which file they are: neither opens one.
        if target.resolve() == theirs.resolve() or (
            target.exists() and theirs.exists() and os.path.samefile(target, theirs)
        ):
            raise CopyFailed(f"{target} is the database itself. Name another file.")


def _copy_bytes(pairs):
    """Copy each (from, to) in turn, in a process of its own. See the top of this file."""
    names = [str(name) for pair in pairs for name in pair]
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-c", _COPY, *names],
            env={},  # so that it is told nothing, such as where the key file is
            capture_output=True,
            timeout=COPY_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise CopyFailed(f"Couldn't copy the database in {COPY_SECONDS} seconds.") from None
    if done.returncode:
        why = done.stderr.decode(errors="replace").strip() or "the copying process was stopped"
        raise CopyFailed(f"Couldn't copy the database: {why}.")


def _put_in_place(made, target):
    # The checks have moved everything into the one file. Make sure of it: whatever was still
    # beside it would be left behind.
    for ending in ("-wal", "-journal"):
        beside = Path(f"{made}{ending}")
        if beside.exists() and beside.stat().st_size:
            raise CopyFailed("The copy couldn't be made into one file.")
    # SQLite would take what is beside the name being written over for part of the new file.
    for ending in ("-wal", "-shm", "-journal"):
        Path(f"{target}{ending}").unlink(missing_ok=True)
    _sync(made)
    os.replace(made, target)
    _sync(target.parent)


def _sync(path):
    """Wait until it is on the disk, so that it is still there if the power goes."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
