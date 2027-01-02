"""The removal list: what has been removed, so that restoring a backup can't bring it back.

`note` runs inside every save (operations.apps) and writes a Removal row for each removal the
save made. Once the whole transaction is done the new rows are sent to storage that nothing
can delete from, one entry each: a removal and its row happen together or not at all, and
neither waits for storage. What couldn't be sent, `send_waiting` sends later.

`register` says what counts as a removal: how to notice one in what a save wrote, and how to
do it again, which is what a restore does with each entry its database doesn't have:
`repeat_missing`. A person is first told how many of each kind there are (`preview`,
`waiting`, `summary`) and agrees to them, as whoever holds a server that has been broken into
can add entries that remove what they like.
"""

import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import OperationalError, transaction
from django.utils import timezone

from cipherdb.base import open_file
from core.models import Change, Grant
from core.records import all_kinds
from core.save import (
    SYSTEM,
    WHEN_MADE,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    save,
    versions,
)
from operations import backup, storage
from operations.models import Removal

log = logging.getLogger(__name__)

# How long a page waits for its removals to be sent. With storage.py's limits, one that
# storage can't take is given up on within this, and it must stay under 5 seconds.
PAGE_WAIT_SECONDS = 4
RUN_SECONDS = 30  # one run of send_waiting stops after this: it holds up an update while it runs

# Whom a record of each kind belongs to: the field that says, or None for nobody's. A new kind
# of record needs a line here; a test fails until it has one.
WHOSE = {
    "person": "id",
    "authenticator": "person_id",
    "grant": "person_id",
    "awaiting_merge": "owner_id",
    "role": None,
    "policy_value": None,  # never deleted
    "ops_parameter": None,  # never deleted
    "setup_state": None,  # never deleted
    "site_logo": None,  # never deleted
    "event": None,
    "skill": None,  # the campaign's list, whoever wrote it
    "character": "owner_id",
    "staff_notes": "character__owner_id",  # about their character, whoever wrote them
    "held_skill": "character__owner_id",
    "document": None,  # the campaign's, whoever wrote it
    "issuance": "character__owner_id",
}

# What the row of an entry says when a person has had a restore leave it undone.
SKIPPED = "skipped"
_NAME = re.compile(
    r"[0-9]{4}/[0-9]{2}/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.json"
)
# What the program writes as what, a kind of record, or the name of a part or a tag. Nothing
# else is taken from an entry, so nothing from one can disguise what is printed.
_WORD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SHARES = "shares its id with another entry on the list, so neither is done until one is skipped"

# What a person is told of before agreeing: the words for each kind of removal, in order.
_ACCOUNTS = "accounts deleted"
_DELETED = "other records deleted"
_DETAILS = "people whose details are erased"
_ERASED = "other records whose details are erased"
_APPS = "authenticator apps removed or reset"
_TAKEN = "tags or Roles taken from people"
_DROPPED = "Roles with tags taken out"
_PASSWORDS = "passwords blanked, so that each needs a new one"
_UNKNOWN = "of a kind this version doesn't know, so not carried out"
_DOUBTFUL = "unreadable or doubtful, so not carried out"
_LABELS = (
    _ACCOUNTS, _DELETED, _DETAILS, _ERASED, _APPS, _TAKEN, _DROPPED, _PASSWORDS, _UNKNOWN,
    _DOUBTFUL,
)

_kinds = {}  # what -> (find, repeat)
# .ids: rows this thread has written and not yet tried to send. .repeating: see _unnoted.
_new = threading.local()


class UnknownKind(Exception):
    """An entry this version of the program doesn't know how to repeat."""


