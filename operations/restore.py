"""Restoring: which backup is put back, and putting it where the database is.

`manage.py restore_backup` does it, run by "sudo bunny restore" with the site stopped. After
it come the migrations, and repeating what was removed since the backup
(operations.removals.repeat_missing). See docs/running/restore.md.

Only the database is put back. The settings and the Caddyfile in a backup are the server's that
made it: a practice server that took them would think it was the real one.
"""

import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from django.db import DatabaseError, connection
from django.db.migrations.loader import MigrationLoader

from cipherdb.base import Database, open_file
from operations import backup, removals
from operations.copy import BadCopy, check_copy

# How hard it looks: this many of one day's backups, and this many days that have something.
TRIES_A_DAY = 6
DAYS_TRIED = 5


class NoBackup(Exception):
    """No backup can be put back. Its text says what there is."""


class NeedsUpdate(Exception):
    """The backup was made by a newer version of the program than this."""


@dataclass(frozen=True)
class Contents:
    """What a database holds, as far as a person can tell one from another."""

    accounts: int | None  # None: it couldn't be read
    changed: datetime | None  # when something was last changed

    @property
    def text(self) -> str:
        if self.accounts is None:
            return "a database that can't be read"
        said = f"{self.accounts} account{'' if self.accounts == 1 else 's'}"
        if self.changed:
            return f"{said}, last changed {self.changed:%Y-%m-%d %H:%M} UTC"
        return f"{said}, with nothing ever changed"


@dataclass(frozen=True)
class Found:
    snapshot: backup.Snapshot
    folder: Path  # where its files are now
    contents: Contents
    skipped: tuple[str, ...]  # what is newer and couldn't be used, and why


def describe(path: Path) -> Contents:
    try:
        opened = open_file(path, "database", read_only=True)
        try:
            (accounts,) = opened.execute(
                "SELECT count(*) FROM people_person WHERE NOT deleted"
            ).fetchone()
            (changed,) = opened.execute("SELECT max(made_at) FROM core_change").fetchone()
        finally:
            opened.close()
        if changed:
            changed = datetime.fromisoformat(changed).replace(tzinfo=UTC)
    except (Database.Error, ValueError):
        return Contents(None, None)
    return Contents(accounts, changed)


def find_backup(work: Path) -> Found:
    """Fetch the newest backup that is whole into a folder under `work`, which must be empty.

    One that can't be fetched or opened, and a day whose set can't be read, is passed over and
    said. Raises NoBackup, NeedsUpdate, or backup.BackupFailed if the storage can't be read.
    """
    backup.check_reading()
    skipped, days = [], 0
    for day in backup.recent_days():
        try:
            copies = backup.copies_of(day)
        except backup.BackupFailed as failed:
            skipped.append(f"{day}: what is stored for that day couldn't be read. {failed}")
            copies = []
        else:
            if not copies:
                continue
        days += 1
        for number, snapshot in enumerate(copies[:TRIES_A_DAY]):
            into = work / f"{day}-{number}"
            made = f"{snapshot.made_at:%Y-%m-%d %H:%M} UTC"
            try:
                backup.fetch(snapshot, into)
                for name in backup.BACKED_UP:
                    check_copy(into / name)
                (database,) = backup.BACKED_UP
                unknown = _unknown_changes(into / database)
            except backup.BackupFailed as failed:
                skipped.append(f"The backup of {made} couldn't be fetched. {failed}")
            except (BadCopy, Database.Error):
                skipped.append(f"The backup of {made} is damaged, or was made with another key.")
            except OSError as failed:
                skipped.append(f"The backup of {made} couldn't be read here ({failed.strerror}).")
            else:
                if unknown:
                    raise NeedsUpdate(
                        f"The backup of {made} has database changes that this version doesn't "
                        f"know ({', '.join(unknown)}), so it was made by a newer version. "
                        "Install that one first: sudo bunny update <its commit id>."
                    )
                return Found(snapshot, into, describe(into / database), tuple(skipped))
            shutil.rmtree(into, ignore_errors=True)
        if days >= DAYS_TRIED:
            break
    if not days:
        raise NoBackup(f"There is no backup in storage from the last {backup.LOOK_BACK_DAYS} days.")
    raise NoBackup(
        "Not one backup could be used. If every one of them is damaged, the keys on this "
        "server are most likely not the ones they were made with. " + " ".join(skipped)
    )


def _unknown_changes(path) -> list[str]:
    """Database changes that the database at `path` has and this version doesn't know."""
    opened = open_file(path, "database", read_only=True)
    try:
        applied = set(opened.execute("SELECT app, name FROM django_migrations").fetchall())
    finally:
        opened.close()
    loader = MigrationLoader(None, ignore_no_migrations=True)
    known = set(loader.disk_migrations)
    for migration in loader.disk_migrations.values():
        known.update(migration.replaces)
    return sorted(f"{app}.{name}" for app, name in applied - known)


def still_to_send() -> int | None:
    """Send the removals that the database now here still has to, and say how many wait: those
    would not be on the list to be repeated. None if it can't be read, so that isn't known.
    """
    try:
        size = Path(connection.settings_dict["NAME"]).stat().st_size
    except FileNotFoundError:
        size = 0
    if not size or backup.practice_server():  # nothing made on a practice server is sent
        return 0
    try:
        sent, waiting = removals.send_waiting()
        while sent and waiting:  # one run stops after a while
            sent, waiting = removals.send_waiting()
    except DatabaseError:
        return None
    return waiting


def put_in_place(new: Path, database: Path, aside: Path) -> None:
    """Move the database that is there, if any, into a folder of its own in `aside`, and put
    the file `new` where it was. Nothing is written over, and nothing is lost if this is cut
    off anywhere: run again, it finishes.
    """
    database = Path(database)
    if database.exists():
        aside.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept = Path(tempfile.mkdtemp(prefix=f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-", dir=aside))
        # A second name for it, so that it stays where it is until the new one takes its place.
        os.link(database, kept / database.name)
        # These hold changes not yet in the file itself, and go with it.
        for suffix in ("-wal", "-journal"):
            beside = Path(f"{database}{suffix}")
            if beside.exists():
                os.replace(beside, kept / beside.name)
        for folder in (kept, aside, aside.parent):
            _sync(folder)
    # SQLite would take what is beside the old one for part of the new one.
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)
    os.chmod(new, 0o600)
    _sync(new)
    os.replace(new, database)
    _sync(database.parent)


def _sync(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
