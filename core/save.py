"""The single way to save.

`save` writes records, their lines in the change log and the new version of each part in one
transaction: all of it happens, or none of it. No exception raised here may quote a value,
because with debugging off its message goes into the server's log.

Changes can arrive late, such as from a laptop. For written content the first edit in wins.
For statuses, signals, credentials and deleted marks the change made last wins: the one with
the later `(made_at, id)`. A late one is logged as `superseded` and nothing else happens.

Only a change that carries a time from elsewhere, given as `made_at`, can be late. Times
aren't corrected, so one dated more than `MAX_CLOCK_AHEAD` ahead of this machine's clock is
refused: it would beat everything made after it.

A change made now, on this machine, is never late, however far ahead of the clock what it
replaces is dated, as after the clock has been wrong. Its whole action is then dated just
after the latest date it replaces: that of each part it changes, and of the deleted mark of
each record it marks. So it may be recorded with a date ahead of the real time.

The dates of one record's lines can still run backwards. A record's mark has a date only once
it has been deleted or restored by itself, not as it is created or deleted with its parent.
So a delete can be dated before the record was created, or before the line of an earlier
delete that came with its parent's.

What is done in root mode is written to the root log as well (core.root_log).

With audit logging off (P12) every line is still written, as sync will need it, and marked so
that core.tidy can clear it.
"""

import datetime
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import models, transaction
from django.db.models import OuterRef, QuerySet, Subquery
from django.utils import timezone

from core.models import Change, PartVersion, PolicyValue
from core.place import here
from core.records import (
    PartKind,
    Record,
    UseSave,  # noqa: F401  (part of this module's interface)
    all_kinds,
    writing,
)
from core.root_log import log_change, root_request_person
from core.values import (
    FIELD_TYPES,  # noqa: F401  (part of this module's interface)
    _check_allowed,
    _check_type,
    _cleaned,
    _empty_value,
    _same,
    from_log,  # noqa: F401  (part of this module's interface)
    to_log,
)


@dataclass(frozen=True)
class Actor:
    person_id: uuid.UUID | None
    root_mode: bool = False


SYSTEM = Actor(None)  # the program itself

# How far ahead of this machine's clock a change may be dated. The design allows a laptop's
# clock to be this far off the server's at hand-over.
MAX_CLOCK_AHEAD = datetime.timedelta(seconds=30)

# As a value in an Update: the time that the action is dated, which save() settles. It is for
# save() only: core.merge.save_or_keep can't keep an edit that holds it.
WHEN_MADE = object()


@dataclass(frozen=True)
class Create:
    record: Record


