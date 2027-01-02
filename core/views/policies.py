"""The policies screen (§22): the list, and a page to change each one.

What a value may be is core.policies's to say, and holds however it is saved. Each form
carries, signed, what it was loaded with: an edit of a policy that someone else has changed
since is kept as Awaiting Merge instead of being saved over theirs (§12), and a form sent
twice is not such an edit.
"""

import re
import uuid

from django.core import signing
from django.http import Http404
from django.shortcuts import redirect, render

from core import policies
from core.access import NeedsTags, declare
from core.merge import Refused
from core.pages import page
from core.save import Refusal
from core.views.warning import note_saved, saved_just_now

declare("policy.edit", NeedsTags("PolicyAdmin"), "change the policies")
# So that an edit awaiting merge can be shown beside what is stored now.
declare("policy_value.read", NeedsTags("PolicyAdmin"), "see a policy's value")

_LOADED = "core.policy-form"  # the salt of what a form was loaded with
_NEW_WAIVERS = 2  # empty boxes for adding waivers, at a time
UNCHANGED = "You didn't change anything."
UNREADABLE = "This form couldn't be read, so nothing was changed. Here it is as things are now."


@page("policy.edit", during_setup=True)
def policy_list(request):
    rows = [
        {"key": key, "name": policy.name} | _shown(key, policies.get(key))
        for key, policy in policies.POLICIES.items()
    ]
    context = {"policies": rows, "saved": saved_just_now(request)}
    return render(request, "policy_list.html", context)


@page("policy.edit", during_setup=True)
def edit_policy(request, key):
    if key not in policies.POLICIES:
        raise Http404
    if request.method != "POST":
        return _loaded_form(request, key)
    state = request.POST.get("state", "")
    loaded = _read_state(state, key)
    if loaded is None:
        return _loaded_form(request, key, errors=[UNREADABLE])
    try:
        value = _typed_value(key, request.POST, loaded)
        # Against what they were shown: an untouched form mustn't undo anyone's change.
        if value == loaded["value"]:
            return _loaded_form(request, key, errors=[UNCHANGED])
        seen = loaded["version"] and uuid.UUID(loaded["version"])
        done = policies.change_from(key, value, seen, by=request.viewer.actor())
    except Refusal as refusal:
        boxes = _typed_boxes(key, request.POST, loaded)
        return _form(request, key, boxes, state, errors=[str(refusal)])
    if isinstance(done, Refused):
        context = {
            "name": policies.POLICIES[key].name,
            "items": done.awaiting,
            "back": request.path,
        } | _shown(key, policies.get(key))
        return render(request, "setting_kept.html", context)
    note_saved(request)
    return redirect("policy_list")


def _shown(key, value) -> dict:
    """A value in words: "shown", or "waivers", the list of them."""
    if key == "required-waivers":
        return {"waivers": value, "shown": "" if value else "None yet"}
    if key == "root-holders":
        return {"shown": f"At least {value['min']}, at most {value['max']}"}
    if key == "audit-retention":
        if value == policies.FOREVER:
            return {"shown": "Forever"}
        return {"shown": "1 year" if value == 1 else f"{value} years"}
    if options := policies.POLICIES[key].options:
        chosen = [called for each, called in options if each in value]
        return {"shown": ", ".join(chosen) or "None"}
    if isinstance(value, bool):
        return {"shown": "On" if value else "Off"}
    return {"shown": "Not set yet" if value is None else str(value)}  # "0" is shown


def _loaded_form(request, key, errors=()):
    """The form, with what is stored now."""
    value, version = policies.stored(key)
    loaded = {"key": key, "value": value, "version": version and str(version)}
    if key == "required-waivers":
        # A new waiver's ID is chosen now, so that sending the form twice adds it once.
        loaded["new"] = [str(uuid.uuid4()) for _ in range(_NEW_WAIVERS)]
    state = signing.dumps(loaded, salt=_LOADED, compress=True)
    return _form(request, key, _stored_boxes(key, loaded), state, errors=errors)