def register(
    what: str,
    *,
    find: Callable[[tuple[Change, ...]], Iterable[Removal]],
    repeat: Callable[[Removal], bool],
) -> None:
    """A kind of removal, stored on the list as `what`.

    `find(changes)` is given every line one save wrote, and gives the removals of this kind
    among them as unsaved Removal rows, whose `what` is filled in here.

    `repeat(entry)` does the removal again, as the program itself, with save. It returns
    False if the record isn't there at all, and True once what was removed is removed,
    whether or not it already was. A rule may still refuse (core.save.Refusal), and an entry
    that names something this version doesn't have raises UnknownKind.
    """
    _kinds[what] = (find, repeat)


def repeat(entry: Removal) -> bool:
    """Do this removal again. See `register`."""
    if entry.what not in _kinds:
        raise UnknownKind(f"This version doesn't know how to repeat a removal of: {entry.what}")
    return _kinds[entry.what][1](entry)


def note(changes: tuple[Change, ...]) -> None:
    """Write a row for each removal among these lines. For core.save.on_saved."""
    if getattr(_new, "repeating", False):
        return
    found = []
    for what, (find, _) in _kinds.items():
        for row in find(changes):
            row.what = what
            found.append(row)
    if not found:
        return
    Removal.objects.bulk_create(found)
    if not hasattr(_new, "ids"):
        _new.ids = deque(maxlen=1000)  # past that, the timer sends them
    _new.ids.extend(row.id for row in found)
    # robust: the removal is done. Nothing that goes wrong in sending may say that it wasn't.
    transaction.on_commit(_send_new, robust=True)


def destination(*, reading=False) -> str | None:
    """The address of the list's storage, or None if there is none here.

    As for backups: BUNNY_REMOVALS if it is set, and otherwise, except on a practice server,
    the bucket BUNNY_REMOVALS_BUCKET names, which the server has had in its settings since it
    was built. With `reading`, a practice server works it out too, to restore with.
    """
    if given := os.environ.get("BUNNY_REMOVALS"):
        return given
    bucket = os.environ.get("BUNNY_REMOVALS_BUCKET")
    if not bucket or (not reading and backup.practice_server()):
        return None
    if not backup._BUCKET.fullmatch(bucket):
        raise ValueError(f"BUNNY_REMOVALS_BUCKET is {bucket!r}, which is not a bucket's name.")
    return f"s3://{bucket}"


def entry_name(row: Removal) -> str:
    return _name(row.made_at, row.id)


def _name(made_at, row_id) -> str:
    return f"{made_at.astimezone(UTC):%Y/%m}/{row_id}.json"


def entry_data(row: Removal) -> bytes:
    """The entry as it is stored. The same every time, to compare with what is there."""
    entry = {
        "version": 1,
        "id": str(row.id),
        "what": row.what,
        "record_kind": row.record_kind,
        "record_id": str(row.record_id),
        "person_id": str(row.person_id) if row.person_id else None,
        "names": row.names,
        "change_id": str(row.change_id),
        "made_at": row.made_at.astimezone(UTC).isoformat(),
    }
    return json.dumps(entry, sort_keys=True).encode()


def send_waiting() -> tuple[int, int]:
    """Send what hasn't been sent, oldest first. Returns how many were sent, and how many
    still wait. Where nothing is to be sent, such as on a practice server, nothing is.
    """
    waiting = Removal.objects.filter(sent_at=None).order_by("made_at", "id")
    rows = list(waiting)
    sent = []
    if rows and (store := _store()):

        def done(row_id):
            _mark(row_id)  # at once, so a run that is cut off keeps what it did
            sent.append(row_id)

        _send(store, _entries(rows), done, until=time.monotonic() + RUN_SECONDS)
    return len(sent), waiting.all().count()  # asked again: count() alone would reuse rows


