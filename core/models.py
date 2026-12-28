"""The change log, and the version of each part of each record."""

import uuid

from django.db import models

from core.records import Guarded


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
