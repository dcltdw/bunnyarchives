"""Closing the site while a restore is done and checked.

Two files in the data folder say so, so that a database put back from a backup can't change
them:

* `closed`: only root mode gets past signing in (operations.middleware), and no backup is made
  (operations.backup).
* `restore-unfinished`: a restore has begun to replace the database, and hasn't got as far as
  repeating what was removed since the backup. The site mustn't be served at all while it is
  there, which deploy/bunny sees to. It holds the time of the backup.

deploy/bunny looks for both by name.
"""

import os
from datetime import datetime
from pathlib import Path

from django.conf import settings

CLOSED = "closed"
UNFINISHED = "restore-unfinished"


class Unfinished(Exception):
    """A restore isn't finished, so the site can't be opened."""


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
    if restore_unfinished() is not None:
        raise Unfinished("A restore isn't finished, so the site can't be opened.")
    _remove(CLOSED)


def begin_restore(backup_made_at: datetime) -> None:
    """Close the site, and note that the database is about to be replaced."""
    close()
    _write(UNFINISHED, backup_made_at.isoformat())


def restore_unfinished() -> datetime | None:
    """When the backup of the unfinished restore was made, or None if none is unfinished."""
    try:
        return datetime.fromisoformat(_path(UNFINISHED).read_text())
    except FileNotFoundError:
        return None


def end_restore() -> datetime | None:
    """The restore is finished: the site may be served again, closed. Returns what
    restore_unfinished did.
    """
    made_at = restore_unfinished()
    _remove(UNFINISHED)
    return made_at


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
