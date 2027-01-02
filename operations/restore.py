"""Restoring: which backup is put back, and putting it where the databases are.

`manage.py restore_backup` does it, run by "sudo bunny restore" with the site stopped. After
it come the migrations, and repeating what was removed since the backup
(operations.removals.repeat_missing). See docs/running/restore.md.

Only the databases are put back, the main one and that of the uploaded files. A backup from
before there were files holds the main one alone. The settings and the Caddyfile in a backup are
the server's that made it: a practice server that took them would think it was the real one.
"""

import errno
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection, connections
from django.db.migrations.loader import MigrationLoader

from cipherdb.base import Database, open_file
from core import tidy
from operations import backup, closed, removals
from operations.copy import BadCopy, check_live

# How hard it looks: this many of one day's backups, and this many days that have something.
TRIES_A_DAY = 6
DAYS_TRIED = 5
# Asked this often, with a pause between, before a backup is said to be out of reach.
TRIES_TO_READ = 3
RETRY_PAUSE_SECONDS = 10
SPARE_BYTES = 256 * 1024 * 1024  # free disk wanted beyond the size of what is fetched

# Folders in the data folder: what restores have replaced, and what one is fetching.
ASIDE = "before-restore"
FETCHING = "restoring"
# How long a database that was set aside is kept: as long as backups are, so that what has been
# purged doesn't stay on the disk for good.
KEEP_ASIDE = timedelta(days=30)
# The names put_in_place gives: when it was set aside, and some letters of its own.
_SET_ASIDE = re.compile(r"(\d{8}T\d{6}Z)-[a-z0-9_]{8}")
# The copies of the database that updates and installs make, and how long one is kept: a copy
# holds what has been purged since it was made. An update also keeps no more than the last
# three.
UPDATE_COPIES = "before-update"
KEEP_UPDATE_COPY = timedelta(days=30)
# The names deploy/bunny and deploy/install.sh give them: when it was made, to the nanosecond,
# and the version it was made from.
_COPY_NAME = r"([0-9]{8}T[0-9]{6})\.[0-9]{9}Z-(?:[0-9a-f]{12}|install)\.sqlite3"
_UPDATE_COPY = re.compile(_COPY_NAME)
# The folder that a copy which was cut off leaves, with what it had copied, named after the
# copy by operations.copy.
_UPDATE_COPY_LEFT = re.compile(rf"\.{_COPY_NAME}\.copying-[a-z0-9_]{{8}}")


class NoBackup(Exception):
    """No backup can be put back. Its text says what there is."""


class NeedsUpdate(Exception):
    """The backup was made by a newer version of the program than this."""


class Unreadable(Exception):
    """A newer backup is, or may be, there and couldn't be had, and nobody has said to go
    on to an older one.
    """


class NoRoom(Exception):
    """The disk is too full to fetch a backup."""


class PartDone(Exception):
    """put_in_place failed after it may have replaced, or moved aside, part of what was there."""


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
    names: tuple[str, ...]  # the databases in it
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


def find_backup(
    work: Path, go_older: Callable[[str], bool] = lambda question: False, setting_aside: int = 0
) -> Found:
    """Fetch the newest backup that is whole into a folder under `work`, which must be empty.

    A backup that is fetched and found damaged is passed over, and said. One that can't be
    fetched, and a day that can't be listed, is tried again, and then passed over only if
    `go_older`, told what would be lost, says so: it may only be out of reach just now.
    `setting_aside` is the room that keeping what is there will take, over and above the backup.

    Raises NoBackup, NeedsUpdate, Unreadable or NoRoom.
    """
    try:
        _tried(backup.check_reading)
    except backup.BackupFailed as failed:
        raise Unreadable(
            f"The storage couldn't be read, after {TRIES_TO_READ} tries. {failed} Try again later."
        ) from None
    skipped, days = [], 0
    for day in backup.recent_days():
        try:
            copies = _tried(lambda day=day: backup.copies_of(day))
        except backup.BackupFailed as failed:
            what = f"What is stored for {day} couldn't be read, after {TRIES_TO_READ} tries."
            _pass_over(
                go_older,
                f"{what} {failed}",
                f"If an older backup is used, everything saved on {day} is lost, and "
                "everything else saved since that older one.",
            )
            skipped.append(f"{what} {failed}")
            continue
        if not copies:
            continue
        days += 1
        agreed = False  # to leaving behind a backup of this day that can't be fetched
        for number, snapshot in enumerate(copies[:TRIES_A_DAY]):
            into = work / f"{day}-{number}"
            made = f"{snapshot.made_at:%Y-%m-%d %H:%M} UTC"
            _check_room(work, snapshot.size, setting_aside)
            try:
                _tried(lambda snapshot=snapshot, into=into: _fetch(snapshot, into))
                names = backup.check_fetched(into)
                # The main one says which version made the backup. The other may be ahead of
                # it, after an update that went back, which does no harm.
                unknown = _unknown_changes(into / backup.MAIN)
            except (backup.BackupFailed, OSError) as failed:
                _check_for_full_disk(failed)
                why = failed.strerror if isinstance(failed, OSError) else failed
                what = f"The backup of {made} couldn't be fetched, after {TRIES_TO_READ} tries."
                if not agreed:
                    _pass_over(
                        go_older,
                        f"{what} {why}",
                        f"If an older one is used, everything saved between it and {made} is "
                        "lost, and everything saved since.",
                    )
                    agreed = True
                skipped.append(f"{what} {why}")
            except (BadCopy, Database.Error):
                _check_room(work, 0)  # a full disk mustn't pass for a damaged backup
                skipped.append(f"The backup of {made} is damaged, or was made with another key.")
            else:
                if unknown:
                    raise NeedsUpdate(
                        f"The backup of {made} has database changes that this version doesn't "
                        f"know ({', '.join(unknown)}), so it was made by a newer version."
                    )
                contents = describe(into / backup.MAIN)
                return Found(snapshot, into, names, contents, tuple(skipped))
            shutil.rmtree(into, ignore_errors=True)
        if days >= DAYS_TRIED:
            break
    if not days:
        raise NoBackup(f"There is no backup in storage from the last {backup.LOOK_BACK_DAYS} days.")
    raise NoBackup(
        "Not one backup could be used. If every one of them is damaged, the keys on this "
        "server are most likely not the ones they were made with. " + " ".join(skipped)
    )


