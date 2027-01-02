"""Forms that change a record, and notice when someone else has changed it first (§12).

A form carries, signed, what it was loaded with. So only the boxes that were changed are sent
on, each based on the version that was shown: an untouched box undoes nobody's change, and an
edit to one that someone else has changed since is refused, and kept by
core.merge.save_or_keep. A form sent twice asks for what is stored already, which is no change.

The state is signed, not hidden: give `loaded`, and `reloaded`, only the parts that the form
shows to whoever is asking now. It is not permission: it isn't tied to a person and doesn't
expire, so a page asks who may edit each time it is sent, and reads what was typed with a form
that holds only what that viewer may edit.

A question before a step, such as committing, carries what it showed in the same way
(`asked_about`), so that a yes is to what was read (`changed_since_asked`, or, where the
question is about a whole set, `same_as_asked`). It too is signed, not hidden: as with
`loaded`, give it only parts that whoever is asked may read.
"""

import uuid
from collections.abc import Collection, Iterable

from django.core import signing
from django.db.models import OuterRef, Subquery

from core.models import PartVersion
from core.records import PartKind, Record
from core.save import Update
from core.values import _cleaned, _same, from_log, to_log

_SALT = "core.editing"
_ASKED = "core.editing.asked"  # so that neither state is taken for the other


class Unreadable(Exception):
    """The state of a form was altered, is not this record's, or lacks a box that was sent. Or
    what a question carried was altered, or is missing.
    """


def loaded(record: Record, parts: tuple[str, ...]) -> str:
    """What a form to change these parts of `record` is to carry: signed, values and versions.

    Brings `record` up to date as it does, so that the form, filled in from it afterwards,
    shows what the state says it showed.
    """
    return _signed(record, _shown_now(record, parts))


def changed(state: str, record: Record, typed: dict) -> Update | None:
    """An Update of the parts that `typed` has changed from what `state` says was shown.

    Each is based on the version that was shown. None if nothing was changed. `typed` may
    leave out parts of the state. Raises Unreadable if `state` was altered, is for another
    record, or lacks a part that `typed` has, as it may if a box has been added to the form
    since it was opened, by an update or by a tag the viewer has gained.
    """
    shown = _read(state, record)
    if unshown := sorted(set(typed) - set(shown)):
        raise Unreadable(f"The form's state has no part called {', '.join(unshown)}.")
    values, based_on = {}, {}
    for name, (value, version) in shown.items():
        if name not in typed:
            continue
        field = record._meta.get_field(name)
        new = _cleaned(type(record), name, typed[name])
        if _same(field, from_log(field, value), new):
            continue
        values[name] = new
        if record.parts[name].kind is PartKind.CONTENT:
            based_on[name] = version and uuid.UUID(version)
    return Update(record, values, based_on) if values else None


def reloaded(
    state: str, record: Record, parts: Collection[str], keep: Collection[str]
) -> tuple[str, bool]:
    """For a form that is shown again: a new state, and whether what it shows has changed.

    `parts` are those the form shows now, to whoever is asking now, and the new state holds no
    others: one they may no longer see is dropped, whatever `state` held of it. `keep` names
    those of `parts` whose boxes stay as they were typed. The state goes on holding what was
    shown for those, so that sending again still changes them, and someone else's change to
    one is still noticed. Every other part, and any that `state` lacks, is taken as it is now:
    `record` is brought up to date, so fill those boxes from it.

    The second answer is whether any of `parts` differs from what `state` showed of it. Raises
    Unreadable if `state` was altered, is for another record, or lacks a part in `keep`.
    """
    shown = _read(state, record)
    if outside := sorted(set(keep) - set(parts)):
        raise ValueError(f"The form doesn't show {', '.join(outside)}, so can't keep it.")
    if unshown := sorted(set(keep) - set(shown)):
        raise Unreadable(f"The form's state has no part called {', '.join(unshown)}.")
    now = _shown_now(record, tuple(parts))
    moved = False
    for name in now.keys() & shown.keys():
        field = record._meta.get_field(name)
        before, after = (from_log(field, each[name][0]) for each in (shown, now))
        moved = moved or not _same(field, before, after)
    return _signed(record, now | {name: shown[name] for name in keep}), moved