def _send_new() -> None:
    """Send what this thread has just saved, waiting no longer than PAGE_WAIT_SECONDS.

    All at once, so a transaction that made several removals is waited for only once.
    """
    ids = list(_new.ids)
    _new.ids.clear()
    # Rows of a save that was undone are still in the list, and not in the database.
    rows = list(Removal.objects.filter(pk__in=ids, sent_at=None).order_by("made_at", "id"))
    if not rows or not (store := _store()):
        return
    done = []
    # The thread touches no database: what it got through is marked here. Past the wait it
    # starts nothing more, and leaves the rest to the timer.
    until = time.monotonic() + PAGE_WAIT_SECONDS
    thread = threading.Thread(
        target=_send, args=(store, _entries(rows), done.append, until), daemon=True
    )
    thread.start()
    thread.join(PAGE_WAIT_SECONDS)
    if thread.is_alive():
        log.warning("Storage is slow. A removal has been made, and waits to be sent.")
    for row_id in list(done):
        _mark(row_id)


def _store() -> storage.Storage | None:
    """The storage to send to, or None where nothing is to be sent."""
    if backup.practice_server():
        return None
    address = destination()
    return storage.open_storage(address) if address else None


def _entries(rows):
    return [(row.id, entry_name(row), entry_data(row)) for row in rows]


def _send(store, entries, done, until=None) -> None:
    """Put each entry in storage, and call `done(id)` for each one that is there."""
    for row_id, name, data in entries:
        if until is not None and time.monotonic() >= until:
            return
        try:
            try:
                store.put(name, data)
            except storage.Taken:
                # Sent before, and not marked: or something else, which is left alone.
                if store.get(name) != data:
                    log.error(
                        "The removal list already has a different entry called %s. It is "
                        "left as it is, and this removal waits: someone has to look.",
                        name,
                    )
                    continue
        except storage.Refused as error:
            log.warning("A removal waits to be sent. %s", error)
            continue
        except (storage.Unreachable, FileNotFoundError) as error:
            log.warning("Removals wait to be sent. %s", error)
            return
        done(row_id)


def _mark(row_id) -> None:
    Removal.objects.filter(pk=row_id, sent_at=None).update(sent_at=timezone.now())


# Repeating, after a restore.


class ListUnreadable(Exception):
    """The list couldn't be read, or isn't this site's. Nothing was repeated, or not all."""


class NotAgreed(Exception):
    """There is something to remove that nobody has been asked about. Nothing was repeated."""


@dataclass(frozen=True)
class Repeated:
    done: int  # entries that were repeated
    absent: int  # those about something newer than the backup, so not there to remove
    refused: tuple[str, ...]  # those that couldn't be: each says which and why
    repeated: tuple[str, ...] = ()  # what `done` were
    lost: int = 0  # rows that say their entry was stored, when the list hasn't got it


@dataclass(frozen=True)
class Entry:
    """One entry that is on the list and has no row here."""

    id: uuid.UUID
    name: str  # what it is stored under, which is its alone
    row: Removal | None  # None if it can't be read
    problem: str = ""  # why it can't be done, if it can't
    shared: bool = False  # another entry has its id
    role: str = ""  # the name of the Role it is about, if it is about one that is known

    @property
    def doable(self) -> bool:
        """Whether a restore or "open" would try to carry it out."""
        return not self.problem and self.row.what in _kinds

    @property
    def handle(self) -> str:
        """What to call it by: its id, or its name if the id doesn't say which."""
        return _printable(self.name) if self.shared else str(self.id)

    def described(self) -> str:
        """By ids, tags and Roles only, as this is printed into logs."""
        if not (row := self.row):
            return _printable(f"entry {self.handle}: it {self.problem}")
        what = f"{row.what} ({row.record_kind} {row.record_id})"
        if row.names:
            what += f": {', '.join(row.names)}"
        if self.role:
            what += f", the Role {self.role!r}"
        if row.person_id and row.record_kind != "person":  # else it is said already
            what += f", of the person {row.person_id}"
        if self.problem:
            what += f". It {self.problem}"
        return _printable(f"entry {self.handle}: {what}")


def _printable(text: str) -> str:
    """With nothing that could move the cursor, turn the text round, or fail to be written."""
    return "".join(each if each.isprintable() else "?" for each in text)


