"""Record types for core's tests only. See core/tests/apps.py."""

from django.db import models

from core.records import Part, PartKind, Record
from core.status import status_field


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


class EveryType(Record):
    """One field of every type save supports, to read back and compare with the log."""

    a_char = models.CharField(max_length=20, blank=True)
    a_choice = models.CharField(
        max_length=6, choices=[("red", "Red"), ("blue", "Blue")], blank=True
    )
    an_email = models.EmailField(blank=True)
    a_slug = models.SlugField(blank=True)
    a_url = models.URLField(blank=True)
    a_text = models.TextField(max_length=40, blank=True)
    an_integer = models.IntegerField(default=0)
    a_big_integer = models.BigIntegerField(default=0)
    a_small_integer = models.SmallIntegerField(default=0)
    a_positive = models.PositiveIntegerField(default=0)
    a_positive_big = models.PositiveBigIntegerField(default=0)
    a_positive_small = models.PositiveSmallIntegerField(default=0)
    a_flag = models.BooleanField(default=False)
    a_uuid = models.UUIDField(null=True)
    a_date = models.DateField(null=True)
    a_moment = models.DateTimeField(null=True)
    some_json = models.JSONField(null=True)
    a_link = models.ForeignKey(Note, models.PROTECT, null=True, related_name="+")
    an_only_link = models.OneToOneField(Note, models.PROTECT, null=True, related_name="+")

    kind = "every_type"
    parts = {
        name: Part(PartKind.STATE)
        for name in (
            "a_char a_choice an_email a_slug a_url a_text an_integer a_big_integer "
            "a_small_integer a_positive a_positive_big a_positive_small a_flag a_uuid "
            "a_date a_moment some_json a_link an_only_link"
        ).split()
    }


# A parent, its child and its grandchild, for deleting and restoring.
class Folder(Record):
    name = models.CharField(max_length=100, blank=True)

    kind = "folder"
    parts = {"name": Part(PartKind.CONTENT)}


class Page(Record):
    folder = models.ForeignKey(Folder, models.PROTECT, null=True)
    title = models.CharField(max_length=100, blank=True)

    kind = "page"
    parts = {"folder": Part(PartKind.STATE), "title": Part(PartKind.CONTENT)}
    parent_field = "folder"


class Line(Record):
    page = models.ForeignKey(Page, models.PROTECT, null=True)

    kind = "line"
    parts = {"page": Part(PartKind.STATE)}
    parent_field = "page"


class Story(Record):
    """Written content with a Status (§23)."""

    title = models.CharField(max_length=100, blank=True)
    status = status_field()

    kind = "story"
    parts = {"title": Part(PartKind.CONTENT), "status": Part(PartKind.STATE)}
