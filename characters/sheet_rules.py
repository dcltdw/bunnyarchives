"""What a character sheet may be, checked after every save, however it was saved.

Who may change a sheet at all is for the page to ask. Five things turn on who is saving and
are held here all the same, so that no other way of saving gets round them: who may take off a
locked skill, who may give a custom one, who may approve a character or ask for changes, who
may change its standing, and who may make an NPC or hand one over. None of the five holds the
program itself, which repeats removals after a restore. The steps that change a sheet are in
characters.sheets, and those that change whether a character is in play in characters.standing.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.db.models.functions import Lower

from characters.models import Character, HeldSkill, Skill, StaffNotes
from core import policies
from core.access import Viewer, may
from core.grants import tags_of
from core.models import PartVersion
from core.names import check_line, check_name
from core.save import Create, Delete, Purge, Refusal, Restore, Update, after_save
from core.status import COMMITTED
from core.tags import NEEDS_SECOND_STEP
from events.rules import checked_in_since

# The steps approval takes (§6). From Approved there is none: nothing goes back.
APPROVAL_STEPS = {
    Character.NOT_SUBMITTED: {Character.AWAITING},
    Character.AWAITING: {Character.CHANGES_REQUESTED, Character.APPROVED},
    Character.CHANGES_REQUESTED: {Character.AWAITING},
}

# The steps a PC's standing takes (§6, §13). Nothing goes back to Speculative.
STANDING_STEPS = {
    (Character.SPECULATIVE, Character.ACTIVE): "character.activate",
    (Character.ACTIVE, Character.RETIRED): "character.retire",
    (Character.RETIRED, Character.ACTIVE): "character.bring_back",
}

NEEDS_NAME = "The character needs a name."
NEEDS_CHANGES = "Say what should be changed."
NEEDS_NOTES = "A character is made with its staff notes."
KIND_KEPT = "A PC can't become an NPC, nor an NPC a PC. Make a new character instead."
STAYS_APPROVED = "An approved character stays approved."
APPROVAL_LOCKS = "Approval locks the skills a character has then, and only those."
APPROVAL_TIME = "The time of approval is when it is approved, and no other."
NOT_AN_APPROVER = "Only a character approver can approve a character or ask for changes."
LOCKED = "That skill is locked, so only staff can change it."
ONLY_SPECULATIVE = "Only a speculative character can be deleted."
NOT_ON_LIST = "That skill isn't on the list, so it wasn't added."
HELD_ALREADY = "That skill is on this sheet already."
NOT_ALTERED = "A skill on a sheet isn't altered: take it off and add the other."
NEEDS_APPROVAL = "A character has to be approved before it can be made active."
NOT_THAT_WAY = "A character goes from Speculative to Active, and then between Active and Retired."
ONLY_PLAYER_ACTIVATES = "Only its player can make a character active."
ONLY_RETIRERS = "Only its player or a character approver can retire a character."
STAFF_RETIRED = (
    "A character approver retired this character, so only a character approver can bring it "
    "back."
)
PLAYER_RETIRED = "Its player retired this character, so only they can bring it back."
WHO_RETIRED = "Who retired a character is written down when it is retired, and not changed."
ONLY_STAFF_STANDING = "Only staff can change an NPC's standing."
PC_KEPT = "A PC stays with its player. Only an NPC can be handed over."
OWNER_NOT_STAFF = "Only someone who holds the Staff tag can own an NPC."
ONLY_STAFF_MAKE = "Only staff can make an NPC."
ONLY_STAFF_HAND = "Only staff can hand over an NPC."


def held(character) -> list[HeldSkill]:
    """The skills on the sheet, by name. One deleted from the list is left out."""
    found = _live(character.pk).select_related("character", "skill")
    return list(found.order_by(Lower("skill__name"), "pk"))


def counted(character) -> int:
    """How many of the sheet's skills count toward the cap."""
    return _counted(character.pk)


def counted_each(characters) -> dict:
    """{character's ID: how many count toward the cap}, asked once for all of them. One with
    none isn't in it.
    """
    found = _counting([each.pk for each in characters]).values_list("character")
    return dict(found.annotate(Count("pk")).order_by())


def approval_locks(character_id) -> list[str]:
    """What approving this character would lock: the IDs of its HeldSkills, in order. That
    includes one whose skill is deleted from the list, which may be put back.
    """
    found = HeldSkill.objects.filter(character=character_id).values_list("pk", flat=True)
    return sorted(str(pk) for pk in found)


def is_locked(held_skill: HeldSkill, players_change=None) -> bool:
    """Whether this skill is locked for its character's player. Staff can change it anyway.

    A custom one always is. Otherwise, with P33 off, approval locks the skills a character
    has, which it writes down, and one picked later locks once its player is checked in to
    play. That is worked out each time, so a check-in that is undone unlocks what it locked.
    `players_change` is P33, for whoever has read it to ask of many skills.
    """
    character = held_skill.character
    if character.npc:
        return False
    if held_skill.skill.custom:
        return True
    if character.approval != Character.APPROVED:
        return False
    if players_change is None:
        players_change = policies.get("players-change-skills")
    if players_change:
        return False
    return str(held_skill.pk) in character.approved_skills or checked_in_since(
        character.owner_id, held_skill.created_at
    )


