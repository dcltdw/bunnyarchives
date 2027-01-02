"""A skill of the campaign's list (§6). What it may be is in characters.rules."""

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
