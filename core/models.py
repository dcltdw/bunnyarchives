"""core's tables: the change log, the version of each part, refused edits, Roles and grants."""

import uuid

from django.conf import settings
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


class Role(Record):
    """A named set of tags (§15). Its rules are in core.roles."""

    name = models.CharField(max_length=100)
    tags = models.JSONField(default=list)  # tag names
    default_key = models.CharField(max_length=100, blank=True)  # which default Role it was

    kind = "role"
    parts = {
        "name": Part(PartKind.CONTENT),
        "tags": Part(PartKind.CONTENT),
        "default_key": Part(PartKind.CONTENT),
    }
    always_logged = True


class Grant(Record):
    """A Role or a single tag given to a person, and when it was taken away again.

    Who gave it and when are `created_by` and `created_at`. Its rules are in core.grants.
    """

    person = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, related_name="+")
    role = models.ForeignKey(Role, models.PROTECT, null=True, blank=True, related_name="+")
    tag = models.CharField(max_length=40, blank=True)  # "": it gives a Role
    removed_by = models.UUIDField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)

    kind = "grant"
    parts = {
        "person": Part(PartKind.CONTENT),
        "role": Part(PartKind.CONTENT),
        "tag": Part(PartKind.CONTENT),
        "removed_by": Part(PartKind.STATE),
        "removed_at": Part(PartKind.STATE),
    }
    always_logged = True
