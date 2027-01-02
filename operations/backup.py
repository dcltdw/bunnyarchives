"""Hourly backups: the databases, the settings file and the Caddyfile, sent with restic.

Where they go is BUNNY_BACKUPS: a folder's full path, or an address that begins "s3:". Left out on
a server, it is worked out from BUNNY_BACKUPS_BUCKET, which the server has had in its settings
since its first start. A practice server works nothing out and never backs up. With neither, as on
a developer's computer, there are no backups.

Each day, by UTC, has a restic "repository" of its own, such as .../daily/2026-12-29, so that no
backup needs a file older than itself: the storage removes files 30 days after they were stored.
The server can't delete them sooner, apart from restic's own lock files.

restic gets the "backup" key as its password, in the environment, and nothing else of ours: not
where the key file is, and nothing that would let it sign in to AWS as whoever runs this. On the
server it signs in as the server itself. Everything it is given is already encrypted, or holds no
secret.

Nothing is backed up until the site has been set up. A server built again starts with an empty
database, and a backup of that would be the newest one, ahead of what has to be put back.

Nothing is backed up either while the site is closed for a restore (operations.closed), so that
a database that is half restored, or not yet checked, can't become the newest backup.

Nothing is written either to storage that holds backups this server neither made nor restored
from (NotOurs), until a person confirms with "sudo bunny backup --confirm". A server built
again and set up as new would otherwise put its backups ahead of the real ones. Notes in the
data folder name the storage that is this server's: every one it has written to, or been said to
have. They are in no backup and no settings file, so a server built again has none.

A restore can read from a copy of the backups as they were at a chosen time (reading_from), which
deploy/backups_as_of.py makes beside the folder that is written to. Nothing is written to one.

A backup counts as good, and its time is kept (last_good), only once restic has succeeded and
lists it. The first of a day also fetches the newest of the day before, and opens it: until that
has worked, no backup of the day counts as good, though each is still stored.
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import connections

from bunnyarchives import asof
from bunnyarchives.keys import get_key
from cipherdb.base import open_file
from core import policies
from files import store
from operations import closed, storage
from operations.copy import BadCopy, CopyFailed, check_copy, copy_database

MAIN = "bunnyarchives.sqlite3"
FILES = "bunnyarchives-files.sqlite3"  # the uploaded files (files)
# The database files, by the names a backup holds them by, in the order they are copied. The
# main one first: a file is kept before anything names it, so every file that one names is in
# the other. (A file that stops being used is kept for a day more: files.store.forget_unused.)
BACKED_UP = (MAIN, FILES)
ALIASES = {MAIN: "default", FILES: "files"}  # what settings.DATABASES calls them
SETTINGS_FILE = Path("/etc/bunnyarchives/site.env")  # it holds no secrets
BUCKET_REGION = "us-west-2"  # where the storage stack puts the backups bucket

TAKES_AT_MOST = 45 * 60  # seconds for one backup, all of restic's waiting and retrying included
LOOKING_TAKES_AT_MOST = 10 * 60  # for one question about what is stored
# How far back newest_copies looks. The storage keeps a file for 30 days, and removes it some
# time after that.
LOOK_BACK_DAYS = 40
# A day's set whose making was cut off can't be finished or removed, so another is made beside it,
# with "-2" and then "-3" after the date.
SETS_A_DAY = 3

_SWITCH = {"": False, "0": False, "off": False, "1": True, "on": True}
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
# A backups address in a bucket, which a copy can be beside: the bucket is what is taken from it.
_IN_A_BUCKET = re.compile(r"s3:(?:https://)?[^/]*\.amazonaws\.com/([^/]+)/daily")
_copy = None  # the copy that backups are read from just now, if from one (reading_from)
_NO_SET = 10  # how restic exits when there is nothing at the place it is given
# This server's notes, in its own folder.
_OURS = "backs-up-to"  # the storage that is its own, one a line: none is ever taken off
_GOOD_AT = "last-good-to"  # where the last good backup went, should _OURS be damaged
_REFUSED = "refused"  # the storage last refused, and the newest there, for "bunny status"


class BackupFailed(Exception):
    """No good backup was made, or what is stored couldn't be read. Its text says why."""


class AlreadyRunning(Exception):
    """Another backup is being made, so this one wasn't."""


class Refused(Exception):
    """A practice server makes no backups."""


class NotSetUp(Exception):
    """The site hasn't been set up, so there is nothing to back up yet."""