def _read_state(state, key) -> dict | None:
    try:
        loaded = signing.loads(state, salt=_LOADED)
    except signing.BadSignature:
        return None
    return loaded if loaded["key"] == key else None


def _form(request, key, boxes, state, errors=()):
    policy = policies.POLICIES[key]
    context = {
        "key": key,
        "name": policy.name,
        "says": policy.says,
        "limits": policy.limits,
        "options": policy.options,
        "state": state,
        "errors": errors,
    } | boxes
    return render(request, "policy_form.html", context)


def _waiver_ids(loaded):
    """The ID that goes with each row of the waivers form, and whether it is stored."""
    return [(each["id"], True) for each in loaded["value"]] + [
        (waiver_id, False) for waiver_id in loaded["new"]
    ]


def _stored_boxes(key, loaded) -> dict:
    """What the boxes hold when the form is loaded."""
    value = loaded["value"]
    if key == "required-waivers":
        stored = {each["id"]: each for each in value}
        rows = [
            {"stored": known, "name": "", "version": "", "remove": False}
            | ({k: stored[waiver_id][k] for k in ("name", "version")} if known else {})
            for waiver_id, known in _waiver_ids(loaded)
        ]
        return {"rows": rows}
    if key == "root-holders":
        return {"min": value["min"], "max": value["max"]}
    if key == "audit-retention":
        forever = value == policies.FOREVER
        return {"mode": "forever" if forever else "years", "years": "" if forever else value}
    if policies.POLICIES[key].options:
        return {"chosen": value}
    if isinstance(value, bool):
        return {"value": "on" if value else "off"}
    return {"value": "" if value is None else value}


def _typed_boxes(key, posted, loaded) -> dict:
    """What was in the boxes, to show them again."""
    if key == "required-waivers":
        rows = [
            {
                "stored": known,
                "name": posted.get(f"name-{number}", ""),
                "version": posted.get(f"version-{number}", ""),
                "remove": f"remove-{number}" in posted,
            }
            for number, (_, known) in enumerate(_waiver_ids(loaded))
        ]
        return {"rows": rows}
    if policies.POLICIES[key].options:
        return {"chosen": posted.getlist("value")}
    return {name: posted.get(name, "") for name in ("value", "mode", "years", "min", "max")}


def _whole_number(text: str) -> int:
    text = text.strip()
    if not re.fullmatch("-?[0-9]{1,9}", text):
        raise Refusal("Type a whole number, in digits.")
    return int(text)


def _typed_value(key, posted, loaded):
    """The value the boxes ask for. Whether the policy may have it is for core.policies."""
    if key == "required-waivers":
        waivers = []
        for row, (waiver_id, known) in zip(
            _typed_boxes(key, posted, loaded)["rows"], _waiver_ids(loaded)
        ):
            if row["remove"]:
                continue
            if not known and not (row["name"].strip() or row["version"].strip()):
                continue  # an empty box for a new one, left empty
            waivers.append({"id": waiver_id, "name": row["name"], "version": row["version"]})
        return waivers
    if key == "root-holders":
        return {name: _whole_number(posted.get(name, "")) for name in ("min", "max")}
    if key == "audit-retention":
        mode = posted.get("mode")
        if mode == "forever":
            return policies.FOREVER
        if mode == "years":
            return _whole_number(posted.get("years", ""))
        raise Refusal("Choose how long to keep entries: a number of years, or forever.")
    if key == "rulebook-edition":
        return posted.get("value", "")
    if policies.POLICIES[key].limits:
        return _whole_number(posted.get("value", ""))
    if options := policies.POLICIES[key].options:
        # In the order they are offered, so that the same choice is the same value. One that
        # isn't offered is left for the policy to refuse.
        chosen = posted.getlist("value")
        offered = [value for value, _ in options]
        return [value for value in offered if value in chosen] + [
            value for value in chosen if value not in offered
        ]
    # A switch. Anything but "on" or "off" is left for the policy to refuse.
    return {"on": True, "off": False}.get(posted.get("value"))