@dataclass(frozen=True)
class Update:
    record: Record
    values: dict[str, Any] = field(repr=False)  # may hold passwords or medical data
    # For each part of written content: the version the edit was made from.
    based_on: dict[str, uuid.UUID | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Delete:
    """Mark a record, and everything under it, as deleted. Nothing is removed."""

    record: Record


@dataclass(frozen=True)
class Restore:
    """Undo a Delete. What was deleted separately, under the record, stays deleted."""

    record: Record


@dataclass(frozen=True)
class Purge:
    """Empty the named parts of a record, such as personal data. The log gets names only."""

    record: Record
    parts: tuple[str, ...]


@dataclass(frozen=True)
class Saved:
    action_id: uuid.UUID
    changes: tuple[Change, ...]  # every line written
    superseded: tuple[Change, ...]  # those of them that arrived late and changed nothing


class StaleEdit(Exception):
    """Written content changed since the edit was started. Nothing was saved."""

    def __init__(self, stale, action_id):
        self.stale = tuple(stale)  # (record kind, record ID, part)
        self.action_id = action_id  # of the action that was refused
        self.parts = tuple(part for _, _, part in self.stale)
        super().__init__(
            f"Changed or deleted by someone else since it was read: {', '.join(self.parts)}"
        )


class Refusal(Exception):
    """A rule says no. Its text is shown to the person."""


_checks = []  # (kinds, check, before)
_saved_hooks = []


def after_save(*kinds: str, before=None):
    """Run `check(ops, by)` after any save that touches one of these kinds of record.

    That includes records marked deleted or restored along with their parent, which are not
    in `ops`.

    It runs inside the transaction, with everything written, and may raise Refusal to undo
    all of it. The objects in `ops` are not brought up to date until every check has passed,
    so read the database to see how things now stand.

    It also runs for a change that is only tried: a preview makes the change and undoes it
    (core.access_change). So a check must touch nothing but the database, or leave the rest
    to transaction.on_commit, which a change that is undone never reaches.

    A rule about a change, not only about how things end up, also needs `before(ops)`. It
    runs inside the same transaction before anything is written, and what it returns is
    passed on: `check(ops, by, stood)`. It runs for every save, whatever `ops` touch.
    """

    if not kinds or not all(isinstance(kind, str) for kind in kinds):
        raise ValueError("after_save needs the names of one or more kinds of record.")

    def register(check):
        _checks.append((frozenset(kinds), check, before))
        return check

    return register


def on_saved(hook: Callable[[tuple[Change, ...]], None]) -> None:
    """Run `hook(changes)` in every save, with every line it wrote.

    It runs inside the save's transaction, after every check has passed, so what it writes is
    saved or undone along with the change. Like a check, it also runs for a change that is
    only tried: whatever isn't in the database must wait for transaction.on_commit.
    """
    if hook not in _saved_hooks:
        _saved_hooks.append(hook)


def _check_id(record):
    # Django's own complaint about a bad ID quotes it.
    if not isinstance(record.pk, uuid.UUID):
        raise ValueError(f"A {record.kind}'s ID must be a UUID.")


def versions(record: Record) -> dict[str, uuid.UUID | None]:
    """The version of each part: the ID of the last change to it."""
    _check_id(record)
    found = dict(
        PartVersion.objects.filter(record_kind=record.kind, record_id=record.pk).values_list(
            "part", "change_id"
        )
    )
    return {part: found.get(part) for part in record.parts}


def value_and_version(records: QuerySet, part: str) -> tuple[Any, uuid.UUID | None] | None:
    """`part` of the first of `records`, and its version. None if there are no records.

    Read in one query, which sees the database at one moment, so the two belong together
    without a transaction: one would hold the write lock (see the settings).
    """
    version = PartVersion.objects.filter(
        record_kind=records.model.kind, record_id=OuterRef("pk"), part=part
    ).values("change_id")[:1]
    return records.annotate(version=Subquery(version)).values_list(part, "version").first()


def _new_change_id():
    """A change line's ID. It also settles which of two changes made at once is the winner."""
    return uuid.uuid4()


def _logging_is_off():
    """Whether audit logging is off (P12). Every line is written all the same: see core.tidy."""
    stored = PolicyValue.objects.filter(key=PolicyValue.AUDIT_LOGGING)
    return list(stored.values_list("value", flat=True)) == [False]


def _marks(deleted, deleted_by_parent):
    """A record's deleted marks, as the change log keeps them."""
    return {"deleted": deleted, "deleted_by_parent": deleted_by_parent}


def _is_child_type(child_type, record_type):
    if child_type.parent_field is None:
        return False
    link = child_type._meta.get_field(child_type.parent_field)
    return link.related_model._meta.concrete_model is record_type._meta.concrete_model


def _deleted_parent(record_type, parent_id):
    """What to call the parent with this ID, if it is deleted. Otherwise None."""
    if record_type.parent_field is None or parent_id is None:
        return None
    link = record_type._meta.get_field(record_type.parent_field)
    parents = link.related_model.all_objects
    if parents.filter(**{link.target_field.attname: parent_id}, deleted=True).exists():
        return link.related_model._meta.verbose_name
    return None


class _Action:
    """Everything one call of `save` does."""

    def __init__(self, by, made_at, received_at, root_id, made_now):
        self.id = uuid.uuid4()
        self.by = by
        self.root_id = root_id  # whom the root log puts this under. None: it isn't for that log
        self.logging_off = False  # as it was before this action
        self.made_at = made_at
        self.made_now = made_now  # here and just now, so it is never late
        self.replaced = None  # the latest date of what a change made now has replaced
        self.received_at = received_at
        self.changes = []
        self.stale = []
        self.created = set()  # (kind, ID) of records made here: nobody else has seen them
        self.versions = {}  # (kind, ID) -> versions as this action found them
        self.written = {}  # (kind, ID, part) -> the version this action gave it
        self.marks = {}  # (kind, ID) -> the deleted marks this action found or gave
        self.in_memory = []  # (the caller's object, what to set on it once saved)

    def create(self, op):
        record = op.record
        record_type = type(record)
        _check_type(record_type)
        if record.deleted or record.deleted_by_parent:
            raise ValueError(f"A new {record_type.kind} can't be marked deleted.")
        values = {
            name: _cleaned(
                record_type, name, getattr(record, record_type._meta.get_field(name).attname)
            )
            for name in record_type.parts
        }
        for name, value in values.items():
            _check_allowed(record_type, name, value)
        if parent := _deleted_parent(record_type, values.get(record_type.parent_field)):
            raise Refusal(
                f"This can't be added, because the {parent} it belongs to has been deleted. "
                "Restore that one first."
            )
        attributes = {
            record_type._meta.get_field(name).attname: value for name, value in values.items()
        }
        attributes |= {"created_at": self.made_at, "created_by": self.by.person_id}
        # A copy is inserted, so the caller's object is untouched if this is all undone.
        row = record_type(id=record.pk, **attributes)
        with writing():
            record_type.all_objects.bulk_create([row])
        self.log(row, "create", "")
        for name, value in values.items():
            self.log(row, "create", name, after=value)
        self.created.add((record_type.kind, row.pk))
        self.in_memory.append((record, attributes | {"id": row.pk}))

    def update(self, op):
        record_type = type(op.record)
        _check_type(record_type)
        if unknown := sorted(set(op.values) - set(record_type.parts)):
            raise ValueError(f"{record_type.__name__} has no part called {', '.join(unknown)}.")
        current = record_type.all_objects.get(pk=op.record.pk)
        key = (record_type.kind, current.pk)
        found = self.found(current)
        changed, attributes = [], {}
        for name, part in record_type.parts.items():
            if name not in op.values:
                continue
            model_field = record_type._meta.get_field(name)
            given = op.values[name]
            new = _cleaned(record_type, name, self.made_at if given is WHEN_MADE else given)
            old = getattr(current, model_field.attname)
            attributes[model_field.attname] = new
            if _same(model_field, old, new):
                continue
            _check_allowed(record_type, name, new)
            based_on = None
            change_id, superseded = _new_change_id(), False
            if part.kind is PartKind.CONTENT:
                if key not in self.created:
                    if name not in op.based_on:
                        raise ValueError(
                            f"{record_type.kind}.{name} is written content: say which "
                            "version the edit was based on."
                        )
                    if op.based_on[name] != found[name]:
                        self.stale.append((*key, name))
                        continue
                if current.deleted:  # the editor didn't know
                    self.stale.append((*key, name))
                    continue
                # What is really replaced: this action may already have changed the part.
                based_on = self.written.get((*key, name), op.based_on.get(name))
            else:
                superseded = self.is_late(current, name, change_id)
            if superseded:
                attributes[model_field.attname] = old  # what stands
            elif name == record_type.parent_field:
                self.check_move(current, new)
            changed.append((name, model_field.attname, old, new, based_on, change_id, superseded))
        new_values = {
            attname: new for _, attname, _, new, _, _, superseded in changed if not superseded
        }
        if new_values:
            with writing():
                record_type.all_objects.filter(pk=current.pk).update(**new_values)
            for attname, value in new_values.items():
                setattr(current, attname, value)
        for name, _, old, new, based_on, change_id, superseded in changed:
            self.log(
                current,
                "update",
                name,
                before=old,
                after=new,
                based_on=based_on,
                change_id=change_id,
                superseded=superseded,
            )
        self.in_memory.append((op.record, attributes))

    def found(self, record):
        """The versions of `record` as this action found them."""
        key = (record.kind, record.pk)
        if key not in self.versions:
            self.versions[key] = versions(record)
        return self.versions[key]

    def last_change(self, record, name):
        """`(made_at, id)` of the change that gave a part, or the mark, its present value."""
        return (
            PartVersion.objects.filter(
                record_kind=record.kind, record_id=record.pk, part=name
            )
            .values_list("made_at", "change_id")
            .first()
        )

    def is_late(self, record, name, change_id):
        """Whether what is there now was made after the change this action is making."""
        if self.made_now:
            return False
        if (record.kind, record.pk, name) in self.written:
            return False  # by this action, whose operations happen in the order given
        last = self.last_change(record, name)
        return last is not None and (self.made_at, change_id) < last

    def check_move(self, record, parent_id):
        """Refuse to put a record under a new parent where its marks would be wrong."""
        record_type = type(record)
        if record.deleted_by_parent:
            link = record_type._meta.get_field(record_type.parent_field)
            raise Refusal(
                "This can't be moved, because it was deleted along with the "
                f"{link.related_model._meta.verbose_name} it belongs to. Restore that one first."
            )
        if parent := _deleted_parent(record_type, parent_id):
            raise Refusal(
                f"This can't be moved there, because that {parent} has been deleted. "
                "Restore that one first."
            )

    def stored(self, record):
        """The record as the database has it, deleted or not."""
        record_type = type(record)
        _check_type(record_type)
        return record_type.all_objects.get(pk=record.pk)

    def delete(self, op):
        record = self.stored(op.record)
        self.marks[(record.kind, record.pk)] = (record.deleted, record.deleted_by_parent)
        was_live = not record.deleted
        # Marked even if deleted already. If along with its parent, it is now deleted in its
        # own right too. If in its own right, this is logged so an older restore can't undo it.
        if self.mark(record, deleted=True, own=True) and was_live:
            self.cascade(record, deleted=True)

    def restore(self, op):
        record = self.stored(op.record)
        self.marks[(record.kind, record.pk)] = (record.deleted, record.deleted_by_parent)
        if not record.deleted:  # logged all the same, so an older delete can't undo it
            self.mark(record, deleted=False, own=True)
            return
        change_id = _new_change_id()
        parent_id = None
        if record.parent_field is not None:
            link = type(record)._meta.get_field(record.parent_field)
            parent_id = getattr(record, link.attname)
        parent = _deleted_parent(type(record), parent_id)
        # A late one changes nothing, so there is nothing to refuse: it is only logged.
        if parent and not self.is_late(record, "", change_id):
            raise Refusal(
                f"This can't be restored, because the {parent} it belongs to is still deleted. "
                "Restore that one first."
            )
        if self.mark(record, deleted=False, own=True, change_id=change_id):
            self.cascade(record, deleted=False)

    def purge(self, op):
        record = self.stored(op.record)
        record_type = type(record)
        if unknown := sorted(set(op.parts) - set(record_type.parts)):
            raise ValueError(f"{record_type.__name__} has no part called {', '.join(unknown)}.")
        self.found(record)  # before this changes them
        names = [name for name in record_type.parts if name in op.parts]
        attributes = {
            record_type._meta.get_field(name).attname: _empty_value(record_type, name)
            for name in names
        }
        if attributes:
            with writing():
                record_type.all_objects.filter(pk=record.pk).update(**attributes)
        # A purge applies however late it is. It is logged even if the part is already empty:
        # the new version shuts out an edit that began before.
        for name in names:
            self.log(record, "purge", name)
        self.in_memory.append((op.record, attributes))

    def cascade(self, parent, *, deleted):
        """Delete, or restore, what goes along with `parent`, and what goes along with that."""
        for child_type in all_kinds().values():
            if not _is_child_type(child_type, type(parent)):
                continue
            _check_type(child_type)
            children = child_type.all_objects.filter(
                **{child_type.parent_field: parent}, deleted=not deleted
            )
            if not deleted:  # what was deleted separately stays so
                children = children.filter(deleted_by_parent=True)
            for child in children.order_by("created_at", "pk"):
                self.mark(child, deleted=deleted, by_parent=deleted)
                self.cascade(child, deleted=deleted)

    def mark(self, record, *, deleted, by_parent=False, own=False, change_id=None):
        """Set a record's deleted marks, and log it. False if it came too late to count.

        `own` says that someone deleted or restored this record itself. Only that is
        compared by when it was made: what goes along with a parent follows the parent.
        """
        change_id = change_id or _new_change_id()
        superseded = own and self.is_late(record, "", change_id)
        before = _marks(record.deleted, record.deleted_by_parent)
        after = _marks(deleted, by_parent)
        if not superseded:
            with writing():
                type(record).all_objects.filter(pk=record.pk).update(**after)
            record.deleted, record.deleted_by_parent = deleted, by_parent
            self.marks[(record.kind, record.pk)] = (deleted, by_parent)
        self.log(
            record,
            "delete" if deleted else "restore",
            "",
            before=before,
            after=after,
            own_mark=own,
            change_id=change_id,
            superseded=superseded,
        )
        return not superseded

    def log(
        self,
        record,
        op,
        name,
        *,
        before=None,
        after=None,
        based_on=None,
        own_mark=False,
        change_id=None,
        superseded=False,
    ):
        """Add a line to the change log and, unless it is superseded, make it the version.

        With no `name` the line is about the record itself, and `before` and `after` are its
        deleted marks, if it changes them.
        """
        record_type = type(record)
        part = record_type.parts.get(name)
        if part is not None:
            if part.kind is PartKind.CREDENTIAL:
                before = after = None
            else:
                model_field = record_type._meta.get_field(name)
                before, after = to_log(model_field, before), to_log(model_field, after)
        change = Change(
            id=change_id or _new_change_id(),
            action_id=self.id,
            actor_id=self.by.person_id,
            root_mode=self.by.root_mode,
            made_at=self.made_at,
            received_at=self.received_at,
            made_where=here(),
            op=op,
            record_kind=record_type.kind,
            record_id=record.pk,
            part=name,
            event_id=record.event_id_for_log(),
            based_on=based_on,
            before=before,
            after=after,
            medical=part is not None and part.medical,
            always_logged=(
                self.root_id is not None
                or record_type.always_logged
                or op in record_type.always_logged_ops
                or (name != "" and record.always_logs_part(op, name, self.by.person_id))
            ),
            superseded=superseded,
            while_logging_off=self.logging_off,
        )
        key = (record_type.kind, record.pk, name)
        last = None
        # What goes along with a parent has no version of its own to write, but it does
        # replace the mark that the record had.
        if not superseded and (name or own_mark or op in ("delete", "restore")):
            last = self.last_change(record, name)
            if self.made_now and last and key not in self.written:
                self.replaced = max(self.replaced or last[0], last[0])
        with writing():
            Change.objects.bulk_create([change])
            if self.root_id is not None:
                only_some = part is not None and record.only_some_may_read()
                log_change(change, part, actor_id=self.root_id, only_some=only_some)
            if (name or own_mark) and not superseded:
                # A version's time never moves back, or a change made in between would get
                # in. It would after a late purge, and what follows one in the same action.
                version = PartVersion(
                    record_kind=record_type.kind,
                    record_id=record.pk,
                    part=name,
                    change_id=change.id,
                    made_at=max(self.made_at, last[0]) if last else self.made_at,
                )
                PartVersion.objects.bulk_create(
                    [version],
                    update_conflicts=True,
                    unique_fields=["record_kind", "record_id", "part"],
                    update_fields=["change_id", "made_at"],
                )
                self.written[key] = change.id
        self.changes.append(change)


def save(*ops, by: Actor, made_at: datetime.datetime | None = None) -> Saved:
    """Do all of `ops`, and log them, as one action.

    Leave `made_at` out for a change being made now: it always counts, and is dated now, or
    just after what it replaces if that is dated later. Give it for a change made earlier or
    elsewhere: it is then late if something newer is stored. An Update may give WHEN_MADE as
    a value, for a part that records when the action was.

    Raises StaleEdit if written content changed, or its record was deleted, since it was
    read; Refusal if a rule says no, such as to a `made_at` in the future; and ValueError for
    a value or field that can't be saved. Nothing is written then.
    """
    if not isinstance(by, Actor):
        raise TypeError("save() needs to be told who is saving: by=Actor(...).")
    if not isinstance(by.person_id, uuid.UUID | None):
        raise ValueError("The person ID of whoever is saving must be a UUID.")
    if by.root_mode and by.person_id is None:
        raise ValueError("Only a person can be in root mode.")
    # Whoever is in root mode does everything in that request as root, so a page that built
    # its own Actor doesn't miss the rules for root. Everything saved in that request goes in
    # the root log under them, even in another name, whose rules stay as they are.
    root_id = root_request_person()
    if not by.root_mode and root_id is not None and by.person_id == root_id:
        by = replace(by, root_mode=True)
    if root_id is None and by.root_mode:
        root_id = by.person_id
    for op in ops:
        if not isinstance(op, (Create, Update, Delete, Restore, Purge)):
            raise TypeError(f"save() can't do a {type(op).__name__}.")
        if not isinstance(op.record, Record):
            raise TypeError(f"save() writes records, not a {type(op.record).__name__}.")
        _check_id(op.record)
        if isinstance(op, Purge) and not isinstance(op.parts, tuple):
            raise TypeError("Purge needs a tuple of part names.")
        if isinstance(op, Update):
            for name, version in op.based_on.items():
                if not isinstance(version, uuid.UUID | None):  # it would never match
                    raise ValueError(f"based_on for {op.record.kind}.{name} must be a UUID.")
    if _checks:  # a mistyped kind would otherwise turn its check off without a word
        wanted = frozenset().union(*(kinds for kinds, _, _ in _checks))
        if unknown := sorted(wanted - all_kinds().keys()):
            raise ImproperlyConfigured(f"after_save names no record type: {', '.join(unknown)}")
    received_at = timezone.now()
    made_now = made_at is None
    if made_now:
        made_at = received_at
    elif timezone.is_naive(made_at):
        raise ValueError("made_at needs a time zone.")
    elif made_at - received_at > MAX_CLOCK_AHEAD:
        raise Refusal(
            "This change is dated in the future, so it wasn't saved. Check the clock on the "
            "computer it was made on, then try again."
        )
    made_at = made_at.astimezone(datetime.UTC)
    while True:
        action = _Action(by, made_at, received_at, root_id, made_now)
        with transaction.atomic():
            action.logging_off = _logging_is_off()
            checks = [(*entry, entry[2] and entry[2](ops)) for entry in _checks]
            for op in ops:
                match op:
                    case Create():
                        action.create(op)
                    case Update():
                        action.update(op)
                    case Delete():
                        action.delete(op)
                    case Restore():
                        action.restore(op)
                    case Purge():
                        action.purge(op)
            # Something it replaces is dated no earlier than it is: undo it all, and do it
            # again dated after that. Before the checks, which go by the dates.
            too_early = action.replaced is not None and action.replaced >= action.made_at
            if too_early:
                transaction.set_rollback(True)
            else:
                if action.stale:
                    raise StaleEdit(action.stale, action.id)
                kinds = {type(op.record).kind for op in ops}
                kinds |= {change.record_kind for change in action.changes}
                for wanted, check, before, stood in checks:
                    if wanted & kinds:
                        if before:
                            check(ops, by, stood)
                        else:
                            check(ops, by)
                for hook in _saved_hooks:
                    hook(tuple(action.changes))
        if not too_early:
            break
        made_at = action.replaced + datetime.timedelta(microseconds=1)
    for record, attributes in action.in_memory:
        for attname, value in attributes.items():
            setattr(record, attname, value)
        record._state.adding = False
        record._state.db = Change.objects.db
    for op in ops:  # last, as a later operation may have marked an earlier one's record
        if marks := action.marks.get((type(op.record).kind, op.record.pk)):
            op.record.deleted, op.record.deleted_by_parent = marks
    superseded = tuple(change for change in action.changes if change.superseded)
    return Saved(action.id, tuple(action.changes), superseded)
