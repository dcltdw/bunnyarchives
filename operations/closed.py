"""Closing the site while a restore is done and checked.

Files in the data folder say so, so that a database put back from a backup can't change
them:

* `closed`: only root mode gets past signing in (operations.middleware), and no backup is made
  (operations.backup).
* `restore-unfinished`: a restore has begun to replace the database, and hasn't got as far as
  repeating what was removed since the backup. The site mustn't be served at all while it is
  there, which deploy/bunny sees to. It holds the time of the backup, but that it is there is
  what counts.

deploy/bunny looks for both by name.

A third, `restore-agreed`, lists the removals a person has said may be carried out again.

A fourth, `restore-from`, names the copy of the backups that the unfinished restore is from, if
it is from one, so that running it again doesn't take the newest backup instead.
"""

import json
import os
from datetime import datetime
from pathlib import Path

from django.conf import settings

from bunnyarchives import asof

CLOSED = "closed"
UNFINISHED = "restore-unfinished"
AGREED = "restore-agreed"
FROM = "restore-from"


class Unfinished(Exception):
    """A restore isn't finished, so the site can't be opened."""


class UnknownCopy(Exception):
    """The unfinished restore was from a copy, and which can't be told."""


def close() -> None:
    _write(CLOSED, "")


def is_closed() -> bool:
    try:
        os.stat(_path(CLOSED))
    except FileNotFoundError:
        return False
    except OSError:
        pass  # it can't be told, and a site opened by mistake can't be called back
    return True


def open_site() -> None:
    """Let everyone back in. Raises Unfinished while a restore is."""
    if restore_unfinished():
        raise Unfinished("A restore isn't finished, so the site can't be opened.")
    _remove(CLOSED)


def begin_restore(backup_made_at: datetime, copy: str | None = None) -> None:
    """Close the site, and note that the database is about to be replaced, and from which copy
    of the backups, if from one.
    """
    close()
    if copy is None:
        _remove(FROM)
    else:
        _write(FROM, copy)
    _write(UNFINISHED, backup_made_at.isoformat())


def restore_copy() -> str | None:
    """The copy that the unfinished restore is from. None if none is unfinished, or it is from
    the backups themselves. Raises UnknownCopy if the note of it can't be understood.
    """
    if not restore_unfinished():
        return None
    try:
        name = _path(FROM).read_bytes().decode()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        name = ""
    if not asof.NAME.fullmatch(name):
        raise UnknownCopy(
            "The restore that isn't finished was from a copy of the backups, and which one can't "
            "be read. Run it with the copy's name: sudo bunny restore --from NAME"
        )
    return name


def restore_unfinished() -> bool:
    """Whether a restore is unfinished. Only the note's not being there says it isn't."""
    try:
        os.stat(_path(UNFINISHED))
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def backup_time() -> datetime | None:
    """When the backup of the unfinished restore was made. None if none is unfinished, or if
    the note doesn't say: it is read forgivingly, as a failing disk or a person may have had
    a hand in it, and the commands that remove it must not die of what is in it.
    """
    try:
        made = datetime.fromisoformat(_path(UNFINISHED).read_bytes().decode().strip())
    except (OSError, ValueError):
        return None
    return made if made.utcoffset() is not None else None


def end_restore() -> datetime | None:
    """The restore is finished: the site may be served again, closed. Returns what
    backup_time did.
    """
    made_at = backup_time()
    forget_agreed()
    _remove(UNFINISHED)
    _remove(FROM)  # after: an unfinished restore never loses which copy it is from
    return made_at


def agree(names) -> None:
    """Note the names of the entries on the removal list that a person has agreed to."""
    _write(AGREED, json.dumps(sorted(names)))


def agreed() -> set[str]:
    """What was noted. Nothing if there is no note, or it can't be understood: the person is
    asked again.
    """
    try:
        names = json.loads(_path(AGREED).read_bytes())
    except (OSError, ValueError):
        return set()
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return set()
    return set(names)


def forget_agreed() -> None:
    _remove(AGREED)


def _path(name) -> Path:
    return Path(settings.DATA_DIR) / name


def _write(name, content):
    """Whole or not at all, and on the disk when this returns."""
    path = _path(name)
    new = path.with_name(f"{name}.new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)
    _sync_folder(path.parent)


def _remove(name):
    path = _path(name)
    path.unlink(missing_ok=True)
    _sync_folder(path.parent)


def _sync_folder(folder):
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
