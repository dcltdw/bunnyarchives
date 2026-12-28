"""Record types for core's tests only. See core/tests/apps.py."""

from django.db import models

from core.records import Part, PartKind, Record


class Note(Record):
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    status = models.CharField(max_length=20, default="new")
    allergy = models.TextField(blank=True)
    secret = models.CharField(max_length=200, blank=True)

    kind = "note"
    parts = {
        "title": Part(PartKind.CONTENT),
        "body": Part(PartKind.CONTENT),
        "status": Part(PartKind.STATE),
        "allergy": Part(PartKind.CONTENT, medical=True),
        "secret": Part(PartKind.CREDENTIAL),
    }


class Sample(Record):
    """One field of each kind the change log has to hold."""

    note = models.ForeignKey(Note, models.PROTECT, null=True, related_name="samples")
    count = models.IntegerField(default=0)  # such as an amount in cents
    flag = models.BooleanField(default=False)
    ref = models.UUIDField(null=True)
    day = models.DateField(null=True)
    moment = models.DateTimeField(null=True)
    data = models.JSONField(null=True)

    kind = "sample"
    parts = {
        name: Part(PartKind.STATE)
        for name in ("note", "count", "flag", "ref", "day", "moment", "data")
    }