def _tried(do):
    """Do it, and again if it fails: a passing trouble mustn't cost anything."""
    for turn in range(1, TRIES_TO_READ + 1):
        try:
            return do()
        except (backup.BackupFailed, OSError) as failed:
            _check_for_full_disk(failed)
            if turn == TRIES_TO_READ:
                raise
            time.sleep(RETRY_PAUSE_SECONDS)


def _fetch(snapshot, into):
    shutil.rmtree(into, ignore_errors=True)  # what a try before this one left
    backup.fetch(snapshot, into)


def _pass_over(go_older, what, lost):
    if not go_older(f"{what} {lost}"):
        raise Unreadable(f"{what} Stopped, so that no more is lost than need be. Try again later.")


ROOM = 'Make room (see "If the disk is full" in docs/running/server.md), then restore again.'


def _check_room(folder, size, setting_aside=0):
    needed = (size or 0) + setting_aside + SPARE_BYTES
    free = shutil.disk_usage(folder).free
    if free < needed:
        also = " and keep what is here" if setting_aside else ""
        raise NoRoom(
            f"The disk has too little room: {free >> 20} MB is free, and about {needed >> 20} "
            f"MB is wanted to fetch a backup{also}. {ROOM}"
        )


def _check_for_full_disk(failed):
    if getattr(failed, "errno", None) == errno.ENOSPC or "no space left" in str(failed).lower():
        raise NoRoom(f"The disk has too little room to fetch a backup. {ROOM}")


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