def may_own_npcs(person_id) -> bool:
    """Whether this account may be given an NPC: one that isn't deleted, and holds Staff.

    An account's details are erased only once it is deleted, so an erased one is neither.
    """
    live = get_user_model().objects.filter(pk=person_id)
    return live.exists() and "Staff" in tags_of(person_id)


def active_of(owner_id, *, other_than=None) -> Character | None:
    """The player's active PC, if they have one, `other_than` that with this ID.

    One that was deleted with their account counts: restoring the account brings it back, and
    checks nothing of what comes back with it.
    """
    found = Character.all_objects.filter(owner=owner_id, npc=False, standing=Character.ACTIVE)
    found = found.filter(Q(deleted=False) | Q(deleted_by_parent=True))
    return found.exclude(pk=other_than).first()


def active_already(active: Character, *, yours: bool) -> str:
    """Why a player's second character isn't made active: it names the first."""
    if yours:
        return (
            f"“{active.name}” is your active character already. Retire it first: you have "
            "one at a time."
        )
    return (
        f"“{active.name}” is this player's active character already. Retire it first: a "
        "player has one at a time."
    )


def _may_not(by, action: str, record=None) -> bool:
    """Whether a person is saving who may not do `action`. The program itself is not held to it.

    No tag asked about this way needs a code.
    """
    if by.person_id is None:
        return False
    held_tags = tags_of(by.person_id)
    viewer = Viewer(by.person_id, held_tags, held_tags - NEEDS_SECOND_STEP, by.root_mode)
    return not may(viewer, action, record).allowed


def _live(character_id):
    return HeldSkill.objects.filter(character=character_id, skill__deleted=False)


def _counted(character_id) -> int:
    return _counting([character_id]).count()


def _counting(character_ids):
    """The held skills on these sheets that count toward the cap."""
    found = HeldSkill.objects.filter(character__in=character_ids, skill__deleted=False)
    if not policies.get("custom-skills-count"):
        found = found.filter(skill__custom=False)
    return found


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


def _check_approval(character, was, by, *, erasing=False):
    """`was` is the character as it was stored before this save, or None if it is new.
    `erasing` is a purge of a deleted one, which may take away what was asked of it.
    """
    _check_answerer(character, was, by)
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
    if bool(character.changes_wanted.strip()) != sent_back and not (erasing and sent_back):
        if sent_back:
            raise Refusal(NEEDS_CHANGES)
        raise Refusal("Only a character that has been sent back says what should be changed.")
    if was is None or was.approval != Character.APPROVED:
        approved = character.approval == Character.APPROVED
        if approved and character.approved_at != _time_of_approval(character):
            raise Refusal(APPROVAL_TIME)
        if character.approved_skills != (approval_locks(character.pk) if approved else []):
            raise Refusal(APPROVAL_LOCKS)


def _check_answerer(character, was, by):
    """Approving, asking for changes and saying what is asked are an approver's."""
    approval, wanted = (was.approval, was.changes_wanted) if was else (Character.NOT_SUBMITTED, "")
    answers = (Character.APPROVED, Character.CHANGES_REQUESTED)
    answered = character.approval != approval and character.approval in answers
    # Emptied is what submitting again does, which is no answer.
    asked = character.changes_wanted and character.changes_wanted != wanted
    if (answered or asked) and _may_not(by, "character.approve"):
        raise Refusal(NOT_AN_APPROVER)


def _time_of_approval(character):
    """The date of the change that gave the character its time of approval: of this save."""
    version = PartVersion.objects.filter(
        record_kind=character.kind, record_id=character.pk, part="approved_at"
    )
    return version.values_list("made_at", flat=True).get()


def _check_standing(character, was, by):
    """Who may move a character, and where to. `was` is None for a new one.

    A PC is in play, or has been, only once approved. An NPC is moved by staff as they like.
    """
    old = was.standing if was else Character.SPECULATIVE
    moved = character.standing != old
    retired = character.standing == Character.RETIRED
    if character.retired_by_staff and (character.npc or not retired):
        raise Refusal(WHO_RETIRED)
    if character.npc:
        if moved and was is not None and _may_not(by, "character.set_standing", character):
            raise Refusal(ONLY_STAFF_STANDING)
        return
    if character.standing != Character.SPECULATIVE and character.approval != Character.APPROVED:
        raise Refusal(NEEDS_APPROVAL)
    if not moved:
        if was is not None and character.retired_by_staff != was.retired_by_staff:
            raise Refusal(WHO_RETIRED)
        return
    step = STANDING_STEPS.get((old, character.standing))
    if step is None:
        raise Refusal(NOT_THAT_WAY)
    # Asked of the character as it was: who retired it says who may bring it back.
    if was is not None and _may_not(by, step, was):
        if step == "character.activate":
            raise Refusal(ONLY_PLAYER_ACTIVATES)
        if step == "character.retire":
            raise Refusal(ONLY_RETIRERS)
        raise Refusal(STAFF_RETIRED if was.retired_by_staff else PLAYER_RETIRED)
    # By anyone but its player, it is staff who retire it.
    if retired and by.person_id is not None:
        if character.retired_by_staff != (by.person_id != character.owner_id):
            raise Refusal(WHO_RETIRED)


