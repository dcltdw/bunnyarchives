"""Refused edits, kept as *Awaiting Merge* (§12).

A page saves with `save_or_keep`, so that nothing a person typed is lost when what they were
editing has changed. Code with no person waiting uses core.save.save. No exception raised
here may quote a value.
"""

import difflib
import json
import uuid
from dataclasses import dataclass

from django.db import models, transaction

from core.models import AwaitingMerge
from core.records import PartKind, all_kinds
from core.save import Actor, Create, Saved, StaleEdit, Update, save
from core.values import _cleaned, _same, to_log


@dataclass(frozen=True)
class Refused:
    action_id: uuid.UUID  # of the action that was refused
    awaiting: tuple[AwaitingMerge, ...]  # what was kept of it


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "same", "yours" (only in what was entered) or "current" (only stored now)
    text: str


def save_or_keep(*ops, by: Actor, made_at=None) -> Saved | Refused:
    """`save`, but an edit that comes too late is kept for `by` instead of raising.

    None of a refused action is applied. What was entered for it is kept as AwaitingMerge
    records: every value that differs from what is stored, not only the stale ones. The
    other errors of `save` are passed on, and then nothing is kept or written.
    """
    if isinstance(by, Actor) and by.person_id is None:
        raise ValueError("save_or_keep() needs a person, to keep a refused edit for.")
    # One transaction, so a crash can't come between refusing the edit and keeping it.
    with transaction.atomic():
        try:
            return save(*ops, by=by, made_at=made_at)  # undone completely if refused
        except StaleEdit as refusal:
            awaiting = _to_keep(ops, refusal, by.person_id)
            save(*(Create(each) for each in awaiting), by=by, made_at=made_at)
            return Refused(refusal.action_id, awaiting)


def _entered(ops):
    """(kind, ID, part) -> (record type, value, based on): what the ops would have stored.

    The last value given for a part wins, as operations happen in the order given. Delete,
    Restore and Purge have nothing entered, and credentials are left out.
    """
    entered = {}
    for op in ops:
        record_type = type(op.record)
        match op:
            case Create():
                values, based_on = {}, {}
                for name in record_type.parts:
                    attname = record_type._meta.get_field(name).attname
                    values[name] = getattr(op.record, attname)
            case Update():
                values, based_on = op.values, op.based_on
            case _:
                continue
        for name, part in record_type.parts.items():
            if name not in values or part.kind is PartKind.CREDENTIAL:
                continue
            key = (record_type.kind, op.record.pk, name)
            first_based_on = entered[key][2] if key in entered else None
            value = _cleaned(record_type, name, values[name])
            entered[key] = (record_type, value, first_based_on or based_on.get(name))
    return entered


def _to_keep(ops, refusal, owner_id):
    """An unsaved AwaitingMerge for each value the refused action would really have changed."""
    stale = set(refusal.stale)
    kept = []
    for key, (record_type, value, based_on) in _entered(ops).items():
        kind, record_id, name = key
        model_field = record_type._meta.get_field(name)
        current = record_type.all_objects.filter(pk=record_id).first()
        if current is None:  # it was to be created, so there is no version to speak of
            if value in model_field.empty_values:
                continue
            based_on = None
        elif _same(model_field, getattr(current, model_field.attname), value):
            continue
        kept.append(
            AwaitingMerge(
                owner_id=owner_id,
                record_kind=kind,
                record_id=record_id,
                part=name,
                based_on=based_on,
                submitted=to_log(model_field, value),
                refused_action_id=refusal.action_id,
                was_stale=key in stale,
            )
        )
    return tuple(kept)


def diff(awaiting: AwaitingMerge) -> list[DiffLine]:
    """What was entered against what is stored now, line by line. Nothing is kept of it.

    Where both have something in one place, the stored lines come first. A record that has
    been deleted counts as holding nothing, and so does one that was never created. Who may
    see this is for the caller to settle.
    """
    current, is_json = None, False
    record_type = all_kinds().get(awaiting.record_kind)
    part = record_type.parts.get(awaiting.part) if record_type else None
    if part is not None and part.kind is not PartKind.CREDENTIAL:
        model_field = record_type._meta.get_field(awaiting.part)
        is_json = isinstance(model_field, models.JSONField)
        if record := record_type.objects.filter(pk=awaiting.record_id).first():
            current = to_log(model_field, getattr(record, model_field.attname))
    stored, entered = _lines(current, is_json), _lines(awaiting.submitted, is_json)
    # autojunk would stop matching lines that are common in a long text.
    matcher = difflib.SequenceMatcher(a=stored, b=entered, autojunk=False)
    found = []
    for tag, start, end, entered_start, entered_end in matcher.get_opcodes():
        if tag == "equal":
            found += [DiffLine("same", line) for line in stored[start:end]]
        else:
            found += [DiffLine("current", line) for line in stored[start:end]]
            found += [DiffLine("yours", line) for line in entered[entered_start:entered_end]]
    return found


def _lines(value, is_json):
    """A value, as the change log keeps it, as lines of text."""
    if value is None:
        return []
    if is_json or not isinstance(value, str):  # in a JSON field, "5" and 5 are not the same
        value = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    return value.split("\n") if value else []


def settle(awaiting: AwaitingMerge, by: Actor) -> Saved:
    """The owner has dealt with it. It is kept, and is no longer waiting for them."""
    return save(Update(awaiting, {"settled": True}), by=by)