def put_in_place(new: Path, database: Path, aside: Path, *, also=()) -> None:
    """Move the database that is there, if any, into a folder of its own in `aside`, and put
    the file `new` where it was. `also` is more such pairs, of a new file and a database; with
    no new file, that database is only moved aside. Nothing is written over, and nothing is lost
    if this is cut off anywhere: run again, it finishes.

    Every old one is kept, all in the one folder, before any is replaced. If that fails,
    nothing has been touched and the folder is taken away again. Raises PartDone if it fails
    after that, and OSError if before.
    """
    pairs = [(new, Path(database)), *((other, Path(there)) for other, there in also)]
    if there := [database for _, database in pairs if database.exists()]:
        aside.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept = Path(tempfile.mkdtemp(prefix=f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-", dir=aside))
        try:
            for database in there:
                _keep(database, kept)
            for folder in (kept, aside, aside.parent):
                _sync(folder)
        except BaseException:
            # Each is still where it was, so this holds nothing that isn't elsewhere. Left, it
            # would fill the disk a bit more each time the restore was run again.
            shutil.rmtree(kept, ignore_errors=True)
            raise
    try:
        for new, database in pairs:
            # SQLite would take what is beside the old one for part of the new one.
            for suffix in ("-wal", "-shm", "-journal"):
                Path(f"{database}{suffix}").unlink(missing_ok=True)
            if new is None:
                database.unlink(missing_ok=True)
            else:
                os.chmod(new, 0o600)
                _sync(new)
                os.replace(new, database)
            _sync(database.parent)
    except OSError as failed:
        raise PartDone(str(failed)) from failed


def _beside(database: Path) -> list[Path]:
    """What is beside the database that holds changes not yet in the file itself."""
    beside = [Path(f"{database}{suffix}") for suffix in ("-wal", "-journal")]
    return [path for path in beside if path.exists()]


def room_to_set_aside(databases) -> int:
    """How much of the disk put_in_place will take to keep these. One with nothing beside it is
    kept by a second name, which takes none.
    """
    return sum(
        path.stat().st_size
        for database in databases
        if database.exists() and (beside := _beside(database))
        for path in (database, *beside)
    )


def _keep(database: Path, kept: Path) -> None:
    """Put the database, and what is beside it, in the folder `kept` too."""
    if beside := _beside(database):  # they go with it
        # Copies, not second names: once these are gone from beside the old file, and until
        # the new one takes its place, whatever opens it must not touch what is kept.
        for path in (database, *beside):
            shutil.copyfile(path, kept / path.name)
            os.chmod(kept / path.name, 0o600)
            _sync(kept / path.name)
    else:
        # A second name for it, so that it stays where it is until the new one does.
        os.link(database, kept / database.name)


def clear_aside(now: datetime) -> int:
    """Delete the databases that restores set aside more than KEEP_ASIDE before `now`, and
    what a cut-off restore had fetched that long ago. Returns how many folders went.

    The daily tidy does this (operations.apps). Only a folder with a name that put_in_place
    gave goes, and its age is read from the name: a database moved aside keeps the time it was
    last written, which can be far older. So a folder renamed stays for good. Nothing goes
    while a restore is unfinished. Nor while the site is closed after one, nor unless the
    database passes its checks: tidy.Kept is raised then, saying what was kept.
    """
    if closed.restore_unfinished():
        return 0
    data = Path(settings.DATA_DIR)
    due = []
    for folder in _folders(data / ASIDE):
        if not (named := _SET_ASIDE.fullmatch(folder.name)):
            continue
        try:
            when = datetime.strptime(named[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        if now - when > KEEP_ASIDE:
            due.append(folder)
    for folder in _folders(data):
        if folder.name == FETCHING:
            if now - datetime.fromtimestamp(folder.lstat().st_mtime, UTC) > KEEP_ASIDE:
                due.append(folder)
    _keep_if_they_may_be_needed(due, "old databases that restores set aside or had fetched")
    for folder in due:
        shutil.rmtree(folder)
    return len(due)


def clear_update_copies(now: datetime) -> int:
    """Delete the copies of the database from before updates that were made more than
    KEEP_UPDATE_COPY before `now`, and what copies cut off that long ago left. Returns how
    many went.

    The daily tidy does this (operations.apps). Only a file with a name that deploy/bunny or
    deploy/install.sh gave goes, or a folder named for such a file as operations.copy names
    what it works in, and its age is read from the name. Links are not followed. Nothing goes
    while a restore is unfinished. Nor while the site is closed after one, nor unless the
    database passes its checks: while it is damaged, missing or empty the copies may be all
    that is left, and their being there stops deploy/install.sh from making a new one.
    tidy.Kept is raised then, saying what was kept.

    The copy that an unfinished update has to go back to is kept by deploy/bunny, which runs
    no tidy while there is a note of one. That note is root's, so it can't be read here.
    """
    if closed.restore_unfinished():
        return 0
    copies, left = [], []
    try:
        with os.scandir(Path(settings.DATA_DIR) / UPDATE_COPIES) as entries:
            for entry in entries:
                if named := _UPDATE_COPY.fullmatch(entry.name):
                    found, right_kind = copies, entry.is_file(follow_symlinks=False)
                elif named := _UPDATE_COPY_LEFT.fullmatch(entry.name):
                    found, right_kind = left, entry.is_dir(follow_symlinks=False)
                else:
                    continue
                if not right_kind:
                    continue
                try:
                    when = datetime.strptime(named[1], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
                except ValueError:
                    continue
                if now - when > KEEP_UPDATE_COPY:
                    found.append(Path(entry.path))
    except FileNotFoundError:
        return 0
    _keep_if_they_may_be_needed(copies + left, "old copies of the database from before updates")
    for copy in copies:
        copy.unlink()
    for folder in left:
        shutil.rmtree(folder)  # a link inside goes, and not what it leads to
    return len(copies) + len(left)


def _keep_if_they_may_be_needed(due: list[Path], what: str) -> None:
    """Raise tidy.Kept, so that nothing in `due` is deleted, while the site is closed after a
    restore, which may yet prove to be the wrong one, or unless both databases pass their checks
    now. Those take a while on a big one, so nothing is checked while nothing is due.
    """
    if not due:
        return
    if closed.is_closed():
        why = "the site is closed after a restore, and until it is opened they may be needed."
        then = (
            "Check the restored site. Once it is opened (sudo bunny open), the next daily tidy "
            "deletes them. If one may still be needed, tell whoever writes the program first."
        )
    else:
        try:
            for alias in backup.ALIASES.values():
                check_live(connections[alias].settings_dict["NAME"], alias)
        except BadCopy as failed:
            why = f"they may be the only good data left. {failed}"
            then = "Delete nothing, and tell whoever writes the program."
        else:
            return
    data = Path(settings.DATA_DIR)
    names = ", ".join(sorted(str(path.relative_to(data)) for path in due))
    raise tidy.Kept(
        f"Nothing was deleted of the {what}: {why}\n"
        f"Kept, though past 30 days ({len(due)} in {data}): {names}\n"
        f"{then}"
    )


def _folders(folder: Path) -> list[Path]:
    """The folders in `folder`, not counting links to folders. None if it isn't there."""
    try:
        with os.scandir(folder) as entries:
            return [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []


def _sync(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