class Closed(Exception):
    """The site is closed while a restore is checked, so no backup is made."""


class NotOurs(Exception):
    """The storage holds backups that this server neither made nor restored from, so nothing
    was written. Its text says what to do.
    """

    def __init__(self, newest: datetime):
        super().__init__(
            "No backup was made, and nothing was written to the backups storage. It already "
            "holds backups that this server neither made nor restored from: the newest was made "
            f"{when_made(newest)}. A backup of this server would be newer, and a restore would "
            "take it instead of them. No backups are made until you do one of these:\n"
            "  - To put the stored backups back onto this server, read docs/running/restore.md, "
            "then run: sudo bunny restore --replace\n"
            "  - If what is on this server now is what should be backed up there, run: "
            "sudo bunny backup --confirm\n"
            "If this site was in use here and hasn't been rebuilt or moved, do neither, and "
            "tell whoever writes the program."
        )


@dataclass(frozen=True)
class Snapshot:
    day: date  # whose set it is in
    id: str
    made_at: datetime
    size: int | None = None  # of what is in it, if restic says


def practice_server() -> bool:
    value = os.environ.get("BUNNY_PRACTICE", "")
    if value not in _SWITCH:
        raise BackupFailed(f"BUNNY_PRACTICE is {value!r}. Use 1 or on, or 0 or off.")
    return _SWITCH[value]


def destination(*, reading=False) -> str | None:
    """Where the days' sets are kept, or None if there are no backups here.

    A practice server works out nowhere to write to. With `reading` it does work out where to
    read from, to restore what a real server stored.
    """
    given = os.environ.get("BUNNY_BACKUPS")
    if given:
        if not (given.startswith("s3:") or os.path.isabs(given)):
            raise BackupFailed(
                f"BUNNY_BACKUPS is {given!r}. Give a folder's full path, or an address that "
                'begins "s3:".'
            )
        return given.rstrip("/")
    bucket = os.environ.get("BUNNY_BACKUPS_BUCKET")
    if not bucket or (not reading and practice_server()):
        return None
    if not _BUCKET.fullmatch(bucket):
        raise BackupFailed(f"BUNNY_BACKUPS_BUCKET is {bucket!r}, which is not a bucket's name.")
    return f"s3:s3.{BUCKET_REGION}.amazonaws.com/{bucket}/daily"


def back_up(now: datetime, *, copied=None, within=TAKES_AT_MOST) -> None:
    """Make a backup, as of `now`, and keep the time if it is good.

    `copied` is called once the databases have been copied, after which they aren't touched.
    All of restic's work is given up on after `within` seconds. Where there are no backups it
    does nothing. Raises BackupFailed, CopyFailed, Refused, Closed, NotSetUp, NotOurs or
    AlreadyRunning.
    """
    if now.utcoffset() is None:
        raise ValueError("The time of a backup needs a time zone.")
    now = now.astimezone(UTC).replace(microsecond=0)
    stored = _where_to_write()
    if stored is None:
        return
    give_up = time.monotonic() + within
    folder = _own_folder()
    lock = os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning("A backup is already running.") from None
        _clear_leftovers(folder)
        # Asked before anything is copied: what is in use now is in a copy made after it.
        used, not_asked = _files_in_use()
        files = _collect(folder / "files")
        # So that nothing of ours has a database open while the files are sent.
        _close_databases()
        if copied:
            copied()
        # Before anything is written there.
        newest = _newest_of_others(stored, give_up)
        if newest:
            _write(folder / _REFUSED, f"{stored}\n{newest.isoformat()}")
            raise NotOurs(newest)
        repository = _set_to_write(stored, now.date(), give_up)
        # Noted once there is a set to write to, so that a wrong setting that can't be written
        # to isn't, and before anything is sent, as a backup that is stored and then fails must
        # not leave this server taking it for another's.
        _note_as_ours(stored)
        if last_good() is not None and _note(_GOOD_AT) is None:
            _write(folder / _GOOD_AT, stored)  # backing up since before these notes were kept
        _send(repository, folder / "files", files, now, give_up)
        _check_the_day_before(stored, now.date(), folder, give_up)
        _check_the_uploaded_files(folder / "files" / FILES, used, not_asked)
        # Before last-good, so that one without the other is from before these notes.
        _write(folder / _GOOD_AT, stored)
        _write(folder / "last-good", now.isoformat())
    finally:
        os.close(lock)


