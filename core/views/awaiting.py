"""My edits awaiting merge (§12): the list, one edit against what is stored, and settling it."""

from django.http import Http404
from django.shortcuts import redirect, render

from core.access import Decision, Owner, SignedIn, declare, may
from core.merge import current_record, diff, settle
from core.models import AwaitingMerge
from core.pages import page, require
from core.records import all_kinds

declare("awaiting_merge.list", SignedIn(), "see your own edits awaiting merge")
declare("awaiting_merge.read", Owner(), "see this edit awaiting merge")
declare("awaiting_merge.settle", Owner(), "settle this edit awaiting merge")


@page("awaiting_merge.list")
def awaiting_list(request):
    # Theirs only, in root mode too.
    mine = AwaitingMerge.objects.filter(owner_id=request.viewer.person_id, settled=False)
    items = [(item, *_names(item)) for item in mine.order_by("created_at", "pk")]
    return render(request, "awaiting_list.html", {"items": items})


@page(per_record=True)
def awaiting_item(request, item_id):
    item = _asked_for(request, "awaiting_merge.read", item_id)
    record = current_record(item)
    # What is stored is compared only if they may read it now.
    refused = _refused_reading(request.viewer, item, record)
    lines = diff(item, current=None if refused else record)
    kind, part = _names(item)
    # Only root mode gets to see another person's, which the page mustn't call "yours".
    theirs = item.owner_id != request.viewer.person_id
    context = {
        "item": item,
        "theirs": theirs,
        "kind": kind,
        "part": part,
        "lines": lines,
        "refused": refused,
        "stored": record is not None,
    }
    return render(request, "awaiting_item.html", context)


@page(per_record=True)
def settle_item(request, item_id):
    item = _asked_for(request, "awaiting_merge.settle", item_id)
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("awaiting_item", item_id)
    settle(item, by=request.viewer.actor())
    return redirect("awaiting_list")


def _asked_for(request, action, item_id) -> AwaitingMerge:
    """The item with this ID, if `action` is allowed on it.

    Asked before saying whether there is one, so that a missing one is answered as someone
    else's is.
    """
    item = AwaitingMerge.objects.filter(pk=item_id).first()
    require(request, action, item)
    if item is None:  # only root mode gets this far
        raise Http404
    return item


def _refused_reading(viewer, item, record) -> Decision | None:
    """Why `viewer` may not read what `record` holds now in the item's part. None if they may.

    That takes "<kind>.read", and also "<kind>.read_medical" for a medical part and
    "<kind>.read_contact" for a contact one. Without a rule, nobody may.
    """
    record_type = all_kinds().get(item.record_kind)
    part = record_type.parts.get(item.part) if record_type else None
    verbs = ["read"]
    if part and part.medical:
        verbs.append("read_medical")
    if part and part.contact:
        verbs.append("read_contact")
    decisions = (may(viewer, f"{item.record_kind}.{verb}", record) for verb in verbs)
    return next((decision for decision in decisions if not decision.allowed), None)


def _names(item):
    """What the record and the part of it are called."""
    record_type = all_kinds().get(item.record_kind)
    if record_type is None or item.part not in record_type.parts:
        return item.record_kind, item.part
    return record_type._meta.verbose_name, record_type._meta.get_field(item.part).verbose_name
