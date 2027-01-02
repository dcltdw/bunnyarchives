"""Characters in play (§6, §13): active and retired, NPCs, and handing an NPC over.

Who may move or hand over a character is for the page to ask. Who may move it, and where to,
is also in characters.sheet_rules, so it holds however it is saved. A PC goes from
Speculative to Active and then between Active and Retired. An NPC is moved by staff as they
like. None of it touches approval, or what approval locked.

A page carries what it showed of the character (`shown`, or `shown_owner`), and a step from a
page that is out of date does nothing. One that only finds done what it came to do, as when a
button is pressed twice, is no mistake.

A player whose character a CharacterApprover retires is emailed, in the save that retires it.
"""

from django.db import transaction
from django.urls import reverse

from characters import sheets
from characters.models import Character
from characters.sheet_rules import OWNER_NOT_STAFF, PC_KEPT, may_own_npcs
from core import ops
from core.editing import asked_about, same_as_asked
from core.save import Delete, Refusal, Restore, Saved, Update, save
from mail import queue, sending

CHANGED = "This character has changed since you were shown it, so nothing was done."
ACTIVE_NOW = "This character is active already."
IS_RETIRED = "This character is retired, so bring it back instead."
ONLY_ACTIVE = "Only an active character can be retired."
NOT_RETIRED = "This character isn't retired."
NOT_NPC = "Only an NPC's standing is chosen like this."
NO_STANDING = "Choose a standing."

RETIRED_EMAIL = "character-retired"
queue.add_kind(RETIRED_EMAIL, "A character was retired by staff")


def shown(character) -> str:
    """What a button that moves a character carries. Brings `character` up to date."""
    return asked_about(_as_moved(character))


def shown_owner(npc) -> str:
    """What the form that hands an NPC over carries. Brings `npc` up to date."""
    return asked_about(_as_owned(npc))


def activate(character, by, seen: str | None = None) -> Saved:
    """Put the character in play. Raises Refusal, or core.editing.Unreadable."""

    def check(stored):
        if stored.standing == Character.RETIRED:
            raise Refusal(IS_RETIRED)
        if stored.standing == Character.ACTIVE:
            raise Refusal(ACTIVE_NOW)

    return _move(character, Character.ACTIVE, by, seen, check)


def retire(character, by, seen: str | None = None) -> Saved:
    """Take it out of play. As `activate` otherwise."""

    def check(stored):
        if stored.standing != Character.ACTIVE:
            raise Refusal(ONLY_ACTIVE)

    return _move(character, Character.RETIRED, by, seen, check)


def bring_back(character, by, seen: str | None = None) -> Saved:
    """Make a retired character active again. As `activate` otherwise."""

    def check(stored):
        if stored.standing != Character.RETIRED:
            raise Refusal(NOT_RETIRED)

    return _move(character, Character.ACTIVE, by, seen, check)


def set_standing(npc, to: str, by, seen: str | None = None) -> Saved:
    """Give an NPC any standing. As `activate` otherwise."""

    def check(stored):
        if not stored.npc:
            raise Refusal(NOT_NPC)
        if to not in Character.STANDINGS:
            raise Refusal(NO_STANDING)

    return _move(npc, to, by, seen, check)


def hand_over(npc, to_person, by, seen: str | None = None) -> Saved:
    """Give an NPC to `to_person`, who has to be staff.

    One that was deleted with its owner's account is restored by this (§6). One that was
    deleted by itself stays so. Raises as `activate` does.
    """
    # Each of these takes the write lock as it starts, so what is read still holds at the save.
    with transaction.atomic():
        stored = Character.all_objects.get(pk=npc.pk)
        if not stored.npc:
            raise Refusal(PC_KEPT)
        if stored.deleted and not stored.deleted_by_parent:
            raise Refusal(sheets.DELETED)
        # The rule says this too, but not before a restore under a deleted account is refused.
        if not may_own_npcs(to_person.pk):
            raise Refusal(OWNER_NOT_STAFF)
        there = stored.owner_id == to_person.pk
        if seen is not None and not there and not same_as_asked(seen, _as_owned(stored)):
            raise Refusal(CHANGED)
        update = Update(npc, {"owner": to_person.pk})
        if not stored.deleted_by_parent:
            return save(update, by=by)
        # What went with an account can't be moved, so it is first deleted in its own right,
        # and then restored with what went with it.
        return save(Delete(stored), update, Restore(stored), by=by)


def _move(character, to, by, seen, check) -> Saved:
    """Give the character the standing `to`, once `check` finds that it may go from where it is."""
    with transaction.atomic():
        stored = Character.all_objects.get(pk=character.pk)
        if stored.deleted:
            raise Refusal(sheets.DELETED)
        # By anyone but its player, it is staff who retire a PC.
        by_staff = (
            to == Character.RETIRED
            and not stored.npc
            and by.person_id not in (None, stored.owner_id)
        )
        if seen is not None and not same_as_asked(seen, _as_moved(stored)):
            if (stored.standing, stored.retired_by_staff) != (to, by_staff):
                raise Refusal(CHANGED)
            return save(Update(character, {}), by=by)  # done already
        check(stored)
        retiring = stored.standing != Character.RETIRED and to == Character.RETIRED
        done = save(Update(character, {"standing": to, "retired_by_staff": by_staff}), by=by)
        if retiring and by_staff:
            _tell_retired(stored.pk)
        return done


def _as_moved(character) -> list:
    return [(character, ("standing", "retired_by_staff", "approval"))]


def _as_owned(npc) -> list:
    return [(npc, ("owner",))]


def _tell_retired(character_id):
    """Queue the email to the player whose character staff have just retired."""
    character = Character.objects.get(pk=character_id)
    # The name has passed core.names.check_name, so it can't add to what the body says.
    link = sending.address(reverse("show_character", args=[character.pk]))
    body = (
        f"{character.name} was retired on {ops.get('site-name')} by a character approver. "
        "Only a character approver can bring it back.\n\n"
        f"Sign in to see the sheet:\n{link}\n"
    )
    queue.put(RETIRED_EMAIL, character.owner, "Your character was retired", body)
