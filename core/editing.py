"""Forms that change a record, and notice when someone else has changed it first (§12).

A form carries, signed, what it was loaded with. So only the boxes that were changed are sent
on, each based on the version that was shown: an untouched box undoes nobody's change, and an
edit to one that someone else has changed since is refused, and kept by
core.merge.save_or_keep. A form sent twice asks for what is stored already, which is no change.

The state is signed, not hidden: give `loaded` only the parts that the form shows. It is not
permission: it isn't tied to a person and doesn't expire, so a page asks who may edit each
time it is sent, and reads what was typed with a form that holds only what that viewer may
edit.
"""

import uuid
from collections.abc import Collection

from django.core import signing
from django.db.models import OuterRef, Subquery

from core.models import PartVersion
from core.records import PartKind, Record
from core.save import Update
from core.values import _cleaned, _same, from_log, to_log

_SALT = "core.editing"


class Unreadable(Exception):
    """The state of a form was altered, or is not this record's."""


def loaded(record: Record, parts: tuple[str, ...]) -> str:
    """What a form to change these parts of `record` is to carry: signed, values and versions.

    Brings `record` up to date as it does, so that the form, filled in from it afterwards,
    shows what the state says it showed.
    """
    return _signed(record, _shown_now(record, parts))


def changed(state: str, record: Record, typed: dict) -> Update | None:
    """An Update of the parts that `typed` has changed from what `state` says was shown.

    Each is based on the version that was shown. None if nothing was changed. `typed` may
    leave out parts of the state, but may not have one that the state lacks: that is a
    mistake in the program. Raises Unreadable if `state` was altered or is for another record.
    """
    shown = _read(state, record)
    _check_shown(typed, shown)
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


def reloaded(state: str, record: Record, keep: Collection[str]) -> tuple[str, bool]:
    """For a form that is shown again: a new state, and whether what it shows has changed.

    `keep` names the parts whose boxes stay as they were typed. The state goes on holding
    what was shown for those, so that sending again still changes them, and someone else's
    change to one is still noticed. Every other part is taken as it is now: `record` is
    brought up to date, so fill those boxes from it.

    The second answer is whether any part differs from what `state` showed. Raises Unreadable
    as `changed` does.
    """
    shown = _read(state, record)
    _check_shown(keep, shown)
    now = _shown_now(record, tuple(shown))
    moved = False
    for name in shown:
        field = record._meta.get_field(name)
        before, after = (from_log(field, each[name][0]) for each in (shown, now))
        moved = moved or not _same(field, before, after)
    return _signed(record, now | {name: shown[name] for name in keep}), moved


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


def _check_shown(names, shown):
    if unshown := sorted(set(names) - set(shown)):
        raise ValueError(f"The form's state has no part called {', '.join(unshown)}.")
