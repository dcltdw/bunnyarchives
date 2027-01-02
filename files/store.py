"""Keeping uploaded files, and forgetting those that nothing uses.

The files are in a database of their own, so keeping one and saving what names it can't be one
transaction. Keep the file first, and then save the record: a failure between the two leaves a
file that nothing uses, which the tidy forgets. Never the other way round, which could leave a
record that names a file there isn't.
"""

import datetime
import hashlib
import logging
import uuid
from collections.abc import Callable, Iterable

from django.db import DatabaseError, transaction
from django.db.models import Max
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core import tidy
from core.models import Change, PartVersion
from files.models import FileBytes, StoredFile

# How long a file has to have been seen unused before it is forgotten.
UNUSED_FOR = datetime.timedelta(days=1)
# As in core.tidy: how far after now the last save may be dated before the clock is taken to be
# behind, and a time before which the program wasn't running.
_SLACK = datetime.timedelta(days=1)
_BEGUN = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
_BATCH = 500

logger = logging.getLogger(__name__)

# What says which files are in use. Each app that names files adds its own as it starts.
_users: list[Callable[[], Iterable[uuid.UUID]]] = []


class Missing(Exception):
    """There is no such file, or not as it was kept."""


class Damaged(Missing):
    """The file is there, and isn't what was kept."""


@sensitive_variables()
def keep(data: bytes) -> uuid.UUID:
    """Keep these bytes, and return the id to name them by. Keep first, then save the record."""
    with transaction.atomic(using=StoredFile.objects.db):
        kept = StoredFile.objects.create(
            size=len(data), sha256=hashlib.sha256(data).hexdigest(), stored_at=timezone.now()
        )
        FileBytes.objects.create(file=kept, data=data)
    return kept.pk


@sensitive_variables()
def read(file_id) -> bytes:
    """The bytes kept as `file_id`. Raises Missing, or Damaged if they aren't as kept."""
    row = (
        StoredFile.objects.filter(pk=file_id)
        .values_list("content__data", "size", "sha256")
        .first()
    )
    if row is None:
        raise Missing(f"There is no file {file_id}.")
    data = None if row[0] is None else bytes(row[0])
    if not _as_kept(data, row[1], row[2]):
        # The id says which, and nothing of what is in it. The next backup finds it too, and
        # doesn't count as good (operations.backup), which the alerts notice.
        logger.error("The file %s is damaged: it isn't as it was kept.", file_id)
        raise Damaged(f"The file {file_id} is damaged.")
    return data


@sensitive_variables()
def damaged_in(opened) -> list[str]:
    """The ids of the files that aren't as they were kept, in a file database opened by itself
    (cipherdb.base.open_file), such as a copy for a backup. One file is held at a time.
    """
    files, contents = StoredFile._meta.db_table, FileBytes._meta.db_table
    damaged = []
    for (key,) in opened.execute(f"SELECT id FROM {files}").fetchall():
        data, size, sha256 = opened.execute(
            f"SELECT data, size, sha256 FROM {files} LEFT JOIN {contents} ON file_id = id "
            "WHERE id = ?",
            (key,),
        ).fetchone()
        if not _as_kept(data, size, sha256):
            damaged.append(str(uuid.UUID(key)))
    return damaged


def _as_kept(data, size, sha256) -> bool:
    return (
        isinstance(data, (bytes, memoryview))
        and len(data) == size
        and hashlib.sha256(data).hexdigest() == sha256
    )


def add_user(find: Callable[[], Iterable[uuid.UUID]]) -> None:
    """Say which files are in use: `find` returns their ids. The app that names files adds it as
    it starts (AppConfig.ready).

    It must give every file that may be needed again: those of a deleted record that can be
    restored, and of an edit waiting to be merged, too. It reads the main database.
    """
    if find not in _users:
        _users.append(find)


def in_use() -> set[uuid.UUID] | None:
    """The ids of the files that something uses, or None if nothing is there to say. Raises
    whatever one of those asked raises: part of an answer is no answer.
    """
    if not _users:
        return None
    with transaction.atomic():  # all as of one moment
        return {uuid.UUID(str(each)) for find in _users for each in find() if each is not None}


def forget_unused(now: datetime.datetime) -> int:
    """Delete the files that have been seen unused for over a day, and return how many. The
    daily tidy does this.

    Not as soon as one is a day old: a file can stop being used just after the main database has
    been copied for a backup, or for the copy that an update goes back to, and that copy still
    names it. So it is first marked, and goes once the mark is over a day old. A clock that has
    jumped ahead makes no mark look older than the last thing saved does, and a mark made by one
    is made again (a partial guard, as core.tidy's is).

    With nothing there to say what is in use, nothing is marked or deleted: an app that failed
    to load must not look like "nothing is in use". Raises tidy.Kept if it can't find out.
    """
    try:
        used = in_use()
        if used is None:
            return 0
        newest = _last_save()
    except Exception as failed:
        raise tidy.Kept(
            "No unused file was deleted: what is in use couldn't be found out "
            f"({type(failed).__name__}). Tell whoever writes the program."
        ) from None
    # Nothing by age while the last save is dated well after now: the clock is behind.
    if newest is None or newest > now + _SLACK:
        return 0
    try:
        return _forget(used, now, newest)
    except DatabaseError as failed:
        raise tidy.Kept(
            "No unused file was deleted: the database of uploaded files couldn't be read or "
            f"written ({type(failed).__name__}). If this says the same tomorrow, tell whoever "
            "writes the program."
        ) from None


def _last_save() -> datetime.datetime | None:
    saved = (
        Change.objects.aggregate(at=Max("received_at"))["at"],
        PartVersion.objects.aggregate(at=Max("made_at"))["at"],
    )
    return max(filter(None, saved), default=None)


def _forget(used, now, newest) -> int:
    mark = max(now, newest)
    counted_from = min(now, newest)
    with transaction.atomic(using=StoredFile.objects.db):
        again, marked, due = [], [], []
        # Never the bytes themselves: they are big.
        for key, since, stored in StoredFile.objects.values_list(
            "pk", "unused_since", "stored_at"
        ).iterator():
            if key in used:
                if since is not None:
                    again.append(key)
            elif since is None or since > now + _SLACK or since < _BEGUN:
                marked.append(key)
            elif since < counted_from - UNUSED_FOR and stored < now - UNUSED_FOR:
                due.append(key)
        for keys, since in ((again, None), (marked, mark)):
            for batch in _batches(keys):
                StoredFile.objects.filter(pk__in=batch).update(unused_since=since)
        for batch in _batches(due):
            FileBytes.objects.filter(pk__in=batch).delete()
            StoredFile.objects.filter(pk__in=batch).delete()
    return len(due)


def _batches(keys):
    return (keys[at : at + _BATCH] for at in range(0, len(keys), _BATCH))