def asked_about(shown: Iterable[tuple[Record, tuple[str, ...]]]) -> str:
    """What a question is to carry: signed, these parts of each record as it shows them.

    Brings the records up to date, so show them afterwards. Raises ValueError if one record
    is given twice.
    """
    return signing.dumps(_as_shown(shown), salt=_ASKED, compress=True)


def changed_since_asked(
    state: str, shown: Iterable[tuple[Record, tuple[str, ...]]]
) -> list[Record]:
    """Which of these records aren't as the question showed them, or weren't shown at all.

    Call it in the transaction that saves the step, or a change could slip in between. Brings
    the records up to date. One that was shown and isn't given now is not noticed: for that,
    ask `same_as_asked`. Raises Unreadable if `state` was altered or isn't a question's, and
    ValueError if one record is given twice.
    """
    asked = _asked(state)
    shown = list(shown)
    now = _as_shown(shown)
    return [record for record, _ in shown if asked.get(_key(record)) != now[_key(record)]]


def same_as_asked(state: str, shown: Iterable[tuple[Record, tuple[str, ...]]]) -> bool:
    """Whether exactly the records the question showed are given now, with the same values.

    For a question about a whole set, such as a character and the skills it holds: one added,
    taken out or swapped since is a change. Call it in the transaction that saves the step.
    Brings the records up to date. Raises Unreadable if `state` was altered or isn't a
    question's, and ValueError if one record is given twice.
    """
    return _asked(state) == _as_shown(shown)


def _asked(state) -> dict:
    """{record: {part: value}} as the question that carried `state` showed them."""
    try:
        return signing.loads(state, salt=_ASKED)
    except signing.BadSignature:
        raise Unreadable from None


def _as_shown(shown) -> dict:
    """The same of `shown`, as stored now."""
    found = {}
    for record, parts in shown:
        key = _key(record)
        if key in found:  # it would be kept once, with whichever parts came last
            raise ValueError(f"The {record.kind} {record.pk} is given twice.")
        found[key] = _values(record, parts)
    return found


def _key(record) -> str:
    return f"{record.kind}:{record.pk}"


def _values(record, parts) -> dict:
    """{part: value} as stored. Values, not versions: changed and changed back is what was read."""
    return {name: value for name, (value, _) in _shown_now(record, parts).items()}


def _shown_now(record, parts) -> dict:
    """{part: [value, version]} as stored, with `record` brought up to date to match."""
    versions = {
        f"version_of_{name}": Subquery(
            PartVersion.objects.filter(
                record_kind=record.kind, record_id=OuterRef("pk"), part=name
            ).values("change_id")[:1]
        )
        for name in parts
    }
    # Read in one query, which sees the database at one moment, so the values and their
    # versions belong together without a transaction: one would hold the write lock.
    stored = type(record).all_objects.annotate(**versions).get(pk=record.pk)
    for field in record._meta.concrete_fields:
        setattr(record, field.attname, getattr(stored, field.attname))
    shown = {}
    for name in parts:
        field = record._meta.get_field(name)
        value = to_log(field, getattr(record, field.attname))
        version = getattr(stored, f"version_of_{name}")
        shown[name] = [value, version and str(version)]
    return shown


def _signed(record, shown) -> str:
    state = {"kind": record.kind, "id": str(record.pk), "parts": shown}
    return signing.dumps(state, salt=_SALT, compress=True)


def _read(state, record) -> dict:
    """{part: [value, version]} as `state` says they were shown."""
    try:
        read = signing.loads(state, salt=_SALT)
    except signing.BadSignature:
        raise Unreadable from None
    if (read["kind"], read["id"]) != (record.kind, str(record.pk)):
        raise Unreadable
    return read["parts"]
