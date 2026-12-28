"""core's tables: the change log, the version of each part, and refused edits."""

import uuid

from django.db import models

from core.records import Guarded, Part, PartKind, Record


class Change(Guarded):
    """One line of the change log."""

    seq = models.BigAutoField(primary_key=True)  # the order they were written in
    id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    action_id = models.UUIDField(db_index=True)  # the same for everything from one save
    actor_id = models.UUIDField(null=True)  # None: the program itself
    root_mode = models.BooleanField()
    made_at = models.DateTimeField()
    received_at = models.DateTimeField()
    made_where = models.CharField(max_length=36)  # see core.place
    op = models.CharField(max_length=10)
    record_kind = models.CharField(max_length=40)
    record_id = models.UUIDField()
    part = models.CharField(max_length=100, blank=True)  # "": the record itself
    event_id = models.UUIDField(null=True)
    based_on = models.UUIDField(null=True)
    before = models.JSONField(null=True)  # always empty for a credential
    after = models.JSONField(null=True)
    medical = models.BooleanField()
    always_logged = models.BooleanField()
    superseded = models.BooleanField(default=False)

    class Meta:
        ordering = ["seq"]
        indexes = [models.Index(fields=["record_kind", "record_id"], name="change_record")]


class PartVersion(Guarded):
    """The last change to one part of one record. Its ID is the part's version."""

    record_kind = models.CharField(max_length=40)
    record_id = models.UUIDField()
    part = models.CharField(max_length=100)
    change_id = models.UUIDField()
    made_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["record_kind", "record_id", "part"], name="one_version_per_part"
            )
        ]


class AwaitingMerge(Record):
    """What someone entered and had refused, kept until they have dealt with it (§12).

    One for each part of each record that the refused action would have changed or filled in.
    Made by core.merge.save_or_keep. Never of a credential, which the log must not get.
    """

    owner_id = models.UUIDField()  # whose edit it was
    record_kind = models.CharField(max_length=40)
    record_id = models.UUIDField()
    part = models.CharField(max_length=100)
    based_on = models.UUIDField(null=True)  # the version the edit was made from
    submitted = models.JSONField(null=True)  # as the change log keeps values. None once purged
    refused_action_id = models.UUIDField()
    was_stale = models.BooleanField()  # whether this part is one that got the action refused
    settled = models.BooleanField(default=False)  # the owner has dealt with it

    kind = "awaiting_merge"
    parts = {
        "owner_id": Part(PartKind.STATE),
        "record_kind": Part(PartKind.STATE),
        "record_id": Part(PartKind.STATE),
        "part": Part(PartKind.STATE),
        "based_on": Part(PartKind.STATE),
        # It can be any part's value, so it is treated as both.
        "submitted": Part(PartKind.STATE, medical=True, contact=True),
        "refused_action_id": Part(PartKind.STATE),
        "was_stale": Part(PartKind.STATE),
        "settled": Part(PartKind.STATE),
    }
