"""Refused edits, kept as *Awaiting Merge* (§12).

A page saves with `save_or_keep`, so that an edit refused because what it changes had changed
is kept for the person who made it. Only that is kept: on Refusal or ValueError nothing is, so
the caller still has to hold on to what was typed. Code with no person waiting uses
core.save.save. No exception raised here may quote a value.
"""

import bisect
import datetime
import difflib
import json
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import models, transaction
from django.utils import timezone

from core.models import AwaitingMerge
from core.records import PartKind, Record, all_kinds
from core.save import Actor, Create, Saved, StaleEdit, Update, save
from core.templatetags.times import with_zone
from core.values import _cleaned, _same, to_log

# The most work difflib may do for one diff, counted as lines looked at plus pairs of equal
# lines compared. Without a limit, repeated lines such as blank ones can make it take minutes.
MATCHING_BUDGET = 5_000_000

# The parts that name an uploaded file: (kind, part) -> where one that was kept is downloaded.
_file_parts: dict[tuple[str, str], Callable[[AwaitingMerge], str]] = {}


def add_file_part(kind: str, part: str, address: Callable[[AwaitingMerge], str]) -> None:
    """Say that a part names an uploaded file, so that an edit of it awaiting merge is offered
    to be downloaded, not shown as an ID. The app that has the part says so as it starts, and
    `address` gives where the file is, to whoever may read the edit.
    """
    _file_parts[kind, part] = address


def file_part(awaiting: AwaitingMerge) -> Callable[[AwaitingMerge], str] | None:
    """The `address` of the part this edit was to, if that names a file."""
    return _file_parts.get((awaiting.record_kind, awaiting.part))


@dataclass(frozen=True)
class Refused:
    """An action of which none was applied.

    Its passwords, deletes, restores and purges are simply undone and aren't listed, so
    `awaiting` can be empty.
    """

    action_id: uuid.UUID  # of the action that was refused
    awaiting: tuple[AwaitingMerge, ...]  # what was kept of it


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "same", "yours" (only in what was entered) or "current" (only stored now)
    text: str = field(repr=False)  # may be medical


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


def current_record(awaiting: AwaitingMerge) -> Record | None:
    """The record an edit was to, as it is now. None if it is deleted or was never created."""
    record_type = all_kinds().get(awaiting.record_kind)
    if record_type is None:
        return None
    return record_type.objects.filter(pk=awaiting.record_id).first()


def diff(awaiting: AwaitingMerge, *, current: Record | None) -> list[DiffLine]:
    """What was entered against what `current` holds, line by line. Nothing is kept of it.

    `current` is the record as `current_record` gives it, and only if whoever is to see the
    result may read it. Otherwise give None: nothing stored then has any part in the answer,
    which is what was entered, every line "yours".

    Where both have something in one place, the stored lines come first. A record that has
    been deleted counts as holding nothing. Who may see what was entered is for the caller
    to settle.
    """
    if current is not None:
        if (current.kind, current.pk) != (awaiting.record_kind, awaiting.record_id):
            raise ValueError("That is not the record this edit was to.")
    stored, entered, is_json = None, awaiting.submitted, False
    record_type = all_kinds().get(awaiting.record_kind)
    part = record_type.parts.get(awaiting.part) if record_type else None
    if part is not None and part.kind is not PartKind.CREDENTIAL:
        model_field = record_type._meta.get_field(awaiting.part)
        is_json = isinstance(model_field, models.JSONField)
        if current is not None and not current.deleted:
            stored = to_log(model_field, getattr(current, model_field.attname))
        if isinstance(model_field, models.DateTimeField):
            stored, entered = _time_shown(stored), _time_shown(entered)
    return _compare(_lines(stored, is_json), _lines(entered, is_json))


def _time_shown(value):
    """A time, as the change log keeps it, as a page shows it: not in UTC, as it is stored."""
    if value is None:
        return None
    time = timezone.localtime(datetime.datetime.fromisoformat(value))
    return with_zone(time, "j F Y, H:i")