def _role_of(row) -> str:
    """The name of the Role that an entry is about, or that the grant it is about gave."""
    role_id = row.record_id
    if row.record_kind == "grant":
        grants = Grant.all_objects.filter(pk=row.record_id)
        role_id = grants.values_list("role_id", flat=True).first()
    elif row.record_kind != "role":
        return ""
    names = all_kinds()["role"].all_objects.filter(pk=role_id)
    return names.values_list("name", flat=True).first() or ""


def waiting() -> list[Entry]:
    """What `repeat_missing` has still to do here. Raises ListUnreadable."""
    return _missing()[0]


def preview(database) -> tuple[list[Entry], int]:
    """What there would be to do if the database in the file `database` were put in place:
    the entries it has no row for, and how many it says are stored aren't there. Nothing is
    changed, and the database in use isn't asked anything: the Roles named are that
    backup's. Raises ListUnreadable.
    """
    return _missing(*_read_database(database))


def summary(entries: list[Entry]) -> list[tuple[str, int]]:
    """How many of each kind of removal there are among these, in words. Records are
    counted, so a record that two entries are about counts once.
    """
    found = {label: set() for label in _LABELS}
    for entry in entries:
        row = entry.row
        if not entry.doable:
            found[_DOUBTFUL if entry.problem else _UNKNOWN].add(entry.name)
            continue
        if row.what in ("deleted", "purged") and row.record_kind == "authenticator":
            label = _APPS
        elif row.what == "deleted":
            label = _ACCOUNTS if row.record_kind == "person" else _DELETED
        elif row.what == "purged":
            label = _DETAILS if row.record_kind == "person" else _ERASED
        else:
            label = {
                "taken-away": _TAKEN,
                "tags-dropped": _DROPPED,
                "password-changed": _PASSWORDS,
            }.get(row.what, _UNKNOWN)
        found[label].add(row.record_id)
    return [(label, len(each)) for label, each in found.items() if each]


def repeat_missing(agreed: set[str] | None = None) -> Repeated:
    """Repeat every removal on the list that this database has no row for, oldest first.

    Each is done as the program itself, and its entry is saved as a row under its own id in
    the same transaction, so that neither happens without the other, and no later restore of
    this database repeats it. What can't be done is left, and listed in `refused`. Nothing is
    written to storage, so it works on a practice server too.

    With `agreed`, the names of the entries a person has said may be carried out, raises
    NotAgreed, having done nothing, if there is one to carry out that isn't among them.
    """
    done, absent, refused, repeated = 0, 0, [], []
    entries, lost = _missing()
    if agreed is not None:
        if more := sum(entry.doable and entry.name not in agreed for entry in entries):
            what = "1 removal on the list hasn't" if more == 1 else (
                f"{more} removals on the list haven't"
            )
            raise NotAgreed(f"{what} been agreed to, so nothing was removed.")
    for entry in entries:
        if entry.problem:
            refused.append(entry.described())
            continue
        said = entry.described()
        try:
            with transaction.atomic(), _unnoted():
                there = repeat(entry.row)
                _keep(entry.row)
        except (UnknownKind, Refusal) as why:
            refused.append(_printable(f"{said}. {why}"))
        except OperationalError:
            raise  # the database itself, and not this entry
        except Exception as error:
            # Its type alone: the text of an error can quote what it was given.
            refused.append(f"{said}. The program failed while doing it ({type(error).__name__}).")
        else:
            if there:
                done += 1
                repeated.append(said)
            else:
                absent += 1
    return Repeated(done, absent, tuple(refused), tuple(repeated), lost)


def unrepeated(handle: str) -> Entry | None:
    """The entry called this, if it is on the list and has no row here."""
    return next((entry for entry in _missing()[0] if entry.handle == handle), None)


