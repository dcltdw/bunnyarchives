"""The buttons that put a character in play or take it out, and handing an NPC over (§6, §13).

Each is POST only, and stands on the sheet, which carries with it what it showed
(characters.standing). The one exception is the NPC of a deleted account, whose sheet isn't
shown: the list of NPCs has the form that hands it over.

Whether someone may press one is asked here, and characters.sheet_rules says it again of the
save. Bringing back asks whether they may retire, so that whoever pressed a button that has
gone since is told why in words, by the rule.
"""

from django.shortcuts import redirect
from django.urls import reverse

from characters import standing
from characters.views.common import as_id, seen
from core.editing import Unreadable
from core.pages import page, require
from core.save import Refusal
from core.views.warning import note_saved, nothing_changed
from people.models import Person

UNREADABLE = "This page couldn't be read, so nothing was done."
CHOOSE_STAFF = "Choose a staff member."


def _sheet_or_list(character) -> str:
    """Where to go back to: the sheet, unless the character has gone."""
    if not character.deleted:
        return reverse("show_character", args=[character.pk])
    return reverse("npc_list" if character.npc else "character_list")


def _press(request, character_id, action, step):
    """Do `step(character, what was shown, by)` for whoever may do `action`."""
    posted = request.method == "POST"
    character = seen(request, character_id, deleted_too=posted)
    require(request, action, character)
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if not posted:
        return redirect("show_character", character.pk)
    back = _sheet_or_list(character)
    try:
        step(character, request.POST.get("seen", ""), request.viewer.actor())
    except Unreadable:
        return nothing_changed(request, UNREADABLE, back)
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("show_character", character.pk)


@page("character.list")
def activate_character(request, character_id):
    return _press(
        request,
        character_id,
        "character.activate",
        lambda character, shown, by: standing.activate(character, by, seen=shown),
    )


@page("character.list")
def retire_character(request, character_id):
    return _press(
        request,
        character_id,
        "character.retire",
        lambda character, shown, by: standing.retire(character, by, seen=shown),
    )


@page("character.list")
def bring_back_character(request, character_id):
    return _press(
        request,
        character_id,
        "character.retire",
        lambda character, shown, by: standing.bring_back(character, by, seen=shown),
    )


@page("character.list")
def npc_standing(request, character_id):
    to = request.POST.get("standing", "")
    return _press(
        request,
        character_id,
        "character.set_standing",
        lambda npc, shown, by: standing.set_standing(npc, to, by, seen=shown),
    )


@page("character.list")
def hand_over_npc(request, character_id):
    def step(npc, shown, by):
        pk = as_id(request.POST.get("owner", ""))
        # A deleted account is for the step to refuse, by what it is rather than as unknown.
        to_person = Person.all_objects.filter(pk=pk).first() if pk else None
        if to_person is None:
            raise Refusal(CHOOSE_STAFF)
        standing.hand_over(npc, to_person, by, seen=shown)

    return _press(request, character_id, "character.hand_over", step)
