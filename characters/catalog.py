"""The skill list: what is in use, and the steps that change it.

Who may take a step is for the page to ask. What a skill may be is in characters.rules, and
holds however it is saved.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.functions import Lower

from characters.models import Skill
from characters.rules import LONGEST_NAME, TEXT
from core.editing import changed_since_asked
from core.names import check_name, folded
from core.save import Actor, Create, Delete, Refusal, Saved, Update, save, versions
from core.status import COMMITTED, WORKING

# What the question before deleting shows: its status too, which says who loses it.
ASKED_TO_DELETE = (*TEXT, "status")
ORIGINAL_DELETED = "The skill this is a working copy of has been deleted."
DELETED = "This skill has been deleted."
CHANGED = (
    "The skill has changed since this working copy was made, so committing it would undo "
    "that. Delete this working copy and revise the skill again."
)
MOST_AT_ONCE = 200  # names in a list: more would hold the write lock too long


class Changed(Refusal):
    """What was asked about has changed since, so ask again. `skills` are those that have."""

    def __init__(self, skills):
        super().__init__("This has changed since you were asked.")
        self.skills = skills


def pickable() -> QuerySet[Skill]:
    """The skills a player may pick: committed, not custom, and not a working copy."""
    return _in_use(custom=False)


def grantable_custom() -> QuerySet[Skill]:
    """The custom skills staff may give: committed, and not a working copy."""
    return _in_use(custom=True)


def _in_use(*, custom) -> QuerySet[Skill]:
    skills = Skill.objects.filter(status=COMMITTED, custom=custom, revises=None)
    return skills.order_by(Lower("name"), "pk")


def working_copy(skill) -> Skill | None:
    return Skill.objects.filter(revises=skill.pk).first()


def add_many(text: str, by: Actor) -> Saved:
    """Add a Working skill for each line of `text`, or, if any line is wrong, none.

    Raises Refusal, which says which lines.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    names = [(number, line.strip()) for number, line in enumerate(lines, 1) if line.strip()]
    if not names:
        raise Refusal("Nothing was added. Type at least one name, one on each line.")
    if len(names) > MOST_AT_ONCE:
        raise Refusal(
            f"Nothing was added. Add at most {MOST_AT_ONCE} names at once: this list has "
            f"{len(names)}."
        )
    # Takes the write lock as it starts, so the names looked at still hold at the save.
    with transaction.atomic():
        if problems := _problems(names):
            raise Refusal(" ".join(["Nothing was added.", *problems]))
        skills = (
            Skill(name=name, status=WORKING, owner_id=by.person_id) for _, name in names
        )
        return save(*map(Create, skills), by=by)


def _problems(names) -> list[str]:
    """What is wrong with a list of (line number, name), in words that name the lines."""
    taken = {folded(name) for name in Skill.objects.values_list("name", flat=True)}
    wrong, same = {}, {}  # what is wrong -> its lines; a name, folded -> its lines
    for number, name in names:
        same.setdefault(folded(name), []).append(number)
        if len(name) > LONGEST_NAME:
            wrong.setdefault(f"More than {LONGEST_NAME} characters", []).append(number)
            continue
        try:
            check_name(name)
        except ValidationError as error:
            wrong.setdefault(error.messages[0].rstrip("."), []).append(number)
            continue
        if folded(name) in taken:
            wrong.setdefault("Already a skill's name", []).append(number)
    told = [f"{what}: {_lines(numbers)}." for what, numbers in wrong.items()]
    told += [
        f"{_lines(numbers).capitalize()} have the same name."
        for numbers in same.values()
        if len(numbers) > 1
    ]
    return told


def _lines(numbers) -> str:
    """ "line 2", "lines 2 and 5" or "lines 1, 3 and 5"."""
    if len(numbers) == 1:
        return f"line {numbers[0]}"
    return f"lines {', '.join(map(str, numbers[:-1]))} and {numbers[-1]}"


def _text_versions(skill) -> dict:
    """The versions of a skill's text, as a working copy keeps them."""
    found = versions(skill)
    return {part: str(found[part]) for part in TEXT}


def revise(skill: Skill, by: Actor) -> Skill:
    """A Working copy of a committed skill, which stays in use until the copy replaces it.

    If there is one already, that one: two people pressing the same button is not a mistake.
    """
    with transaction.atomic():
        original = Skill.all_objects.get(pk=skill.pk)
        if original.deleted:
            raise Refusal(DELETED)
        if original.revises_id is not None or original.status != COMMITTED:
            raise Refusal(
                "Only a committed skill is revised. One that isn't committed yet is changed "
                "directly."
            )
        if copy := working_copy(original):
            return copy
        copy = Skill(
            **{part: getattr(original, part) for part in TEXT},
            custom=original.custom,
            owner_id=by.person_id,
            status=WORKING,
            revises=original,
            made_from=_text_versions(original),
        )
        save(Create(copy), by=by)
        return copy


def commit(skills, by: Actor, *, seen: str | None = None) -> Saved:
    """Commit all of these, as one action, or none.

    A working copy's text is written onto its skill, which keeps its ID, and the copy is
    deleted. One that is committed already is left as it is. Raises Refusal.

    `seen` is what core.editing.asked_about made of the TEXT of each, if someone was asked:
    nothing is committed if one has changed since (Changed), or if it can't be read
    (core.editing.Unreadable).
    """
    with transaction.atomic():
        ops, todo = [], []
        for pk in dict.fromkeys(skill.pk for skill in skills):
            skill = Skill.all_objects.get(pk=pk)
            if mine := _commit_ops(skill):
                ops += mine
                todo.append(skill)
        if seen is not None:
            _check_seen(seen, todo, TEXT)
        return save(*ops, by=by)


def delete(skill: Skill, by: Actor, *, seen: str) -> Saved:
    """Delete `skill`, if its ASKED_TO_DELETE parts are still as the question showed them.

    Raises Refusal, Changed among them, or core.editing.Unreadable.
    """
    with transaction.atomic():
        stored = Skill.all_objects.get(pk=skill.pk)
        if stored.deleted:
            raise Refusal(DELETED)
        _check_seen(seen, [stored], ASKED_TO_DELETE)
        return save(Delete(stored), by=by)


def _check_seen(seen, skills, parts):
    if changed := changed_since_asked(seen, [(skill, parts) for skill in skills]):
        raise Changed(changed)


def _commit_ops(skill) -> list:
    if skill.revises_id is None:
        if skill.deleted:
            raise Refusal(DELETED)
        if skill.status == COMMITTED:
            return []
        return [Update(skill, {"status": COMMITTED})]  # which the rules refuse of a Draft
    if skill.status == COMMITTED:  # only a spent copy is
        return []
    original = Skill.all_objects.get(pk=skill.revises_id)
    if original.deleted:
        raise Refusal(ORIGINAL_DELETED)
    if skill.deleted:
        raise Refusal(DELETED)
    if skill.made_from != _text_versions(original):
        raise Refusal(CHANGED)
    now = versions(original)
    return [
        Update(
            original,
            {part: getattr(skill, part) for part in TEXT},
            based_on={part: now[part] for part in TEXT},
        ),
        Update(skill, {"status": COMMITTED}),
        Delete(skill),
    ]