def _check_one_active(character, by):
    """One active PC for each player (§6). NPCs don't count."""
    if character.npc or character.standing != Character.ACTIVE:
        return
    if other := active_of(character.owner_id, other_than=character.pk):
        raise Refusal(active_already(other, yours=by.person_id == character.owner_id))


def _check_owner(character, was, by):
    """A PC keeps its player. An NPC is made and handed over by staff, to staff (§6).

    `was` is None for a new one.
    """
    if was is not None and character.owner_id == was.owner_id:
        return
    if not character.npc:
        if was is None:
            return
        raise Refusal(PC_KEPT)
    if was is None and _may_not(by, "character.create_npc"):
        raise Refusal(ONLY_STAFF_MAKE)
    if was is not None and _may_not(by, "character.hand_over", character):
        raise Refusal(ONLY_STAFF_HAND)
    if not may_own_npcs(character.owner_id):
        raise Refusal(OWNER_NOT_STAFF)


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
        _check_owner(character, was, by)
        if character.deleted:
            # By a person. The program, repeating a removal after a restore, is not held to
            # it: what was removed has to stay removed, however the backup has it.
            if isinstance(op, Delete) and by.person_id is not None:
                if character.standing != Character.SPECULATIVE:
                    raise Refusal(ONLY_SPECULATIVE)
            # What stands on a deleted one stands once it is restored, so a save that writes
            # it is held to approval's rules. The program's purge, erasing, is not.
            erasing = isinstance(op, Purge)
            if isinstance(op, (Create, Update)) or (erasing and by.person_id is not None):
                _check_approval(character, was, by, erasing=erasing)
            if isinstance(op, (Create, Update)):
                _check_standing(character, was, by)
                # Here, not as it is restored, where there may be no way left to put it right.
                _check_one_active(character, by)
            continue
        _check_values(character)
        _check_approval(character, was, by)
        _check_standing(character, was, by)
        _check_one_active(character, by)
        if isinstance(op, Create):
            if not StaffNotes.objects.filter(character=character).exists():
                raise Refusal(NEEDS_NOTES)
            if not character.npc and character.standing == Character.SPECULATIVE:
                _check_speculative(character.owner_id)


def _skills_before(ops):
    """How many counted on each character that a skill is about to be put on, and which of the
    skills about to be taken off are locked: both as things stand before the save.
    """
    counts = {
        op.record.character_id: _counted(op.record.character_id)
        for op in ops
        if op.record.kind == "held_skill" and isinstance(op, (Create, Restore))
    }
    taken = {
        op.record.pk for op in ops if op.record.kind == "held_skill" and isinstance(op, Delete)
    }
    found = HeldSkill.all_objects.filter(pk__in=taken).select_related("character", "skill")
    return counts, {each.pk for each in found if is_locked(each)}


@after_save("held_skill", before=_skills_before)
def _check_held_skills(ops, by, stood):
    counts, locked = stood
    for op in ops:
        if op.record.kind != "held_skill":
            continue
        if isinstance(op, Update):
            raise Refusal(NOT_ALTERED)
        # A skill that goes with its character, or its player's account, isn't in `ops`.
        if isinstance(op, Delete) and op.record.pk in locked:
            if _may_not(by, "character.change_locked"):
                raise Refusal(LOCKED)
        if not isinstance(op, (Create, Restore)):
            continue
        added = HeldSkill.all_objects.get(pk=op.record.pk)
        in_use = Skill.objects.filter(pk=added.skill_id, status=COMMITTED, revises=None)
        if isinstance(op, Create) and not in_use.exists():
            raise Refusal(NOT_ON_LIST)
        # Said as of any skill that isn't there, so that it tells a player of no custom one.
        if added.skill.custom and _may_not(by, "character.give_custom"):
            raise Refusal(NOT_ON_LIST)
        same = HeldSkill.objects.filter(character=added.character_id, skill=added.skill_id)
        if same.count() > 1:
            raise Refusal(HELD_ALREADY)
    # Over the cap and more than before (§6). So a cap that is lowered takes nothing away, and
    # a character that is over it can still swap one skill for another.
    cap = policies.get("skill-cap")
    for character_id, before in counts.items():
        npc = Character.all_objects.filter(pk=character_id, npc=True).exists()
        if not npc and _counted(character_id) > max(cap, before):
            raise Refusal(f"The skill cap is {cap}, so that skill wasn't added.")
