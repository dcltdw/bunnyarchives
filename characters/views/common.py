"""What the pages of a character's sheet share.

None of them is given the staff notes: those have a page of their own (staff_notes.py).
"""

import uuid

from django.http import Http404

from characters import sheets
from characters.models import Character
from core import policies
from core.access import may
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


def as_id(text) -> uuid.UUID | None:
    """An ID that a form sent, or None if it isn't one."""
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


def over_cap(request, character) -> str:
    """The flag, in words, on a PC with more skills than the cap. Only staff are shown it."""
    if character.npc or not may(request.viewer, "character.list_all").allowed:
        return ""
    cap, counted = policies.get("skill-cap"), sheets.counted(character)
    if counted <= cap:
        return ""
    have = "skill counts" if counted == 1 else "skills count"
    return f"Over the skill cap: {counted} {have}, and the cap is {cap}."


def skill_rows(request, character) -> list[dict]:
    """The skills on the sheet, and what to say of each to whoever is asking."""
    viewer = request.viewer
    staff = may(viewer, "character.change_locked").allowed
    mine = character.owner_id == viewer.person_id
    rows = []
    for held in sheets.held(character):
        locked = sheets.is_locked(held)
        rows.append(
            {
                "held": held,
                "skill": held.skill,
                "link": may(viewer, "skill.read", held.skill).allowed,
                "may_change": staff or not locked,
                "lock": "" if character.npc else _lock(character, locked, mine=mine, staff=staff),
            }
        )
    return rows


def _lock(character, locked, *, mine, staff) -> str:
    """Whether a skill is locked, in words."""
    if locked and staff:
        return "Locked for the player. As staff, you can still change it."
    if locked:
        return "Locked: only staff can change it."
    can = "You can change this" if mine else "The player can change this"
    if policies.get("players-change-skills"):
        return f"{can}."
    if character.approval != Character.APPROVED:
        return f"{can} until this character is approved."
    return f"{can} until {'you' if mine else 'they'} are checked in at an event."