def skip(entry: Entry) -> None:
    """Never repeat this entry. It stays on the list, which nothing is deleted from: its row
    here says that it was skipped, and by what name, and a restore goes by the row.
    """
    nothing = uuid.UUID(int=0)
    read = entry.row
    _keep(
        Removal(
            # Of the name, not the entry's id, which another entry may have.
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"skipped:{entry.name}".encode(errors="surrogatepass")),
            what=SKIPPED,
            names=[entry.name],
            record_kind=read.record_kind if read else "",
            record_id=read.record_id if read else nothing,
            person_id=read.person_id if read else None,
            change_id=read.change_id if read else nothing,
            made_at=read.made_at if read else timezone.now(),
        )
    )


def _keep(row):
    row.sent_at = timezone.now()  # it is on the list already
    Removal.objects.bulk_create([row])


@contextmanager
def _unnoted():
    """While an entry is repeated: the save that does it is not another removal."""
    before = getattr(_new, "repeating", False)
    _new.repeating = True
    try:
        yield
    finally:
        _new.repeating = before


# What _missing needs of each row.
_ROW = ("id", "what", "made_at", "names", "sent_at")


def _read_database(database) -> tuple[list[tuple], Callable[[Removal], str]]:
    """Of the database in this file, which isn't the one in use: its removal rows, as _ROW
    has them, and a _role_of that goes by its Roles.
    """
    roles = all_kinds()["role"]._meta.db_table
    opened = open_file(database, "database", read_only=True)
    try:
        table = Removal._meta.db_table
        found = []
        # Not there in a database from before there was a list.
        if opened.execute("SELECT 1 FROM sqlite_master WHERE name = ?", [table]).fetchone():
            found = opened.execute(f"SELECT {', '.join(_ROW)} FROM {table}").fetchall()
        names = dict(opened.execute(f"SELECT id, name FROM {roles}").fetchall())
        given = dict(opened.execute(f"SELECT id, role_id FROM {Grant._meta.db_table}").fetchall())
    finally:
        opened.close()
    rows = [
        (
            uuid.UUID(row_id),
            what,
            datetime.fromisoformat(made_at).replace(tzinfo=UTC),  # stored in UTC
            json.loads(listed),
            sent_at,
        )
        for row_id, what, made_at, listed, sent_at in found
    ]

    def role_of(row):
        role_id = row.record_id.hex
        if row.record_kind == "grant":
            role_id = given.get(role_id)
        elif row.record_kind != "role":
            return ""
        return names.get(role_id) or ""

    return rows, role_of


def _missing(rows=None, role_of=_role_of) -> tuple[list[Entry], int]:
    """Every entry on the list that this database has no row for, oldest first, and how many
    that it says are stored aren't there. Raises ListUnreadable. With `rows`, as _ROW has
    them, and `role_of`, those of another database are gone by.

    An entry is done if there is a row for its whole name, not just for its id. Whoever holds
    the server can add an entry under another month with the id of a real one: an id that more
    than one name has is left to a person.
    """
    try:
        address = destination(reading=True)
        store = storage.open_storage(address, patient=True) if address else None
    except (ValueError, backup.BackupFailed) as error:
        raise ListUnreadable(str(error)) from None
    if store is None:
        raise ListUnreadable("The removal list isn't set up here: BUNNY_REMOVALS isn't set.")
    try:
        listed = sorted(store.names())
    except (storage.Unreachable, FileNotFoundError) as error:
        raise ListUnreadable(str(error)) from None
    skipped, done, sent = set(), {}, set()  # names; `done` gives the id of each row's
    if rows is None:
        rows = Removal.objects.values_list(*_ROW)
    for row_id, what, made_at, names, sent_at in rows:
        name = names[0] if what == SKIPPED else _name(made_at, row_id)
        if what == SKIPPED:
            skipped.add(name)
        else:
            done[name] = row_id
        if sent_at:
            sent.add(name)
    lost = sent - set(listed)
    # A list with nothing on it, or another site's, must not pass for one with nothing to do.
    if sent and lost == sent:
        raise ListUnreadable(
            "Not one of the removals that this database says were stored is there, so this "
            "isn't this site's list, or it isn't all of it."
        )
    with_id = {}  # id -> the names that have it, leaving out what a person has skipped
    for name in listed:
        if name not in skipped:
            with_id.setdefault(_id_of(name), []).append(name)
    row_names = {row_id: name for name, row_id in done.items()}
    found = []
    for name in listed:
        if name in done or name in skipped:
            continue
        entry_id = _id_of(name)
        shared = len(with_id[entry_id]) > 1 or row_names.get(entry_id, name) != name
        try:
            row, problem = _read(entry_id, name, store.get(name))
        except storage.Refused as error:
            row, problem = None, f"couldn't be read. {error}"
        except storage.Unreachable as error:
            raise ListUnreadable(str(error)) from None
        except Exception as error:  # this entry's trouble, whatever it is, and no other's
            row, problem = None, f"couldn't be read ({type(error).__name__})."
        if shared:
            problem = f"{problem} It {_SHARES}" if problem else _SHARES
        role = role_of(row) if row else ""
        found.append(Entry(entry_id, name, row, problem, shared, role))
    long_ago = datetime.min.replace(tzinfo=UTC)
    found.sort(key=lambda entry: (entry.row.made_at if entry.row else long_ago, entry.name))
    return found, len(lost)


