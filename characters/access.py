"""Who may do what with skills and with characters (§6).

A character is its player's and staff's to see and change: to anyone else its pages are
answered as addresses with nothing at them are. Staff notes are for staff alone.

Players see the committed skills that aren't custom. A Draft is its owner's alone (§23). An
ordinary skill is changed by a CatalogEditor, and a custom one by a CustomSkillCreator: neither
by the other.
"""

from core.access import (
    AllOf,
    AnyOf,
    Because,
    InStatus,
    NeedsTags,
    Owner,
    Rule,
    SignedIn,
    declare,
)
from core.status import COMMITTED, DRAFT, WORKING


class _IsCustom(Rule):
    """The skill is a custom one, or, given False, isn't."""

    def __init__(self, custom):
        self.custom = custom

    def judge(self, viewer, record):
        if record is not None and record.custom is self.custom:
            return True, Because.KIND, f"it {'is' if self.custom else 'is not'} a custom skill"
        return False, Because.WRONG_KIND, ""

    def takes(self):
        return "a custom skill" if self.custom else "a skill that isn't custom"


class _OrNone(Rule):
    """`rule` of a skill. Of none at all, which an edit awaiting merge may be about, `without`."""

    def __init__(self, rule, without):
        self.rule, self.without = rule, without

    def tags(self):
        return self.rule.tags()

    def check(self):
        self.rule.check()
        self.without.check()

    def judge(self, viewer, record):
        return (self.without if record is None else self.rule).judge(viewer, record)

    def takes(self):
        return self.rule.takes()


EDITORS = AnyOf(
    AllOf(_IsCustom(False), NeedsTags("CatalogEditor")),
    AllOf(_IsCustom(True), NeedsTags("CustomSkillCreator")),
)
# Who sees what players don't: all but other people's Drafts.
STAFF = AnyOf(NeedsTags("Staff"), EDITORS, NeedsTags("Committer"))

STAFF_TAGS = AnyOf(*map(NeedsTags, ("Staff", "CatalogEditor", "CustomSkillCreator", "Committer")))

declare("skill.list", SignedIn(), "see the skills")
declare(
    "skill.read",
    _OrNone(
        AnyOf(
            AllOf(_IsCustom(False), InStatus(COMMITTED)),
            AllOf(InStatus(WORKING, COMMITTED), STAFF),
            AllOf(InStatus(DRAFT), Owner(), STAFF),
        ),
        without=STAFF_TAGS,  # so that staff are told there is nothing stored, as of an event
    ),
    "see this skill",
)
declare("skill.read_status", STAFF, "see a skill's status")
# Asked of a page before anything is looked up, so that one who changes no skill at all is
# answered the same of any address.
declare(
    "skill.change",
    AnyOf(NeedsTags("CatalogEditor"), NeedsTags("CustomSkillCreator")),
    "change the list of skills",
)
declare("skill.create", EDITORS, "add a skill")
declare("skill.add_list", NeedsTags("CatalogEditor"), "add a list of skills")
declare("skill.edit", EDITORS, "change this skill")
declare("skill.delete", EDITORS, "delete this skill")
declare("skill.commit", NeedsTags("Committer"), "commit a skill")
declare("skill.see_deleted", NeedsTags("DeletedContentReader"), "see deleted skills")
declare(
    "skill.put_back",
    AllOf(NeedsTags("DeletedContentReader"), EDITORS),
    "put back this skill",
)

# A character's owner is its player.
_THEIRS_OR_STAFF = AnyOf(Owner(), NeedsTags("Staff"))

declare("character.list", SignedIn(), "see your characters")
declare("character.list_all", NeedsTags("Staff"), "see everyone's characters")
declare("character.read", _THEIRS_OR_STAFF, "see this character")
declare("character.create", SignedIn(), "make a character")
declare("character.edit", _THEIRS_OR_STAFF, "change this character")
declare("character.delete", _THEIRS_OR_STAFF, "delete this character")
declare("character.submit", Owner(), "submit this character for approval")
declare("character.approve", NeedsTags("CharacterApprover"), "approve characters")
declare("character.change_locked", NeedsTags("Staff"), "change a locked skill")
declare("character.give_custom", NeedsTags("Staff", "CustomSkillCreator"), "give a custom skill")
declare("staff_notes.read", NeedsTags("Staff"), "see staff notes")
declare("staff_notes.edit", NeedsTags("Staff"), "change staff notes")
