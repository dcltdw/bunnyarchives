"""Character sheets: what one holds, picking its skills, and approval (§6).

Who may change a sheet is for the page to ask. Two things are asked here, inside the
transaction that saves, as they turn on what is stored at that moment: whether a skill is
locked for whoever is taking it off, and whether they may give a custom one. What a sheet may
be is in characters.sheet_rules, and holds however it is saved.

An answer to a character waiting for approval is to what the approver read: their page
carries the sheet's `fingerprint`, and nothing is done if the sheet differs from it by then.
Each answer emails the player a notice and a link, queued with the answer itself. The link is
to the sheet, which asks who may see it, so what is to be changed is not in the email.
"""

from django.db import transaction
from django.urls import reverse

from characters.models import Character, HeldSkill, StaffNotes
from characters.sheet_rules import (
    HELD_ALREADY,
    NOT_ON_LIST,
    approval_locks,
    counted,
    held,  # noqa: F401  (part of this module's interface)
)
from core import ops, policies
from core.access import Viewer, may
from core.editing import asked_about, same_as_asked
from core.grants import tags_of
from core.save import WHEN_MADE, Create, Delete, Refusal, Saved, Update, save
from core.tags import NEEDS_SECOND_STEP
from events.rules import checked_in_since
from mail import queue, sending

# What of a sheet is typed into it. The player's name is their account's.
SHEET = ("name", "pronouns", "background", "long_term_goals", "short_term_goals", "notes")

DELETED = "This character has been deleted."
APPROVED_ALREADY = "This character has been approved already."
NOT_WAITING = "This character isn't waiting for approval."
NPC_NOT_APPROVED = "An NPC isn't approved."
ASKED_SINCE = (
    "An approver has asked for changes since you were shown this page, so the character wasn't "
    "submitted. Read what is asked on its sheet first."
)
GONE = "That skill isn't on this sheet any more."
LOCKED = "That skill is locked, so only staff can change it."

APPROVED_EMAIL, CHANGES_EMAIL = "character-approved", "character-changes"
queue.add_kind(APPROVED_EMAIL, "A character was approved")
queue.add_kind(CHANGES_EMAIL, "Changes asked of a character")


class Changed(Refusal):
    """The sheet or its skills have changed since the approver was shown them."""

    def __init__(self):
        super().__init__("This character has changed since you were shown it.")


def create(character: Character, by) -> Saved:
    """Make a character, with its staff notes, which every one has."""
    return save(Create(character), Create(StaffNotes(character=character)), by=by)


def delete(character: Character, by) -> Saved:
    """Delete a speculative character, and with it its skills and staff notes."""
    with transaction.atomic():
        return save(Delete(_stored(character)), by=by)


def is_locked(held_skill: HeldSkill) -> bool:
    """Whether this skill is locked for its character's player. Staff can change it anyway.

    A custom one always is. Otherwise, with P33 off, approval locks the skills a character
    has, which it writes down, and one picked later locks once its player is checked in to
    play. That is worked out each time, so a check-in that is undone unlocks what it locked.
    """
    character = held_skill.character
    if character.npc:
        return False
    if held_skill.skill.custom:
        return True
    if character.approval != Character.APPROVED or policies.get("players-change-skills"):
        return False
    return str(held_skill.pk) in character.approved_skills or checked_in_since(
        character.owner_id, held_skill.created_at
    )


def pick(character: Character, skill, by) -> Saved:
    """Put `skill` on the sheet. Raises Refusal."""
    # Each of these takes the write lock as it starts, so what is read still holds at the save.
    with transaction.atomic():
        character = _stored(character)
        _check_may_give(skill, by)
        return save(Create(HeldSkill(character=character, skill=skill)), by=by)


def drop(held_skill: HeldSkill, by) -> Saved:
    """Take a skill off its sheet. Raises Refusal."""
    with transaction.atomic():
        return save(Delete(_changeable(held_skill, by)), by=by)


def swap(held_skill: HeldSkill, skill, by) -> Saved:
    """Take a skill off its sheet and put `skill` on it, in one save. Raises Refusal."""
    with transaction.atomic():
        old = _changeable(held_skill, by)
        # For itself it would be a new pick, and so a locked one would be locked no longer.
        if old.skill_id == skill.pk:
            raise Refusal(HELD_ALREADY)
        _check_may_give(skill, by)
        new = HeldSkill(character=old.character, skill=skill)
        return save(Delete(old), Create(new), by=by)


def submission(character: Character) -> str:
    """What the Submit button carries: signed, where approval stood and what was asked.

    Brings `character` up to date, so show it afterwards.
    """
    return asked_about(_as_offered(character))