def _id_of(name) -> uuid.UUID:
    """The id an entry's name gives it. Something else on the list gets one made from its
    name, so that it too can be named.
    """
    if found := _NAME.fullmatch(name):
        return uuid.UUID(found[1])
    return uuid.uuid5(uuid.NAMESPACE_URL, name.encode(errors="surrogatepass"))


def _read(entry_id, name, data) -> tuple[Removal | None, str]:
    """What `entry_data` wrote, as a row, or else why not. One that doesn't make sense is not
    guessed at, and nothing in one may stop a restore.
    """
    if len(data) > storage.MOST_BYTES:
        return None, "is far larger than any entry, so it wasn't read"
    try:
        found = json.loads(data)
        if found["version"] != 1:
            return None, "is written in a way this version doesn't know. It may need: sudo bunny update"
        row = Removal(
            id=uuid.UUID(found["id"]),
            what=found["what"],
            record_kind=found["record_kind"],
            record_id=uuid.UUID(found["record_id"]),
            person_id=uuid.UUID(found["person_id"]) if found["person_id"] else None,
            names=found["names"],
            change_id=uuid.UUID(found["change_id"]),
            made_at=datetime.fromisoformat(found["made_at"]),
        )
        if not isinstance(row.names, list) or row.made_at.utcoffset() is None:
            raise ValueError
        if not all(_WORD.fullmatch(text) for text in (row.what, row.record_kind, *row.names)):
            raise ValueError
        if row.id != entry_id or entry_name(row) != name:
            return None, "says something different from the name it is under"
    except Exception:  # whatever it is in it that can't be taken
        return None, "couldn't be understood"
    return row, ""


# What counts as a removal, and how each is done again.


def _row(line: Change, names=()) -> Removal:
    field = WHOSE.get(line.record_kind)
    person_id = None
    if field == "id":
        person_id = line.record_id
    elif field:
        records = all_kinds()[line.record_kind].all_objects.filter(pk=line.record_id)
        person_id = records.values_list(field, flat=True).first()
    return Removal(
        record_kind=line.record_kind,
        record_id=line.record_id,
        person_id=person_id,
        names=list(names),
        change_id=line.id,
        made_at=line.made_at,
    )


def _by_record(changes, wanted) -> Iterable[list[Change]]:
    """The wanted lines that changed something, in order, those of each record together."""
    found = {}
    for line in changes:
        if wanted(line) and not line.superseded:
            found.setdefault((line.record_kind, line.record_id), []).append(line)
    return found.values()