def others_backups(*, checked=None) -> datetime | None:
    """When the newest backup in the storage was made, if this server neither made nor restored
    from what is there, and so writes nothing until a person confirms. None if it may write.

    `checked` is called once the database has been looked at, before the storage is. Raises
    what back_up does where no backup can be made at all.
    """
    stored = _where_to_write()
    if stored is None:
        return None
    _close_databases()
    if checked:
        checked()
    return _newest_of_others(stored, time.monotonic() + TAKES_AT_MOST)


def refused() -> datetime | None:
    """When the newest backup was made that a backup here was last refused over, if that still
    stands. From this server's notes alone, so that "bunny status" never waits for the storage.
    """
    note = _note(_REFUSED)
    if note is None or closed.is_closed():
        return None
    try:
        about, newest = note.decode().split("\n")
        newest = datetime.fromisoformat(newest)
    except ValueError:
        return None
    stored = destination()
    return None if about != stored or _is_ours(stored) else newest


def claim() -> None:
    """Note that the backups in storage are this server's to add to: it has restored from them,
    or a person has said so.
    """
    stored = None if practice_server() else destination()
    if stored is not None:
        _note_as_ours(stored)


def when_made(when: datetime) -> str:
    """Such as "2026-03-01 10:00 UTC, 3 days ago"."""
    said = f"{when:%Y-%m-%d %H:%M} UTC"
    return said if when > datetime.now(UTC) else f"{said}, {how_long_ago(when)}"


