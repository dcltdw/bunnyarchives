"""What a skill may be, checked after every save, however it was saved.

Who may change one is for the page to ask. The steps that change the list are in
characters.catalog.
"""

from django.core.exceptions import ValidationError

from characters.models import Skill
from core.names import check_name, folded
from core.save import Delete, Refusal, Restore, after_save
from core.status import COMMITTED, DRAFT, ISSUED, WORKING

# The steps a skill takes. A committed one stays so, and is revised in a working copy.
STEPS = {DRAFT: {WORKING}, WORKING: {COMMITTED}}
TEXT = ("name", "description", "needs_prep")  # what a working copy may change

LONGEST_NAME = Skill._meta.get_field("name").max_length
NEEDS_NAME = "The skill needs a name."
NOT_DIRECTLY = "A committed skill isn't changed directly. Revise it instead."
ONE_COPY = "There is a working copy of this skill already."
STATUS_KEPT = "A deleted skill's status isn't changed. Put it back first."
NOT_WRITTEN = "A working copy is committed only by writing its text onto its skill."
# None of these names the other skill: whoever is saving may not be one who may see it.
NAME_TAKEN = "Another skill has this name, or one that differs only in capitals or spacing."
NAME_TAKEN_SINCE = (
    "Another skill has this name now, so this one can't be put back until that one is renamed."
)
COPY_NAME_TAKEN = (
    "Another skill has the name of this one's working copy now, so this one can't be put "
    "back until that one is renamed."
)


def spent(skill) -> bool:
    """Whether this is a working copy that has been committed, which is deleted for good."""
    return skill.deleted and skill.revises_id is not None and skill.status == COMMITTED


def _check_values(skill):
    if not skill.name.strip():
        raise Refusal(NEEDS_NAME)
    if skill.name != skill.name.strip():
        raise Refusal("The skill's name can't start or end with a space.")
    try:
        check_name(skill.name)
    except ValidationError as error:
        raise Refusal(error.messages[0]) from None


def _check_unchanged(skill, was):
    if skill.custom != was.custom:
        raise Refusal("A skill can't be changed to or from a custom one.")
    if skill.revises_id != was.revises_id or skill.made_from != was.made_from:
        raise Refusal("A working copy stays with its skill.")


def _check_status(skill, was):
    """`was` is the skill as it was stored before this save, or None if it is new."""
    if skill.status == ISSUED:
        raise Refusal("A skill is never Issued.")
    if was is None or skill.status == was.status or skill.status in STEPS.get(was.status, ()):
        return
    if was.status == COMMITTED:
        raise Refusal("A committed skill stays committed. Revise it instead.")
    if was.status == DRAFT:
        raise Refusal("A Draft is shared before it is committed.")
    raise Refusal("A shared skill can't be made a Draft again.")


def _check_copy(copy, was):
    """A live working copy: one to a skill, of a committed one, and Working until it is."""
    original = Skill.all_objects.get(pk=copy.revises_id)
    if was is None and (original.revises_id is not None or original.status != COMMITTED):
        raise Refusal("Only a committed skill has a working copy.")
    if copy.status != WORKING:
        raise Refusal("A working copy stays Working until it is committed.")
    if copy.custom != original.custom:
        raise Refusal("A working copy is custom only if its skill is.")
    if Skill.objects.filter(revises=original).exclude(pk=copy.pk).exists():
        raise Refusal(ONE_COPY)


def _committed_by(ops, skill, stood) -> bool:
    """Whether this save commits the working copy of `skill`, which writes its text onto it."""
    for op in ops:
        if op.record.kind != "skill" or not isinstance(op, Delete):
            continue
        was = stood.get(op.record.pk)
        if was is None or was.deleted or was.revises_id != skill.pk:
            continue
        copy = Skill.all_objects.get(pk=op.record.pk)
        if spent(copy) and all(getattr(copy, part) == getattr(skill, part) for part in TEXT):
            return True
    return False


def _check_text(ops, skill, was, stood):
    """A committed skill's text is written only by committing its working copy, and a copy is
    Committed only by that. Of a deleted skill too, which comes back as it was left.
    """
    if was is None:
        return
    if skill.revises_id is not None:
        # A live copy that isn't Working is refused by _check_copy.
        if skill.deleted and skill.status == COMMITTED and was.status != COMMITTED:
            original = Skill.all_objects.get(pk=skill.revises_id)
            if any(getattr(skill, part) != getattr(original, part) for part in TEXT):
                raise Refusal(NOT_WRITTEN)
    elif was.status == COMMITTED:
        changed = any(getattr(skill, part) != getattr(was, part) for part in TEXT)
        if changed and not _committed_by(ops, skill, stood):
            raise Refusal(NOT_DIRECTLY)


def _check_names(skills, restored):
    """No two live skills have one name, except a skill and its own working copy.

    `restored` are the IDs of those this save puts back.
    """
    named = {}
    for pk, name, revises in Skill.objects.values_list("pk", "name", "revises_id"):
        named.setdefault(folded(name), []).append((pk, revises))
    for skill in skills:
        for pk, revises in named.get(folded(skill.name), ()):
            if pk in (skill.pk, skill.revises_id) or revises == skill.pk:
                continue
            if skill.pk in restored:
                raise Refusal(NAME_TAKEN_SINCE)
            if skill.revises_id in restored:
                raise Refusal(COPY_NAME_TAKEN)
            raise Refusal(NAME_TAKEN)


def _stored(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "skill"}
    return {skill.pk: skill for skill in Skill.all_objects.filter(pk__in=ids)}


@after_save("skill", before=_stored)
def _check_skills(ops, by, stood):
    """Every skill saved, however it was saved, is one there may be."""
    # In the order they were saved, so that the first thing wrong is the one said.
    ids = dict.fromkeys(op.record.pk for op in ops if op.record.kind == "skill")
    restored = {
        op.record.pk for op in ops if op.record.kind == "skill" and isinstance(op, Restore)
    }
    found = Skill.all_objects.in_bulk(ids)
    live = []
    for skill in (found[pk] for pk in ids if pk in found):
        was = stood.get(skill.pk)
        if was is not None:
            _check_unchanged(skill, was)
            if skill.pk in restored and was.deleted and spent(was):
                raise Refusal(
                    "This working copy has been committed, so there is nothing to put back."
                )
            if was.deleted and skill.status != was.status:
                raise Refusal(STATUS_KEPT)
        _check_status(skill, was)
        _check_text(ops, skill, was, stood)
        if skill.deleted:
            continue
        _check_values(skill)
        if skill.revises_id is not None:
            _check_copy(skill, was)
        live.append(skill)
    # A working copy comes back with its skill, without an operation of its own.
    live += Skill.objects.filter(revises__in=restored).exclude(pk__in=ids)
    _check_names(live, restored)
