"""The campaign's skills, and characters' sheets (§6).

What a skill may be is in characters.rules, and what a sheet may be in characters.sheet_rules.
"""

from django.conf import settings
from django.db import models

from core.records import Part, PartKind, Record
from core.status import status_field


class Skill(Record):
    """A catalog entry. Character sheets point at it by its ID, which never changes.

    A committed one is revised in a working copy: a second Skill whose `revises` names it,
    and which committing writes back onto it (§23).
    """

    name = models.CharField(max_length=100)
    description = models.TextField(max_length=2000, blank=True)
    needs_prep = models.BooleanField("needs preparation", default=False)
    custom = models.BooleanField(default=False)  # only staff give it. Never changes
    owner_id = models.UUIDField(null=True)  # of a Draft: who alone sees it
    status = status_field()
    revises = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Of a working copy: the versions its skill's text had when the copy was made.
    made_from = models.JSONField(null=True, blank=True)

    kind = "skill"
    parent_field = "revises"  # deleting a skill deletes its working copy with it
    parts = {
        "name": Part(PartKind.CONTENT),
        "description": Part(PartKind.CONTENT),
        "needs_prep": Part(PartKind.CONTENT),
        "custom": Part(PartKind.STATE),
        "owner_id": Part(PartKind.STATE),
        "status": Part(PartKind.STATE),
        "revises": Part(PartKind.STATE),
        "made_from": Part(PartKind.STATE),
    }


class Character(Record):
    """A character's sheet (§6). What it may be is in characters.sheet_rules.

    Its staff notes are a record of their own (StaffNotes), so that nothing that shows,
    prints or compares a sheet can give them away.
    """

    NOT_SUBMITTED, AWAITING = "not_submitted", "awaiting"
    CHANGES_REQUESTED, APPROVED = "changes_requested", "approved"
    APPROVALS = {
        NOT_SUBMITTED: "Not submitted",
        AWAITING: "Awaiting approval",
        CHANGES_REQUESTED: "Changes requested",
        APPROVED: "Approved",
    }
    SPECULATIVE, ACTIVE, RETIRED = "speculative", "active", "retired"
    STANDINGS = {SPECULATIVE: "Speculative", ACTIVE: "Active", RETIRED: "Retired"}

    # Whose it is: their account's name is the player's name on the sheet.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+",
        verbose_name="player",
    )
    npc = models.BooleanField("NPC", default=False)  # never changes
    name = models.CharField(max_length=200)
    pronouns = models.CharField(max_length=100, blank=True)
    background = models.TextField(max_length=20_000, blank=True)
    long_term_goals = models.TextField("long-term goals", max_length=5000, blank=True)
    short_term_goals = models.TextField("short-term goals", max_length=5000, blank=True)
    notes = models.TextField("open notes", max_length=20_000, blank=True)
    approval = models.CharField(max_length=20, choices=APPROVALS, default=NOT_SUBMITTED)
    approved_at = models.DateTimeField(null=True, blank=True)
    # The IDs of the HeldSkills it had when it was approved, which approval locked. They are
    # written down because times can't say it: a clock that was wrong would get it wrong.
    approved_skills = models.JSONField("skills held at approval", default=list, blank=True)
    changes_wanted = models.TextField("changes wanted", max_length=2000, blank=True)
    standing = models.CharField(max_length=11, choices=STANDINGS, default=SPECULATIVE)
    retired_by_staff = models.BooleanField(default=False)

    kind = "character"
    parent_field = "owner"  # deleting a person's account deletes their characters with it
    parts = {
        "owner": Part(PartKind.STATE),
        "npc": Part(PartKind.STATE),
        "name": Part(PartKind.CONTENT),
        "pronouns": Part(PartKind.CONTENT),
        "background": Part(PartKind.CONTENT),
        "long_term_goals": Part(PartKind.CONTENT),
        "short_term_goals": Part(PartKind.CONTENT),
        "notes": Part(PartKind.CONTENT),
        "approval": Part(PartKind.STATE),
        "approved_at": Part(PartKind.STATE),
        "approved_skills": Part(PartKind.STATE),
        "changes_wanted": Part(PartKind.STATE),
        "standing": Part(PartKind.STATE),
        "retired_by_staff": Part(PartKind.STATE),
    }

    # A sheet is its player's and staff's, and an NPC is staff's alone, but the root log may
    # be any player's to read. Naming no part keeps a change of owner, which only an NPC has,
    # from reading unlike any other change.
    values_in_root_log = False
    part_names_in_root_log = False


class StaffNotes(Record):
    """What staff have written about a character, which its player never sees or learns of.

    Every character has one, from when it is made, empty or not.
    """

    character = models.ForeignKey(Character, on_delete=models.PROTECT, related_name="+")
    text = models.TextField(max_length=20_000, blank=True)

    kind = "staff_notes"
    parent_field = "character"
    values_in_root_log = False  # as the character's
    # Confidential, both: the root log may be a player's to read, so it holds neither the text
    # nor a value naming the character. Lines written together can still pair the two.
    parts = {
        "character": Part(PartKind.STATE, confidential=True),
        "text": Part(PartKind.CONTENT, confidential=True),
    }

    class Meta(Record.Meta):
        verbose_name = "staff notes"
        verbose_name_plural = "staff notes"
        constraints = [
            models.UniqueConstraint(fields=["character"], name="one_staff_notes_per_character")
        ]


class HeldSkill(Record):
    """One skill on a character's sheet. When it was picked is `created_at`.

    It is never altered: changing a skill takes one off and adds another, in one save.
    """

    character = models.ForeignKey(Character, on_delete=models.PROTECT, related_name="+")
    skill = models.ForeignKey(Skill, on_delete=models.PROTECT, related_name="+")

    kind = "held_skill"
    parent_field = "character"
    parts = {"character": Part(PartKind.STATE), "skill": Part(PartKind.STATE)}

    values_in_root_log = False  # as the character's
