"""What a character sheet may be, checked after every save, however it was saved.

Who may change one is for the page to ask. What is locked for whom is in characters.sheets, as
that turns on who is asking. The steps that change a sheet are there too.
"""

from django.core.exceptions import ValidationError
from django.db.models.functions import Lower

from characters.models import Character, HeldSkill, Skill, StaffNotes
from core import policies
from core.names import check_line, check_name
from core.save import Create, Delete, Refusal, Restore, Update, after_save
from core.status import COMMITTED

# The steps approval takes (§6). From Approved there is none: nothing goes back.
APPROVAL_STEPS = {
    Character.NOT_SUBMITTED: {Character.AWAITING},
    Character.AWAITING: {Character.CHANGES_REQUESTED, Character.APPROVED},
    Character.CHANGES_REQUESTED: {Character.AWAITING},
}

NEEDS_NAME = "The character needs a name."
NEEDS_CHANGES = "Say what should be changed."
NEEDS_NOTES = "A character is made with its staff notes."
KIND_KEPT = "A PC can't become an NPC, nor an NPC a PC. Make a new character instead."
STAYS_APPROVED = "An approved character stays approved."
APPROVAL_LOCKS = "Approval locks the skills a character has then, and only those."
ONLY_SPECULATIVE = "Only a speculative character can be deleted."
NOT_ON_LIST = "That skill isn't on the list, so it wasn't added."
HELD_ALREADY = "That skill is on this sheet already."
NOT_ALTERED = "A skill on a sheet isn't altered: take it off and add the other."


def held(character) -> list[HeldSkill]:
    """The skills on the sheet, by name. One deleted from the list is left out."""
    found = _live(character.pk).select_related("skill")
    return list(found.order_by(Lower("skill__name"), "pk"))


def counted(character) -> int:
    """How many of the sheet's skills count toward the cap."""
    return _counted(character.pk)


def approval_locks(character_id) -> list[str]:
    """What approving this character would lock: the IDs of its HeldSkills, in order. That
    includes one whose skill is deleted from the list, which may be put back.
    """
    found = HeldSkill.objects.filter(character=character_id).values_list("pk", flat=True)
    return sorted(str(pk) for pk in found)


def _live(character_id):
    return HeldSkill.objects.filter(character=character_id, skill__deleted=False)


def _counted(character_id) -> int:
    found = _live(character_id)
    if not policies.get("custom-skills-count"):
        found = found.filter(skill__custom=False)
    return found.count()


def _check_values(character):
    if not character.name.strip():
        raise Refusal(NEEDS_NAME)
    if character.name != character.name.strip():
        raise Refusal("The character's name can't start or end with a space.")
    try:
        check_name(character.name)  # which also makes it safe in an email
        check_line(character.pronouns, "The pronouns")
    except ValidationError as error:
        raise Refusal(error.messages[0]) from None


def _check_approval(character, was):
    """`was` is the character as it was stored before this save, or None if it is new."""
    if was is None:
        if character.approval != Character.NOT_SUBMITTED:
            raise Refusal("A new character hasn't been submitted yet.")
    elif was.approval == Character.APPROVED:
        if _approved_as(character) != _approved_as(was):
            raise Refusal(STAYS_APPROVED)
    elif character.approval != was.approval:
        if character.approval not in APPROVAL_STEPS[was.approval]:
            raise Refusal("A character is submitted, and only then approved or sent back.")
    if character.npc and character.approval != Character.NOT_SUBMITTED:
        raise Refusal("An NPC isn't approved.")
    if (character.approved_at is None) == (character.approval == Character.APPROVED):
        raise Refusal("A character has a time of approval once it is approved, and only then.")
    sent_back = character.approval == Character.CHANGES_REQUESTED
    if bool(character.changes_wanted.strip()) != sent_back:
        if sent_back:
            raise Refusal(NEEDS_CHANGES)
        raise Refusal("Only a character that has been sent back says what should be changed.")
    if was is None or was.approval != Character.APPROVED:
        approved = character.approval == Character.APPROVED
        if character.approved_skills != (approval_locks(character.pk) if approved else []):
            raise Refusal(APPROVAL_LOCKS)


def _approved_as(character):
    return character.approval, character.approved_at, character.approved_skills


def _check_speculative(owner_id):
    """The cap on speculative characters is checked only as one is made (§6, P8)."""
    cap = policies.get("speculative-cap")
    found = Character.objects.filter(owner=owner_id, npc=False, standing=Character.SPECULATIVE)
    if found.count() > cap:
        characters = "character" if cap == 1 else "characters"
        raise Refusal(
            f"A player can have {cap} speculative {characters} at most, so no new one was made."
        )


def _stored(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "character"}
    return {each.pk: each for each in Character.all_objects.filter(pk__in=ids)}


@after_save("character", before=_stored)
def _check_characters(ops, by, stood):
    for op in ops:
        if op.record.kind != "character":
            continue
        character = Character.all_objects.get(pk=op.record.pk)
        was = stood.get(character.pk)
        if was is not None and character.npc != was.npc:
            raise Refusal(KIND_KEPT)
        if character.deleted:
            # By a person. The program, repeating a removal after a restore, is not held to
            # it: what was removed has to stay removed, however the backup has it.
            if isinstance(op, Delete) and by.person_id is not None:
                if character.standing != Character.SPECULATIVE:
                    raise Refusal(ONLY_SPECULATIVE)
            continue
        _check_values(character)
        _check_approval(character, was)
        if isinstance(op, Create):
            if not StaffNotes.objects.filter(character=character).exists():
                raise Refusal(NEEDS_NOTES)
            if not character.npc and character.standing == Character.SPECULATIVE:
                _check_speculative(character.owner_id)


def _counts_before(ops):
    """How many counted on each character that a skill is about to be put on."""
    return {
        op.record.character_id: _counted(op.record.character_id)
        for op in ops
        if op.record.kind == "held_skill" and isinstance(op, (Create, Restore))
    }


@after_save("held_skill", before=_counts_before)
def _check_held_skills(ops, by, stood):
    for op in ops:
        if op.record.kind != "held_skill":
            continue
        if isinstance(op, Update):
            raise Refusal(NOT_ALTERED)
        if not isinstance(op, (Create, Restore)):
            continue
        added = HeldSkill.all_objects.get(pk=op.record.pk)
        in_use = Skill.objects.filter(pk=added.skill_id, status=COMMITTED, revises=None)
        if isinstance(op, Create) and not in_use.exists():
            raise Refusal(NOT_ON_LIST)
        same = HeldSkill.objects.filter(character=added.character_id, skill=added.skill_id)
        if same.count() > 1:
            raise Refusal(HELD_ALREADY)
    # Over the cap and more than before (§6). So a cap that is lowered takes nothing away, and
    # a character that is over it can still swap one skill for another.
    cap = policies.get("skill-cap")
    for character_id, before in stood.items():
        npc = Character.all_objects.filter(pk=character_id, npc=True).exists()
        if not npc and _counted(character_id) > max(cap, before):
            raise Refusal(f"The skill cap is {cap}, so that skill wasn't added.")
