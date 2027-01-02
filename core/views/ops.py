"""The server settings screen (§22): a form for each setting, and one for the logo.

As on the policies screen, each setting's form carries what it was loaded with, signed, and an
edit of what someone else has changed since is kept as Awaiting Merge (§12). The logo is a
picture, not text: its form has an address of its own, and the last upload wins.
"""

import uuid

from django.core import signing
from django.shortcuts import redirect, render
from django.urls import reverse

from core import logo, ops
from core.access import NeedsTags, declare
from core.merge import Refused
from core.pages import page
from core.save import Refusal
from core.views.policies import UNCHANGED, UNREADABLE
from core.views.warning import note_saved, nothing_changed, saved_just_now

declare("ops.edit", NeedsTags("OpsAdmin"), "change the server settings")
# So that an edit awaiting merge can be shown beside what is stored now.
declare("ops_parameter.read", NeedsTags("OpsAdmin"), "see a server setting")

_LOADED = "core.ops-form"  # the salt of what a form was loaded with
# What the template calls each setting's form. Not "site_name" or "colours": every page has
# those already.
_BOXES = {
    "site-name": "site",
    "time-zone": "zone",
    "colours": "colour_box",
    "email-address": "from_address",
    "email-name": "from_name",
}
# One too big never gets this far: see bunnyarchives/asgi.py.
_NO_PICTURE = "Choose a picture smaller than 2 MB."


@page("ops.edit", during_setup=True)
def server_settings(request):
    if request.method != "POST":
        return _page(request)
    name = request.POST.get("setting", "")
    if name not in ops.SETTINGS:
        return nothing_changed(request, UNREADABLE, reverse("server_settings"), status=400)
    state = request.POST.get("state", "")
    loaded = _read_state(state, name)
    if loaded is None:
        return _page(request, name, errors=[UNREADABLE])
    value = request.POST.get("value", "")

    def again(message):
        """The page again, this setting's box still holding what was typed."""
        return _page(request, name, errors=[message], typed=value, state=state)

    # Against what they were shown: an untouched form mustn't undo anyone's change.
    if value == loaded["value"]:
        return _page(request, name, errors=[UNCHANGED])
    seen = loaded["version"] and uuid.UUID(loaded["version"])
    try:
        done = ops.change_from(name, value, seen, by=request.viewer.actor())
    except Refusal as refusal:
        return again(str(refusal))
    if isinstance(done, Refused):
        context = {
            "name": ops.SETTINGS[name].label,
            "items": done.awaiting,
            "shown": ops.get(name),
            "back": reverse("server_settings"),
        }
        return render(request, "setting_kept.html", context)
    note_saved(request)
    return redirect("server_settings")


@page("ops.edit", during_setup=True)
def change_logo(request):
    """Use an uploaded picture for the logo, or, if the form has "default", the default one."""
    if request.method != "POST":  # as after signing in again part way through sending
        return redirect("server_settings")
    picture = None
    if "default" not in request.POST:
        upload = request.FILES.get("picture")
        if upload is None:
            return _page(request, logo_errors=[_NO_PICTURE])
        try:
            picture = logo.prepare(upload.read())
        except Refusal as refusal:
            return _page(request, logo_errors=[str(refusal)])
    logo.change(picture, by=request.viewer.actor())
    note_saved(request)
    return redirect("server_settings")


def _read_state(state, name) -> dict | None:
    try:
        loaded = signing.loads(state, salt=_LOADED)
    except signing.BadSignature:
        return None
    return loaded if loaded["name"] == name else None


def _page(request, wrong="", errors=(), typed=None, state=None, logo_errors=()):
    """Every setting's form, with what is stored now, and the logo's.

    `wrong` is the setting that the errors are about. With `state`, its box holds `typed`
    and its form carries what it was first loaded with.
    """
    boxes = {}
    for name, setting in ops.SETTINGS.items():
        value, version = ops.stored(name)
        loaded = {"name": name, "value": value, "version": version and str(version)}
        box = {
            "label": setting.label,
            "value": value,
            "state": signing.dumps(loaded, salt=_LOADED, compress=True),
            "errors": errors if name == wrong else (),
        }
        if name == wrong and state is not None:
            box |= {"value": typed, "state": state}
        boxes[_BOXES[name]] = box
    zones = sorted(ops.time_zones())
    context = boxes | {
        "zones": zones,
        "known_zone": boxes["zone"]["value"] in zones,
        "colour_sets": ops.COLOUR_SETS,
        "known_colours": boxes["colour_box"]["value"] in ops.COLOUR_SETS,
        "has_logo": logo.version() is not None,
        "logo_errors": logo_errors,
        "saved": saved_just_now(request),
    }
    return render(request, "server_settings.html", context)