def how_long_ago(when: datetime) -> str:
    """Such as "3 hours ago", of a time that has passed."""
    minutes = int((datetime.now(UTC) - when).total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'} ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours ago"
    return f"{minutes // (24 * 60)} days ago"


def last_good() -> datetime | None:
    """When the last good backup was made, or None if there is none that is known of."""
    try:
        return datetime.fromisoformat((Path(settings.DATA_DIR) / "backup" / "last-good").read_text())
    except (FileNotFoundError, ValueError):
        return None


def newest_copies() -> Iterator[Snapshot]:
    """Every stored backup, the newest first. A day without one is passed over.

    It asks as it goes, so taking the first one asks little. A set that can't be read raises
    BackupFailed: it is never taken for one that isn't there.
    """
    for day in recent_days():
        yield from copies_of(day)


def recent_days() -> Iterator[date]:
    """The days that there can be a backup of, the newest first.

    In a copy they go back from the time it is of, not from today: a copy made of a time long
    past is kept for 30 days more.
    """
    newest = _today() if _copy is None else asof.time_of(_copy).date()
    # From the day after, in case this computer's clock is behind the one that made them.
    for back in range(-1, LOOK_BACK_DAYS + 1):
        yield newest - timedelta(days=back)


def copies_of(day: date) -> list[Snapshot]:
    """One day's backups, the newest first. Raises BackupFailed if they can't be read."""
    return _newest_of(_stored(), day)


def check_reading() -> None:
    """Raise BackupFailed, saying why, if what is stored can't be read at all."""
    # Asking about a place where nothing is fails only if the asking does.
    _exists(f"{_stored()}/reach-check", time.monotonic() + LOOKING_TAKES_AT_MOST)


def fetch(snapshot: Snapshot, into: Path) -> None:
    """Put a backup's files in the folder `into`, which must be empty or not be there."""
    _restore(_stored(), snapshot, Path(into), time.monotonic() + TAKES_AT_MOST)


def _restore(stored, snapshot, into, give_up):
    if into.exists() and any(into.iterdir()):
        raise BackupFailed(f"A backup is only fetched into an empty folder, and {into} isn't one.")
    into.mkdir(mode=0o700, parents=True, exist_ok=True)
    repository, _ = _day_set(stored, snapshot.day, give_up)
    if repository is None:
        raise BackupFailed(f"There is no backup of {snapshot.day} in storage.")
    _restic(repository, "restore", "--no-lock", snapshot.id, "--target", into, by=give_up)


def _check_the_day_before(stored, day, folder, give_up):
    """Once a day, see that what was stored yesterday can really be had back."""
    note = folder / "checked"
    try:
        if note.read_text() == day.isoformat():
            return
    except FileNotFoundError:
        pass
    before = day - timedelta(days=1)
    into = folder / "checking"
    try:
        newest = _newest_of(stored, before, give_up)
        if newest:
            _restore(stored, newest[0], into, give_up)
            check_fetched(into)
    except (BackupFailed, CopyFailed, OSError) as failed:
        raise BackupFailed(
            f"The newest backup of {before} couldn't be fetched and opened, so this one doesn't "
            f"count as good, though it was stored. {failed}"
        ) from None
    finally:
        shutil.rmtree(into, ignore_errors=True)
    _write(note, day.isoformat())


def check_fetched(folder: Path) -> tuple[str, ...]:
    """Check the databases of a backup fetched into `folder`, and return their names. Raises
    BadCopy. One from before there were files holds the main one alone; one from since, as its
    main database tells, is bad without both.
    """
    check_copy(folder / MAIN, ALIASES[MAIN])
    if not (folder / FILES).exists():
        if not _made_with_files(folder / MAIN):
            return (MAIN,)
        raise BadCopy(f"{folder} lacks the database of uploaded files.")
    check_copy(folder / FILES, ALIASES[FILES])
    return BACKED_UP


def _made_with_files(main) -> bool:
    opened = open_file(main, "database", read_only=True)
    try:
        return bool(
            opened.execute("SELECT 1 FROM django_migrations WHERE app = 'files'").fetchone()
        )
    finally:
        opened.close()


def _files_in_use():
    """The ids of the uploaded files in use, or None if nothing can say (files.store). And
    what kind of error asking raised, or None.
    """
    try:
        return store.in_use(), None
    except Exception as failed:
        return None, type(failed).__name__


def _check_the_uploaded_files(path, used, not_asked):
    """See that the copy just sent has every file in use, and that each it has is as it was
    kept. SQLite's checks, which a copy has passed, tell neither. The backup is stored either
    way: the main database in it, and every other file, can be had from it.
    """
    opened = open_file(path, "database", read_only=True)
    try:
        bad = store.damaged_in(opened)
        if used is not None:
            bad += store.missing_from(opened, used)
    finally:
        opened.close()
    if not_asked:
        raise BackupFailed(
            f"Which uploaded files are in use couldn't be found out ({not_asked}), so this "
            "backup doesn't count as good, though it was stored. Tell whoever writes the program."
        )
    if bad:
        raise BackupFailed(
            f"{len(bad)} uploaded file{' is' if len(bad) == 1 else 's are'} damaged or missing "
            f"({', '.join(bad[:10])}), so this backup doesn't count as good, though it was "
            "stored. Tell whoever writes the program. If a file matters, it may be had from an "
            "older backup, restored somewhere else: try that first. Then give it up with "
            '"sudo bunny manage accept_lost_file <id>" (docs/running/server.md).'
        )


# ------------------------------------------------------------------ this server's side


def _where_to_write() -> str | None:
    """Where a backup would go now, or None if there are no backups here. Raises Refused,
    Closed or NotSetUp where none may be made.
    """
    if practice_server():
        raise Refused("This is a practice server, so it makes no backups.")
    stored = destination()
    if stored is None:
        return None
    if closed.is_closed():
        raise Closed(
            "The site is closed while a restore is checked, so no backup is made. They begin "
            "again after: sudo bunny open"
        )
    # The test the site itself goes by. Setup, once finished, stays finished, so what is copied
    # for a backup is of a set-up site too.
    if not policies.setup_is_finished():
        raise NotSetUp("The site isn't set up yet, so there is nothing to back up.")
    return stored


def _newest_of_others(stored, give_up) -> datetime | None:
    """As others_backups, of the storage `stored`. Storage that can't be read raises
    BackupFailed: it is never taken for empty.
    """
    if _is_ours(stored):
        return None
    for day in recent_days():
        if found := _newest_of(stored, day, give_up):
            return found[0].made_at
    return None


def _is_ours(stored) -> bool:
    """By this server's notes alone. A server built again has none of them."""
    noted, good_at = _note(_OURS), _note(_GOOD_AT)
    if noted is None and good_at is None:
        return last_good() is not None  # backing up since before these notes were kept
    return stored.encode() in (noted or b"").split(b"\n") or stored.encode() == good_at


def _note(name) -> bytes | None:
    try:
        return (Path(settings.DATA_DIR) / "backup" / name).read_bytes()
    except FileNotFoundError:
        return None


def _note_as_ours(stored):
    noted = (_note(_OURS) or b"").split(b"\n")
    if stored.encode() not in noted:
        lines = [line for line in (*noted, stored.encode()) if line]
        _write(_own_folder() / _OURS, b"".join(line + b"\n" for line in lines))


def _today() -> date:
    return datetime.now(UTC).date()


def _own_folder() -> Path:
    """Where the copy that is sent is kept, with the lock and the notes."""
    folder = Path(settings.DATA_DIR) / "backup"
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    return folder


def _clear_leftovers(folder):
    """What a run that was killed left. Only call it while holding the lock."""
    shutil.rmtree(folder / "checking", ignore_errors=True)
    for left in (folder / "files").glob(".*.copying-*"):
        shutil.rmtree(left, ignore_errors=True)


def _collect(files: Path) -> list:
    """Put what is backed up in one folder, and return the names. The database copies stay
    there, still encrypted, and each run writes over them.
    """
    files.mkdir(mode=0o700, exist_ok=True)
    for name in BACKED_UP:  # in this order
        copy_database(files / name, ALIASES[name])
    names = list(BACKED_UP)
    for name, source in (
        ("site.env", SETTINGS_FILE),  # a developer's computer has none
        ("Caddyfile", Path(settings.BASE_DIR) / "deploy" / "Caddyfile"),
    ):
        try:
            data = Path(source).read_bytes()
        except FileNotFoundError:
            (files / name).unlink(missing_ok=True)
            continue
        _write(files / name, data)
        names.append(name)
    return names


def _close_databases():
    for alias in ALIASES.values():
        connections[alias].close()


def _write(path, content):
    """Whole or not at all, and readable by its owner only."""
    data = content.encode() if isinstance(content, str) else content
    new = Path(f"{path}.new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)


# ------------------------------------------------------------------ the storage's side


def _stored() -> str:
    """Where backups are read from: here alone, so that a restore can be pointed elsewhere."""
    stored = destination(reading=True)
    if stored is None:
        raise BackupFailed("Backups aren't set up here: BUNNY_BACKUPS isn't set.")
    return stored if _copy is None else _beside(stored, _copy)


@contextmanager
def reading_from(name):
    """While it lasts, backups are read from the copy `name` of them, or as usual if it is None.
    Where they are written to stays as it is. Raises BackupFailed for a name of another shape.
    """
    global _copy
    if name is not None:
        _check_name(name)
    before, _copy = _copy, name
    try:
        yield
    finally:
        _copy = before


def copy_is_of(name) -> datetime:
    """The time that the copy `name` is of. Raises BackupFailed if there is no whole copy of
    that name, or it can't be found out.
    """
    _check_name(name)
    stored = destination(reading=True)
    if stored is None:
        raise BackupFailed("Backups aren't set up here: BUNNY_BACKUPS isn't set.")
    place = _beside(stored, name)
    try:
        if stored.startswith("s3:"):
            bucket = _IN_A_BUCKET.fullmatch(stored)[1]
            said = storage.S3Storage(bucket, name, patient=True).get(asof.WHOLE)
        else:
            said = Path(place, asof.WHOLE).read_bytes()
    except FileNotFoundError:
        raise BackupFailed(
            f"There is no whole copy called {name}. Either the name is wrong, or the copy stopped "
            "part way, or it is more than 30 days old and gone. Make a new one: see "
            '"Going back to an earlier time" in docs/running/restore.md.'
        ) from None
    except (storage.Unreachable, OSError) as failed:
        raise BackupFailed(f"The copy {name} couldn't be read just now. {failed}") from None
    try:
        return _when(json.loads(said)["as_of"])
    except (ValueError, TypeError, KeyError):
        raise BackupFailed(
            f"What the copy {name} says of itself can't be understood. Make a new one."
        ) from None


def _check_name(name):
    if not asof.NAME.fullmatch(name):
        raise BackupFailed(
            f"{name!r} isn't the name of a copy. One looks like "
            "as-of-20260301-1430-made-20260305-1015."
        )


def _beside(stored, name) -> str:
    """Where the copy `name` is: next to the folder that backups are written to."""
    if stored.startswith("s3:") and not _IN_A_BUCKET.fullmatch(stored):
        raise BackupFailed(
            "A copy can only be read where the backups are in a folder called daily of an AWS "
            f"bucket, and they are in {stored}."
        )
    return f"{stored.rsplit('/', 1)[0]}/{name}"


def _sets(stored, day) -> list:
    """The places that a day's set can be, the usual one first."""
    first = f"{stored}/{day.isoformat()}"
    return [first, *(f"{first}-{number}" for number in range(2, SETS_A_DAY + 1))]


def _exists(repository, give_up) -> bool:
    done = _run(repository, "cat", "config", "--no-lock", by=give_up)
    if done.returncode not in (0, _NO_SET):
        raise _failure(done, repository)
    return done.returncode == 0


def _set_to_write(stored, day, give_up) -> str:
    """The day's set, made if there is none. A day has one that can be read: the first of its
    places that restic finds a set at.
    """
    places = _sets(stored, day)
    for repository in places:
        if _exists(repository, give_up):
            return repository
    for repository in places:
        done = _run(repository, "init", by=give_up)
        if done.returncode == 0:
            return repository
        # A set that has its key and not its settings file: see SETS_A_DAY. Anything else
        # that goes wrong must not use up the day's other places.
        if "already contains" not in done.stderr:
            raise _failure(done, repository)
    raise BackupFailed(f"Every one of the sets for {day} is half made, so none can be written.")


def _send(repository, folder, names, now, give_up):
    done = _restic(
        repository,
        "backup", "--json", "--host", "bunnyarchives", "--time", f"{now:%Y-%m-%d %H:%M:%S}",
        *names,
        by=give_up,
        cwd=folder,  # so that the backup holds the names alone, not this server's folders
    )
    made = None
    for line in done.stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("message_type") == "summary":
            made = message.get("snapshot_id")
    listed = _snapshots(repository, give_up) or []
    if not made or not any(each["id"] == made for each in listed):
        raise BackupFailed("restic finished, but doesn't list the new backup.")


def _snapshots(repository, give_up=None) -> list | None:
    """What is in a set, or None if there is no set there."""
    done = _run(repository, "snapshots", "--no-lock", "--json", by=give_up)
    if done.returncode == _NO_SET:
        return None
    if done.returncode:
        raise _failure(done, repository)
    try:
        return json.loads(done.stdout) or []
    except ValueError:
        raise BackupFailed(f"restic's list of {repository} can't be read.") from None


def _day_set(stored, day, give_up=None) -> tuple:
    """Where the day's set is and what it lists, or (None, []) if there is none."""
    for repository in _sets(stored, day):
        listed = _snapshots(repository, give_up)
        if listed is not None:
            return repository, listed
    return None, []


def _newest_of(stored, day, give_up=None) -> list:
    """One day's backups, the newest first."""
    _, listed = _day_set(stored, day, give_up)
    found = [
        Snapshot(
            day,
            each["id"],
            _when(each["time"]),
            (each.get("summary") or {}).get("total_bytes_processed"),
        )
        for each in listed
    ]
    return sorted(found, key=lambda snapshot: snapshot.made_at, reverse=True)


def _when(text):
    return datetime.fromisoformat(text).astimezone(UTC)


# ------------------------------------------------------------------ restic


def _environment():
    """All that restic is told besides its arguments. With no home folder and no AWS_
    variables, the only sign-in it can find is the server's own.
    """
    kept = {name: os.environ[name] for name in ("PATH", "TMPDIR") if name in os.environ}
    return {**kept, "HOME": "/nonexistent", "TZ": "UTC", "RESTIC_PASSWORD": get_key("backup")}


def _run(repository, *arguments, by=None, cwd=None) -> subprocess.CompletedProcess:
    """Run restic on one set. `by` is the monotonic time to give up at."""
    left = LOOKING_TAKES_AT_MOST if by is None else max(by - time.monotonic(), 1)
    command = ["restic", "--no-cache", "--repo", repository, *map(str, arguments)]
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            env=_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=left,
        )
    except subprocess.TimeoutExpired:
        reason = f"Gave up waiting for restic, which was working on {repository}."
    except FileNotFoundError:
        reason = "restic isn't installed, or isn't on PATH."
    # Raised out here, so that the error holds nothing of what restic was given.
    raise BackupFailed(reason)


def _restic(repository, *arguments, by=None, cwd=None):
    """The same, and anything but success is a failure."""
    done = _run(repository, *arguments, by=by, cwd=cwd)
    if done.returncode:
        raise _failure(done, repository)
    return done


def _failure(done, repository) -> BackupFailed:
    said = done.stderr.replace(get_key("backup"), "[hidden]").strip().splitlines()[-4:]
    return BackupFailed(
        f"restic failed (exit {done.returncode}) on {repository}: {' / '.join(said) or 'it said nothing'}"
    )
