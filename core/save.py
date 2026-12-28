"""The single way to save.

`save` writes records, their lines in the change log and the new version of each part in one
transaction: all of it happens, or none of it. No exception raised here may quote a value,
because with debugging off its message goes into the server's log.
"""

import datetime
import uuid
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import models, transaction
from django.utils import timezone

from core.models import Change, PartVersion
from core.place import here
from core.records import (
    PartKind,
    Record,
    UseSave,  # noqa: F401  (part of this module's interface)
    all_kinds,
    writing,
)
from core.values import (
    FIELD_TYPES,  # noqa: F401  (part of this module's interface)
    _check_allowed,
    _check_type,
    _cleaned,
    _same,
    from_log,  # noqa: F401  (part of this module's interface)
    to_log,
)

@dataclass(frozen=True)
class Actor:
    person_id: uuid.UUID | None
    root_mode: bool = False


SYSTEM = Actor(None)  # the program itself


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
class Saved:
    action_id: uuid.UUID
    changes: tuple[Change, ...]
    superseded: tuple[Change, ...]


class StaleEdit(Exception):
    """Written content changed since the edit was started. Nothing was saved."""

    def __init__(self, stale):
        self.stale = tuple(stale)  # (record kind, record ID, part)
        self.parts = tuple(part for _, _, part in self.stale)
        super().__init__(f"Changed by someone else since it was read: {', '.join(self.parts)}")


class Refusal(Exception):
    """A rule says no. Its text is shown to the person."""


_checks = []  # (kinds, check)


def after_save(*kinds: str):
    """Run `check(ops, by)` after any save that touches one of these kinds of record.

    It runs inside the transaction, with everything written, and may raise Refusal to undo
    all of it. The objects in `ops` are not brought up to date until every check has passed,
    so read the database to see how things now stand.
    """

    if not kinds or not all(isinstance(kind, str) for kind in kinds):
        raise ValueError("after_save needs the names of one or more kinds of record.")

    def register(check):
        _checks.append((frozenset(kinds), check))
        return check

    return register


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


class _Action:
    """Everything one call of `save` does."""

    def __init__(self, by, made_at, received_at):
        self.id = uuid.uuid4()
        self.by = by
        self.made_at = made_at
        self.received_at = received_at
        self.changes = []
        self.stale = []
        self.created = set()  # (kind, ID) of records made here: nobody else has seen them
        self.versions = {}  # (kind, ID) -> versions as this action found them
        self.written = {}  # (kind, ID, part) -> the version this action gave it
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
        found = self.versions.setdefault(key, versions(current))
        changed, attributes = [], {}
        for name, part in record_type.parts.items():
            if name not in op.values:
                continue
            model_field = record_type._meta.get_field(name)
            new = _cleaned(record_type, name, op.values[name])
            old = getattr(current, model_field.attname)
            attributes[model_field.attname] = new
            if _same(model_field, old, new):
                continue
            _check_allowed(record_type, name, new)
            based_on = None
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
                # What is really replaced: this action may already have changed the part.
                based_on = self.written.get((*key, name), op.based_on.get(name))
            changed.append((name, model_field.attname, old, new, based_on))
        if changed:
            new_values = {attname: new for _, attname, _, new, _ in changed}
            with writing():
                record_type.all_objects.filter(pk=current.pk).update(**new_values)
            for attname, value in new_values.items():
                setattr(current, attname, value)
            for name, _, old, new, based_on in changed:
                self.log(current, "update", name, before=old, after=new, based_on=based_on)
        self.in_memory.append((op.record, attributes))

    def log(self, record, op, name, *, before=None, after=None, based_on=None):
        """Add a line to the change log and, for a part, make it the part's version."""
        record_type = type(record)
        part = record_type.parts.get(name)
        if part is None or part.kind is PartKind.CREDENTIAL:
            before = after = None
        else:
            model_field = record_type._meta.get_field(name)
            before, after = to_log(model_field, before), to_log(model_field, after)
        change = Change(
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
            always_logged=self.by.root_mode or record_type.always_logged,
        )
        with writing():
            Change.objects.bulk_create([change])
            if name:
                version = PartVersion(
                    record_kind=record_type.kind,
                    record_id=record.pk,
                    part=name,
                    change_id=change.id,
                    made_at=self.made_at,
                )
                PartVersion.objects.bulk_create(
                    [version],
                    update_conflicts=True,
                    unique_fields=["record_kind", "record_id", "part"],
                    update_fields=["change_id", "made_at"],
                )
                self.written[(record_type.kind, record.pk, name)] = change.id
        self.changes.append(change)


def save(*ops, by: Actor, made_at: datetime.datetime | None = None) -> Saved:
    """Do all of `ops`, and log them, as one action.

    Raises StaleEdit if written content changed since it was read, Refusal if a rule says
    no, and ValueError for a value or field that can't be saved. Nothing is written then.
    """
    if not isinstance(by, Actor):
        raise TypeError("save() needs to be told who is saving: by=Actor(...).")
    if not isinstance(by.person_id, uuid.UUID | None):
        raise ValueError("The person ID of whoever is saving must be a UUID.")
    for op in ops:
        if not isinstance(op, (Create, Update)):
            raise TypeError(f"save() can't do a {type(op).__name__}.")
        if not isinstance(op.record, Record):
            raise TypeError(f"save() writes records, not a {type(op.record).__name__}.")
        _check_id(op.record)
        if isinstance(op, Update):
            for name, version in op.based_on.items():
                if not isinstance(version, uuid.UUID | None):  # it would never match
                    raise ValueError(f"based_on for {op.record.kind}.{name} must be a UUID.")
    if _checks:  # a mistyped kind would otherwise turn its check off without a word
        wanted = frozenset().union(*(kinds for kinds, _ in _checks))
        if unknown := sorted(wanted - all_kinds().keys()):
            raise ImproperlyConfigured(f"after_save names no record type: {', '.join(unknown)}")
    received_at = timezone.now()
    if made_at is None:
        made_at = received_at
    elif timezone.is_naive(made_at):
        raise ValueError("made_at needs a time zone.")
    action = _Action(by, made_at.astimezone(datetime.UTC), received_at)
    with transaction.atomic():
        for op in ops:
            if isinstance(op, Create):
                action.create(op)
            else:
                action.update(op)
        if action.stale:
            raise StaleEdit(action.stale)
        kinds = {type(op.record).kind for op in ops}
        for wanted, check in list(_checks):
            if wanted & kinds:
                check(ops, by)
    for record, attributes in action.in_memory:
        for attname, value in attributes.items():
            setattr(record, attname, value)
        record._state.adding = False
        record._state.db = Change.objects.db
    return Saved(action.id, tuple(action.changes), ())
