"""My edits awaiting merge (§12): the list, one edit against what is stored, and settling it."""

from django.http import Http404
from django.shortcuts import redirect, render

from core import ops, policies
from core.access import Owner, SignedIn, declare, refused_reading
from core.merge import current_record, diff, file_part, settle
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
    refused = refused_reading(request.viewer, item.record_kind, item.part, record)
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
    if address := file_part(item):  # an ID says nothing to anyone
        context |= {"lines": [], "a_file": True, "file": item.submitted and address(item)}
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


def _names(item):
    """What the record and the part of it are called."""
    # A policy or server setting has one part, so it is called by which one it is.
    if item.record_kind == "policy_value" and (key := policies.key_of(item.record_id)):
        return "policy", policies.POLICIES[key].name
    if item.record_kind == "ops_parameter" and (name := ops.name_of(item.record_id)):
        return "server setting", ops.SETTINGS[name].label
    record_type = all_kinds().get(item.record_kind)
    if record_type is None or item.part not in record_type.parts:
        return item.record_kind, item.part
    return record_type._meta.verbose_name, record_type._meta.get_field(item.part).verbose_name