def _kind(entry):
    """The type of record an entry is about.

    An entry is kept for ever and the program changes. A type it no longer has is not a
    record that isn't there: saying that would leave the removal out without a word.
    """
    if not (kind := all_kinds().get(entry.record_kind)):
        raise UnknownKind(f"This version has no type of record called {entry.record_kind}.")
    return kind


def _record(entry):
    """The record an entry is about, deleted or not, or None."""
    return _kind(entry).all_objects.filter(pk=entry.record_id).first()


def _set(record, **values) -> None:
    """Update a record as the program itself, deleted or not: a deleted one stays deleted."""
    update = Update(record, values, versions(record))
    if record.deleted:  # written content of a deleted record can't be updated
        save(Restore(record), update, Delete(record), by=SYSTEM)
    else:
        save(update, by=SYSTEM)


def _find_deleted(changes):
    def mark(line):
        return line.part == "" and line.op in ("delete", "restore")

    for lines in _by_record(changes, mark):
        last = lines[-1]
        # By itself: what goes along with a parent follows the parent. And not if it was so
        # before, or was restored again in the same save.
        own = {"deleted": True, "deleted_by_parent": False}
        if last.after == own and lines[0].before != own:
            yield _row(last)


def _repeat_deleted(entry):
    if not (record := _record(entry)):
        return False
    if not record.deleted or record.deleted_by_parent:
        save(Delete(record), by=SYSTEM)
    return True


def _find_purged(changes):
    for lines in _by_record(changes, lambda line: line.op == "purge"):
        yield _row(lines[0], sorted({line.part for line in lines}))


def _repeat_purged(entry):
    if unknown := sorted(set(entry.names) - set(_kind(entry).parts)):
        raise UnknownKind(
            f"This version's {entry.record_kind} has no part called {', '.join(unknown)}."
        )
    if not (record := _record(entry)):
        return False
    save(Purge(record, tuple(entry.names)), by=SYSTEM)
    return True


def _find_taken_away(changes):
    for line in changes:
        if (line.record_kind, line.op, line.part) != ("grant", "update", "removed_at"):
            continue
        if line.before is None and line.after is not None and not line.superseded:
            grants = Grant.all_objects.filter(pk=line.record_id)
            tag = grants.values_list("tag", flat=True).get()
            yield _row(line, [tag] if tag else [])


def _repeat_taken_away(entry):
    if not (grant := _record(entry)):
        return False
    if grant.removed_at is None:
        save(Update(grant, {"removed_by": None, "removed_at": WHEN_MADE}), by=SYSTEM)
    return True


def _find_tags_dropped(changes):
    def tags(line):
        return (line.record_kind, line.op, line.part) == ("role", "update", "tags")

    for lines in _by_record(changes, tags):
        if dropped := sorted(set(lines[0].before) - set(lines[-1].after)):
            yield _row(lines[-1], dropped)


def _repeat_tags_dropped(entry):
    if not (role := _record(entry)):
        return False
    kept = [tag for tag in role.tags if tag not in entry.names]
    if kept != role.tags:
        _set(role, tags=kept)
    return True


def _find_password_changed(changes):
    for line in changes:
        if (line.record_kind, line.op, line.part) == ("person", "update", "password"):
            if not line.superseded:
                yield _row(line)


def _repeat_password_changed(entry):
    # The list holds no password, so what the backup has is emptied: they are given a new one.
    if not (person := _record(entry)):
        return False
    if person.password:
        save(Update(person, {"password": ""}), by=SYSTEM)
    return True


register("deleted", find=_find_deleted, repeat=_repeat_deleted)
register("purged", find=_find_purged, repeat=_repeat_purged)
register("taken-away", find=_find_taken_away, repeat=_repeat_taken_away)
register("tags-dropped", find=_find_tags_dropped, repeat=_repeat_tags_dropped)
register("password-changed", find=_find_password_changed, repeat=_repeat_password_changed)
