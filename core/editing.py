"""Forms that change a record, and notice when someone else has changed it first (§12).

A form carries, signed, what it was loaded with. So only the boxes that were changed are sent
on, each based on the version that was shown: an untouched box undoes nobody's change, and an
edit to one that someone else has changed since is refused, and kept by
core.merge.save_or_keep. A form sent twice asks for what is stored already, which is no change.

The state is signed, not hidden: give `loaded` only the parts that the form shows.
"""

import uuid

from django.core import signing
from django.db import transaction

from core.records import PartKind, Record
from core.save import Update, versions
from core.values import _cleaned, _same, from_log, to_log

_SALT = "core.editing"


class Unreadable(Exception):
    """The state of a form was altered, or is not this record's."""


def loaded(record: Record, parts: tuple[str, ...]) -> str:
    """What a form to change these parts of `record` is to carry: signed, values and versions.

    Brings `record` up to date as it does, so that the form, filled in from it afterwards,
    shows what the state says it showed.
    """
    # One transaction, so that the values and their versions belong together.
    with transaction.atomic():
        record.refresh_from_db()
        found = versions(record)
    shown = {}
    for name in parts:
        field = record._meta.get_field(name)
        value = to_log(field, getattr(record, field.attname))
        shown[name] = [value, found[name] and str(found[name])]
    state = {"kind": record.kind, "id": str(record.pk), "parts": shown}
    return signing.dumps(state, salt=_SALT, compress=True)


def changed(state: str, record: Record, typed: dict) -> Update | None:
    """An Update of the parts that `typed` has changed from what `state` says was shown.

    Each is based on the version that was shown. None if nothing was changed. A part that the
    form didn't show is left alone, whatever `typed` has for it. Raises Unreadable if `state`
    was altered or is for another record.
    """
    try:
        read = signing.loads(state, salt=_SALT)
    except signing.BadSignature:
        raise Unreadable from None
    if (read["kind"], read["id"]) != (record.kind, str(record.pk)):
        raise Unreadable
    values, based_on = {}, {}
    for name, (value, version) in read["parts"].items():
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
