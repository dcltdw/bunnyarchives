"""An event: one weekend, or one day, of play. What it may be is in events.rules."""

from django.db import models

from core.records import Part, PartKind, Record
from core.status import status_field


class Event(Record):
    name = models.CharField(max_length=200)
    starts_at = models.DateTimeField("start")
    ends_at = models.DateTimeField("end")
    place = models.CharField(max_length=200, blank=True)
    description = models.TextField(max_length=2000, blank=True)  # short, and for players
    capacity = models.PositiveIntegerField(null=True, blank=True)  # of players. Null: no limit
    status = status_field()  # Draft: being planned. Working: published. Committed: closed out

    kind = "event"
    parts = {
        "name": Part(PartKind.CONTENT),
        "starts_at": Part(PartKind.CONTENT),
        "ends_at": Part(PartKind.CONTENT),
        "place": Part(PartKind.CONTENT),
        "description": Part(PartKind.CONTENT),
        "capacity": Part(PartKind.CONTENT),
        "status": Part(PartKind.STATE),
    }

    def event_id_for_log(self):
        return self.pk
