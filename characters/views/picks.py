"""The skills of a character's sheet: adding one, swapping one for another, taking one off.

Nothing here asks first: each is undone by doing the opposite while the skill isn't locked.
What is locked for whom, and who may give a custom one, are in characters.sheet_rules, and
hold however it is saved.
"""

from django.shortcuts import redirect, render
from django.urls import reverse

from characters import catalog, sheets
from characters.models import HeldSkill, Skill
from characters.sheet_rules import NOT_ON_LIST
from characters.views.common import as_id, over_cap, seen, skill_rows
from core import policies
from core.access import may
from core.pages import page, require
from core.save import Refusal
from core.views.warning import note_saved, nothing_changed, saved_just_now

CHOOSE = "Choose a skill first."


@page("character.list")
def character_skills(request, character_id):
    posted = request.method == "POST"
    character = seen(request, character_id, deleted_too=posted)
    require(request, "character.edit", character)
    if not posted:
        return _page(request, character)
    if character.deleted:
        return nothing_changed(request, sheets.DELETED, reverse("character_list"))
    try:
        _act(request, character)
    except Refusal as refusal:
        return _page(request, character, errors=[str(refusal)])
    note_saved(request)
    return redirect("character_skills", character.pk)


def _act(request, character):
    """Do what was sent. Raises Refusal."""
    action, by = request.POST.get("action", "add"), request.viewer.actor()
    if action == "drop":
        return sheets.drop(_held(request, character), by=by)
    if action == "swap":
        held = _held(request, character)
        return sheets.swap(held, _skill(request), by=by)
    return sheets.pick(character, _skill(request), by=by)


def _held(request, character) -> HeldSkill:
    """The skill on this sheet that the form is about: no other sheet's."""
    pk = as_id(request.POST.get("held", ""))
    held = HeldSkill.objects.filter(pk=pk, character=character).first() if pk else None
    if held is None:
        raise Refusal(sheets.GONE)
    return held


def _skill(request) -> Skill:
    pk = as_id(request.POST.get("skill", ""))
    if pk is None:
        raise Refusal(CHOOSE)
    # One that isn't there is said of as one that may not be picked is.
    skill = Skill.objects.filter(pk=pk).first()
    if skill is None:
        raise Refusal(NOT_ON_LIST)
    return skill


def _page(request, character, errors=()):
    rows = skill_rows(request, character)
    on_sheet = {row["skill"].pk for row in rows}
    ordinary = [each for each in catalog.pickable() if each.pk not in on_sheet]
    custom = []
    if may(request.viewer, "character.give_custom").allowed:
        custom = [each for each in catalog.grantable_custom() if each.pk not in on_sheet]
    cap, counted = policies.get("skill-cap"), sheets.counted(character)
    full = not character.npc and counted >= cap
    custom_counts = policies.get("custom-skills-count")
    context = {
        "character": character,
        "skills": rows,
        "errors": errors,
        "saved": saved_just_now(request),
        "over": over_cap(request, character),
        "cap": cap,
        "counted": counted,
        "custom_counts": custom_counts,
        "full": full,
        "ordinary": ordinary,
        "custom": custom,
        "may_add": ordinary and not full,
        "may_give": custom and not (full and custom_counts),
        # Swapping one for another adds nothing, so it is offered at the cap too.
        "swaps": ordinary + custom,
    }
    return render(request, "character_skills.html", context)
