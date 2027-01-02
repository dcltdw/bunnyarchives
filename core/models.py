"""core's tables: the change log, the root log, the version of each part, refused edits, Roles,
grants, policies, server settings and the logo.
"""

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
    # Written while audit logging was off (P12), so core.tidy may clear it before its time.
    while_logging_off = models.BooleanField(default=False)

    class Meta:
        ordering = ["seq"]
        indexes = [models.Index(fields=["record_kind", "record_id"], name="change_record")]


class RootLogEntry(Guarded):
    """One line of the root log: what someone did in root mode, or their going in or out of it.

    The database refuses to change or delete a line (migration 0004), and nothing clears old
    ones. So it holds no value of a medical, contact or confidential part, nor of a record
    whose kind says it may not: see core.root_log. A migration that remakes this table would drop
    the triggers that refuse, and has to make them again.
    """

    seq = models.BigAutoField(primary_key=True)  # the order they were written in
    id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    at = models.DateTimeField()  # this machine's clock as it was written, whatever made_at said
    # When and where it was done, which a change made elsewhere or dated back has of its own.
    made_at = models.DateTimeField()
    made_where = models.CharField(max_length=36)  # see core.place
    actor_id = models.UUIDField()  # who was in root mode, whoever the change says saved it
    # For a change, whom its line in the change log names. None: the program itself. It is
    # here because that line is cleared once it is old enough, and this one never is.
    change_actor_id = models.UUIDField(null=True)
    what = models.CharField(max_length=10)  # "entered", "left" or "change"
    # The rest are filled in only for a change, and then as its line in the change log has them.
    change_id = models.UUIDField(null=True)
    action_id = models.UUIDField(null=True)
    op = models.CharField(max_length=10, blank=True)
    record_kind = models.CharField(max_length=40, blank=True)
    record_id = models.UUIDField(null=True)
    part = models.CharField(max_length=100, blank=True)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    superseded = models.BooleanField(default=False)  # it arrived late and changed nothing

    class Meta:
        ordering = ["seq"]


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


class PolicyValue(Record):
    """A policy whose value has been changed (§22). Its rules are in core.policies.

    A policy with no row has its default, which is in the code.
    """

    AUDIT_LOGGING = "audit-logging"  # P12's key, which core.save reads as well

    key = models.CharField(max_length=40)
    value = models.JSONField()

    kind = "policy_value"
    parts = {"key": Part(PartKind.CONTENT), "value": Part(PartKind.CONTENT)}
    always_logged = True

    class Meta(Record.Meta):
        constraints = [models.UniqueConstraint(fields=["key"], name="one_value_per_policy")]


class OpsParameter(Record):
    """A server setting that has been changed (§22). Its rules are in core.ops.

    Never a secret: it is stored here and in the change log as it is.
    """

    name = models.CharField(max_length=40)
    value = models.CharField(max_length=200)

    kind = "ops_parameter"
    parts = {"name": Part(PartKind.CONTENT), "value": Part(PartKind.CONTENT)}

    class Meta(Record.Meta):
        constraints = [models.UniqueConstraint(fields=["name"], name="one_row_per_setting")]


class SiteLogo(Record):
    """The logo uploaded in place of the default one (§22). Its rules are in core.logo.

    There is never more than one.
    """

    picture = models.TextField(blank=True)  # a WebP in base64. "": the default logo is used

    kind = "site_logo"
    # So that no log holds it, and the last upload wins: pictures can't be merged.
    parts = {"picture": Part(PartKind.CREDENTIAL)}

    class Meta(Record.Meta):
        verbose_name = "site logo"