def submit(character: Character, seen: str, by) -> Saved:
    """Ask for approval, from a page that showed `seen`, the character's `submission`.

    Submitting clears what an approver asked, so it isn't done from a page that doesn't show
    what is asked now. Asking again while it waits changes nothing. Raises Refusal, or
    core.editing.Unreadable.
    """
    with transaction.atomic():
        stored = _stored(character)
        if stored.npc:
            raise Refusal(NPC_NOT_APPROVED)
        if stored.approval == Character.APPROVED:
            raise Refusal(APPROVED_ALREADY)
        waiting = stored.approval == Character.AWAITING
        if not waiting and not same_as_asked(seen, _as_offered(stored)):
            raise Refusal(ASKED_SINCE)
        values = {"approval": Character.AWAITING, "changes_wanted": ""}
        return save(Update(character, values), by=by)


def approve(character: Character, seen: str, by) -> Saved:
    """Approve what `seen`, the sheet's fingerprint, says the approver read.

    Raises Refusal, Changed among them, or core.editing.Unreadable.
    """
    values = {"approval": Character.APPROVED, "approved_at": WHEN_MADE, "changes_wanted": ""}
    return _answer(
        character,
        seen,
        values,
        by,
        kind=APPROVED_EMAIL,
        subject="Your character was approved",
        says="{name} has been approved on {site}.\n\nSign in to see the sheet:",
    )


def ask_for_changes(character: Character, wanted: str, seen: str, by) -> Saved:
    """Send it back, saying what to change. As `approve` otherwise."""
    values = {"approval": Character.CHANGES_REQUESTED, "changes_wanted": wanted}
    return _answer(
        character,
        seen,
        values,
        by,
        kind=CHANGES_EMAIL,
        subject="Changes are asked of your character",
        says="Changes are asked of {name} on {site} before it can be approved.\n\n"
        "Sign in to see what to change:",
    )


def fingerprint(character: Character) -> str:
    """What an approver's page carries: signed, every part of the sheet and of its skills.

    Brings `character` up to date, so show it afterwards. The staff notes are no part of it.
    """
    return asked_about(_as_read(character, held(character)))


def same_as_read(character: Character, seen: str) -> bool:
    """Whether the sheet is still what `seen`, its fingerprint, says was shown.

    Brings `character` up to date. Raises core.editing.Unreadable.
    """
    return same_as_asked(seen, _as_read(character, held(character)))


def _as_offered(character) -> list:
    return [(character, ("approval", "changes_wanted"))]


def _as_read(character, skills) -> list:
    """What an approver reads of a sheet, as core.editing takes it: each record and its parts."""
    return [
        (character, (*SHEET, "owner")),
        (character.owner, ("name",)),
        *((each, ("character", "skill")) for each in skills),
        *((each.skill, ("name", "description", "needs_prep")) for each in skills),
    ]


def _answer(character, seen, values, by, *, kind, subject, says) -> Saved:
    with transaction.atomic():
        stored = _stored(character)
        if stored.approval == Character.APPROVED:
            raise Refusal(APPROVED_ALREADY)
        if stored.approval != Character.AWAITING:
            raise Refusal(NOT_WAITING)
        if not same_as_read(stored, seen):
            raise Changed
        if values["approval"] == Character.APPROVED:
            values = values | {"approved_skills": approval_locks(stored.pk)}
        done = save(Update(character, values), by=by)
        _tell(character, kind, subject, says)
        return done


def _tell(character, kind, subject, says):
    """Queue the email about an answer, to the player."""
    stored = Character.objects.get(pk=character.pk)
    # The name has passed core.names.check_name, so it can't add to what the body says.
    says = says.format(name=stored.name, site=ops.get("site-name"))
    link = sending.address(reverse("show_character", args=[stored.pk]))
    queue.put(kind, stored.owner, subject, f"{says}\n{link}\n")


def _stored(character) -> Character:
    """The character as it is stored now, which has to be one that isn't deleted."""
    found = Character.all_objects.get(pk=character.pk)
    if found.deleted:
        raise Refusal(DELETED)
    return found


def _changeable(held_skill, by) -> HeldSkill:
    """The skill as it is on its sheet now, if `by` may take it off."""
    found = HeldSkill.objects.filter(pk=held_skill.pk, skill__deleted=False)
    found = found.select_related("character", "skill").first()
    if found is None:
        raise Refusal(GONE)
    if is_locked(found) and not _may(by, "character.change_locked"):
        raise Refusal(LOCKED)
    return found


def _check_may_give(skill, by):
    # Said as of any skill that isn't there, so that it tells a player of no custom one.
    if skill.custom and not _may(by, "character.give_custom"):
        raise Refusal(NOT_ON_LIST)


def _may(by, action: str) -> bool:
    """core.access.may, for whoever is saving. No tag asked about this way needs a code."""
    held_tags = tags_of(by.person_id)
    viewer = Viewer(by.person_id, held_tags, held_tags - NEEDS_SECOND_STEP, by.root_mode)
    return may(viewer, action).allowed