def _lines(value, is_json):
    """A value, as the change log keeps it, as lines of text."""
    if value is None:
        return []
    if is_json or not isinstance(value, str):  # in a JSON field, "5" and 5 are not the same
        value = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    return value.split("\n") if value else []


def _compare(stored, entered):
    """Two lists of lines as DiffLines, in a bounded time.

    Lines found just once in each are matched first, as far as they come in the same order,
    which cuts an ordinary text into short stretches. difflib compares what lies between.
    """
    matcher = _LimitedMatcher()
    found, old_done, new_done = [], 0, 0
    for old, new in [*_anchors(stored, entered), (len(stored), len(entered))]:
        found += _between(matcher, stored[old_done:old], entered[new_done:new])
        found += [DiffLine("same", line) for line in stored[old : old + 1]]  # none at the end
        old_done, new_done = old + 1, new + 1
    return found


def _anchors(stored, entered):
    """Where to find, in each, the most lines that are once in each and in the same order."""
    in_stored, in_entered = Counter(stored), Counter(entered)
    where = {line: new for new, line in enumerate(entered) if in_entered[line] == 1}
    pairs = [
        (old, where[line])
        for old, line in enumerate(stored)
        if in_stored[line] == 1 and line in where
    ]
    # The longest rising run of the second numbers.
    lowest = []  # lowest[n]: the lowest number that a run of n + 1 pairs can end on
    last = []  # last[n]: which pair that is
    previous = []  # for each pair, the one before it in its run
    for index, (_, new) in enumerate(pairs):
        length = bisect.bisect_left(lowest, new)
        previous.append(last[length - 1] if length else None)
        lowest[length : length + 1] = [new]
        last[length : length + 1] = [index]
    run, index = [], last[-1] if last else None
    while index is not None:
        run.append(pairs[index])
        index = previous[index]
    return run[::-1]


def _between(matcher, old, new):
    """DiffLines for a stretch with no anchor in it."""
    # What both start and end with needs no matching.
    shorter = min(len(old), len(new))
    start = 0
    while start < shorter and old[start] == new[start]:
        start += 1
    end = 0
    while end < shorter - start and old[-1 - end] == new[-1 - end]:
        end += 1
    old_rest, new_rest = old[start : len(old) - end], new[start : len(new) - end]

    opcodes = [("replace", 0, len(old_rest), 0, len(new_rest))]
    if old_rest and new_rest:
        matcher.set_seqs(old_rest, new_rest)
        try:
            opcodes = matcher.get_opcodes()
        except _TooMuchWork:
            pass  # shown as one block of each
    found = [DiffLine("same", line) for line in old[:start]]
    for tag, old_start, old_end, new_start, new_end in opcodes:
        if tag == "equal":
            found += [DiffLine("same", line) for line in old_rest[old_start:old_end]]
        else:
            found += [DiffLine("current", line) for line in old_rest[old_start:old_end]]
            found += [DiffLine("yours", line) for line in new_rest[new_start:new_end]]
    found += [DiffLine("same", line) for line in old[len(old) - end :]]
    return found


class _TooMuchWork(Exception):
    pass


class _LimitedMatcher(difflib.SequenceMatcher):
    """A SequenceMatcher that gives up rather than do more than MATCHING_BUDGET in all."""

    def __init__(self):
        # autojunk would stop matching lines that are common in a long text.
        super().__init__(autojunk=False)
        self.budget = MATCHING_BUDGET

    def find_longest_match(self, alo, ahi, blo, bhi):
        pairs = sum(len(self.b2j.get(line, ())) for line in self.a[alo:ahi])
        if ahi - alo + pairs > self.budget:
            raise _TooMuchWork
        self.budget -= ahi - alo + pairs
        return super().find_longest_match(alo, ahi, blo, bhi)


def settle(awaiting: AwaitingMerge, by: Actor) -> Saved:
    """The owner has dealt with it. It is kept, and is no longer waiting for them.

    Like diff, this does not check who is asking: the caller must.
    """
    return save(Update(awaiting, {"settled": True}), by=by)
