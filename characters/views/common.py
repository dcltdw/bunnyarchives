"""What the pages of a character's sheet share.

None of them is given the staff notes: those have a page of their own (staff_notes.py).
"""

import uuid

from django.contrib.auth import get_user_model
from django.http import Http404
from django.urls import reverse

from characters import sheets
from characters.models import Character
from core import policies
from core.access import may
from core.grants import tags_by_person
from core.pages import require

UNCHANGED = "You didn't change anything."
UNREADABLE = "This form couldn't be read, so nothing was changed. Here it is as things are now."


def seen(request, character_id, *, deleted_too=False) -> Character:
    """The character at this address, for whoever may see it.

    To anyone else, and of a deleted one unless `deleted_too`, answered as an address with
    nothing at it. Ask this before anything else about the character.
    """
    character = Character.all_objects.select_related("owner").filter(pk=character_id).first()
    if character is None or not may(request.viewer, "character.read", character).allowed:
        raise Http404
    if character.deleted and not deleted_too:
        raise Http404
    require(request, "character.read", character)
    return character


def list_of(npc) -> str:
    """The list an NPC, or given False a PC, is on."""
    return reverse("npc_list" if npc else "character_list")


def as_id(text) -> uuid.UUID | None:
    """An ID that a form sent, or None if it isn't one."""
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


def staff_choices(other_than=None) -> list[tuple]:
    """Those an NPC may be handed to, as (ID, what to call them), by name."""
    staff = {pk for pk, tags in tags_by_person().items() if "Staff" in tags}
    found = get_user_model().objects.filter(pk__in=staff - {other_than})
    choices = []
    for each in found:
        # Two of one name are told apart by the address, or, without one, the account.
        told_apart = each.email or f"account ending {each.pk.hex[-6:]}"
        choices.append((each.pk, f"{each.name or 'No name'} ({told_apart})"))
    return sorted(choices, key=lambda choice: (choice[1].casefold(), str(choice[0])))


def over_cap(request, character) -> str:
    """The flag, in words, on a PC with more skills than the cap. Only staff are shown it."""
    return over_caps(request, [character]).get(character.pk, "")


def over_caps(request, characters) -> dict:
    """{character's ID: its flag}, of those among `characters` that have one. Asked of the
    database once, however many there are.
    """
    if not may(request.viewer, "character.list_all").allowed:
        return {}
    pcs = [each for each in characters if not each.npc]
    cap = policies.get("skill-cap")
    flags = {}
    for character_id, counted in sheets.counted_each(pcs).items():
        if counted > cap:
            have = "skill counts" if counted == 1 else "skills count"
            flags[character_id] = f"Over the skill cap: {counted} {have}, and the cap is {cap}."
    return flags


def skill_rows(request, character) -> list[dict]:
    """The skills on the sheet, and what to say of each to whoever is asking."""
    viewer = request.viewer
    staff = may(viewer, "character.change_locked").allowed
    mine = character.owner_id == viewer.person_id
    players_change = policies.get("players-change-skills")
    rows = []
    for held in sheets.held(character):
        locked = sheets.is_locked(held, players_change)
        words = ""
        if not character.npc:
            words = _lock(character, locked, mine=mine, staff=staff, free=players_change)
        rows.append(
            {
                "held": held,
                "skill": held.skill,
                "link": may(viewer, "skill.read", held.skill).allowed,
                "may_change": staff or not locked,
                "lock": words,
            }
        )
    return rows


def _lock(character, locked, *, mine, staff, free) -> str:
    """Whether a skill is locked, in words."""
    if locked and staff:
        return "Locked for the player. As staff, you can still change it."
    if locked:
        return "Locked: only staff can change it."
    can = "You can change this" if mine else "The player can change this"
    if free:  # P33
        return f"{can}."
    if character.approval != Character.APPROVED:
        return f"{can} until this character is approved."
    return f"{can} until {'you' if mine else 'they'} are checked in at an event."
