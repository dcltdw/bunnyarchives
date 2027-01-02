"""Who may do what with skills and with characters (§6).

A PC is its player's and staff's to see and change. An NPC is staff's alone: its owner's only
while they hold Staff. To anyone else a character's pages are answered as addresses with
nothing at them are. Staff notes are for staff alone.

A PC's player makes it active, and retires it, as a CharacterApprover may too. Who brings it
back goes by who retired it. An NPC's standing and owner are any staff's to change.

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


class _Player(Owner):
    """The viewer is a PC's player. An NPC has none: its owner sees it only as staff."""

    def judge(self, viewer, record):
        if record is not None and record.npc:
            return False, Because.WRONG_KIND, ""
        return super().judge(viewer, record)

    def takes(self):
        return "being its player"


class _IsNpc(Rule):
    """The character is an NPC, or, given False, a PC. Of no character at all, neither."""

    def __init__(self, npc):
        self.npc = npc

    def judge(self, viewer, record):
        if record is not None and record.npc is self.npc:
            return True, Because.KIND, f"it is {'an NPC' if self.npc else 'a PC'}"
        return False, Because.WRONG_KIND, ""

    def takes(self):
        return "an NPC" if self.npc else "a PC"


class _RetiredByStaff(Rule):
    """A CharacterApprover retired the character, or, given False, nobody but its player did."""

    def __init__(self, by_staff):
        self.by_staff = by_staff

    def judge(self, viewer, record):
        if record is not None and record.retired_by_staff is self.by_staff:
            who = "a character approver" if self.by_staff else "nobody but its player"
            return True, Because.KIND, f"{who} retired it"
        return False, Because.WRONG_KIND, ""

    def takes(self):
        return "one that a character approver retired" if self.by_staff else "one that wasn't"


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

# A PC's owner is its player. An NPC's may be someone who has since stopped being staff, who
# then sees it no more than anyone else does.
_PC, _NPC = _IsNpc(False), _IsNpc(True)
_THEIRS_OR_STAFF = AnyOf(_Player(), NeedsTags("Staff"))
_STAFF_NPC = AllOf(_NPC, NeedsTags("Staff"))
_APPROVER = NeedsTags("CharacterApprover")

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
declare(
    "character.activate",
    AnyOf(_Player(), _STAFF_NPC),
    "make this character active",
)
declare(
    "character.retire",
    AnyOf(_Player(), AllOf(_PC, _APPROVER), _STAFF_NPC),
    "retire this character",
)
declare(
    "character.bring_back",
    AnyOf(
        AllOf(_Player(), _RetiredByStaff(False)),
        AllOf(_PC, _RetiredByStaff(True), _APPROVER),
        _STAFF_NPC,
    ),
    "bring back this character",
)
declare("character.set_standing", _STAFF_NPC, "choose an NPC's standing")
declare("character.hand_over", _STAFF_NPC, "hand an NPC to someone else")
declare("character.list_npcs", NeedsTags("Staff"), "see the NPCs")
declare("character.create_npc", NeedsTags("Staff"), "make an NPC")
declare("staff_notes.read", NeedsTags("Staff"), "see staff notes")
declare("staff_notes.edit", NeedsTags("Staff"), "change staff notes")
