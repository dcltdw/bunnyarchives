"""The root log, for those who may read it. Shown a page at a time, as it only grows."""

import json
import re

from django.contrib.auth import get_user_model
from django.shortcuts import render

from core.access import AnyOf, NeedsTags, RootMode, declare
from core.models import RootLogEntry
from core.pages import page
from core.place import here
from core.records import Record, all_kinds

declare("rootlog.read", AnyOf(NeedsTags("RootLogReader"), RootMode()), "read the root log")

PAGE_SIZE = 50
_PLACE = re.compile(r"[0-9]{1,18}")  # a seq, and no longer than the database can hold

_DONE = {
    "create": "Created",
    "update": "Changed",
    "delete": "Deleted",
    "restore": "Restored",
    "purge": "Emptied",
}
_NOTED = {"entered": "Switched root mode on", "left": "Root mode ended"}


@page("rootlog.read")
def read_root_log(request):
    before = request.GET.get("before")
    entries = RootLogEntry.objects.order_by("-seq")
    if before is not None:
        if not _PLACE.fullmatch(before):
            return render(request, "root_log.html", {"no_such_place": True}, status=400)
        entries = entries.filter(seq__lt=int(before))
    found = list(entries[: PAGE_SIZE + 1])
    shown = found[:PAGE_SIZE]
    ids = {who for entry in shown for who in (entry.actor_id, entry.change_actor_id)}
    # Deleted accounts too: what they did stays theirs.
    names = dict(get_user_model().all_objects.filter(pk__in=ids).values_list("pk", "name"))
    only_some = _only_some_may_read(shown)
    context = {
        "rows": [_row(entry, names, only_some) for entry in shown],
        "newest": before is None,
        "older": shown[-1].seq if len(found) > PAGE_SIZE else None,
    }
    return render(request, "root_log.html", context)


def _only_some_may_read(entries) -> set:
    """The IDs of the records these entries are about that only some may read. Nothing of
    theirs was written here, so the page says so rather than that there was nothing.
    """
    wanted = {}
    for entry in entries:
        record_type = all_kinds().get(entry.record_kind)
        if record_type and record_type.only_some_may_read is not Record.only_some_may_read:
            wanted.setdefault(record_type, set()).add(entry.record_id)
    return {
        record.pk
        for record_type, ids in wanted.items()
        for record in record_type.all_objects.filter(pk__in=ids)
        if record.only_some_may_read()
    }


def _row(entry, names, only_some):
    """One entry, in the words the page shows."""
    row = {"entry": entry, "who": names.get(entry.actor_id) or "No name"}
    # When and where it was done, only if that isn't when and where it was written down.
    if entry.made_at.replace(microsecond=0) != entry.at.replace(microsecond=0):
        row["dated"] = entry.made_at
    if entry.made_where != here():
        row["made_on"] = entry.made_where
    if entry.what != "change":
        return row | {"done": _NOTED.get(entry.what, entry.what)}
    if entry.change_actor_id != entry.actor_id:
        row["in_another_name"] = True
        if entry.change_actor_id:  # without one, it is the program's own
            row["named"] = names.get(entry.change_actor_id) or "No name"
    record_type = all_kinds().get(entry.record_kind)
    part = record_type.parts.get(entry.part) if record_type else None
    record = record_type._meta.verbose_name if record_type else entry.record_kind
    name = record_type._meta.get_field(entry.part).verbose_name if part else entry.part
    hidden = bool(part) and (part.named_only_in_root_log or entry.record_id in only_some)
    lines = []
    if not hidden and entry.op != "purge":
        for label, value in (("Before", entry.before), ("After", entry.after)):
            # A change to nothing, or from it, says so. A new record has nothing before.
            if value is not None or entry.op == "update":
                lines.append((label, _as_text(value)))
    return row | {
        "done": _DONE.get(entry.op, entry.op),
        "record": record,
        "part": name,
        "hidden": hidden,
        # Not called "values": a row without it would offer a dictionary's own.
        "lines": lines,
    }


def _as_text(value):
    if value is None:
        return "nothing"
    if isinstance(value, str):
        return value or "(empty)"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
