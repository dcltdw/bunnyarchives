"""Character sheets: what one holds, picking its skills, and approval (§6).

Who may change a sheet is for the page to ask. What a sheet may be, which skills are locked,
and who may give a custom skill or answer an approval, is in characters.sheet_rules, and holds
however it is saved.

An answer to a character waiting for approval is to what the approver read: their page
carries the sheet's `fingerprint`, and nothing is done if the sheet differs from it by then.
Each answer emails the player a notice and a link, queued with the answer itself. The link is
to the sheet, which asks who may see it, so what is to be changed is not in the email.
"""

from django.db import transaction
from django.urls import reverse

from characters.models import Character, HeldSkill, StaffNotes
from characters.sheet_rules import (  # noqa: F401  (what only reads is offered here too)
    HELD_ALREADY,
    approval_locks,
    counted,
    counted_each,
    held,
    is_locked,
)
from core import ops
from core.editing import asked_about, same_as_asked
from core.save import WHEN_MADE, Create, Delete, Refusal, Saved, Update, save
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


def create_once(character: Character, by) -> Character | None:
    """Make a character, unless the one with its ID has been made: then that one is returned.

    For a form that may be sent twice, whose ID was chosen as it was shown. Raises Refusal.
    """
    # The write lock is taken as this starts, so of two sent at once the second finds it made.
    with transaction.atomic():
        made = Character.all_objects.filter(pk=character.pk).first()
        if made is None:
            create(character, by)
        return made


def delete(character: Character, by) -> Saved:
    """Delete a speculative character, and with it its skills and staff notes."""
    with transaction.atomic():
        return save(Delete(_stored(character)), by=by)


def pick(character: Character, skill, by) -> Saved:
    """Put `skill` on the sheet. Raises Refusal."""
    # Each of these takes the write lock as it starts, so what is read still holds at the save.
    with transaction.atomic():
        character = _stored(character)
        return save(Create(HeldSkill(character=character, skill=skill)), by=by)


def drop(held_skill: HeldSkill, by) -> Saved:
    """Take a skill off its sheet. Raises Refusal."""
    with transaction.atomic():
        return save(Delete(_on_the_sheet(held_skill)), by=by)


def swap(held_skill: HeldSkill, skill, by) -> Saved:
    """Take a skill off its sheet and put `skill` on it, in one save. Raises Refusal."""
    with transaction.atomic():
        old = _on_the_sheet(held_skill)
        # For itself it would be a new pick, and so a locked one would be locked no longer.
        if old.skill_id == skill.pk:
            raise Refusal(HELD_ALREADY)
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
        says="{name} has been approved on {site}.\n\nSign in to see the sheet. When you want to "
        "play the character, make it active there:",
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


def _on_the_sheet(held_skill) -> HeldSkill:
    """The skill as it is on its sheet now."""
    found = HeldSkill.objects.filter(pk=held_skill.pk, skill__deleted=False)
    found = found.select_related("character", "skill").first()
    if found is None:
        raise Refusal(GONE)
    return found
