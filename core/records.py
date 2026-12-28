"""Records: what `core.save.save` writes.

A record type says what it is made of in `parts`, one entry for every field it adds.
"""

import uuid
from dataclasses import dataclass
from enum import Enum, auto
from typing import ClassVar

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import models


class PartKind(Enum):
    CONTENT = auto()  # written content: the first edit in wins
    STATE = auto()  # a status or a signal: the last one made wins
    CREDENTIAL = auto()  # like STATE, and its value never goes in a log


@dataclass(frozen=True)
class Part:
    kind: PartKind
    medical: bool = False
    contact: bool = False


class LiveManager(models.Manager):
    """Leaves out records that are marked deleted."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted=False)


class Record(models.Model):
    """The base of every record type."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # save() fills these two in.
    created_at = models.DateTimeField(editable=False)
    created_by = models.UUIDField(null=True, editable=False)
    deleted = models.BooleanField(default=False, editable=False)
    deleted_by_parent = models.BooleanField(default=False, editable=False)

    kind: ClassVar[str]  # its name in the log, e.g. "role". Never changes
    parts: ClassVar[dict[str, Part]]  # field name -> Part
    parent_field: ClassVar[str | None] = None
    always_logged: ClassVar[bool] = False

    objects = LiveManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True
        # What Django itself uses to follow a link to a record must see deleted ones too.
        base_manager_name = "all_objects"

    def event_id_for_log(self) -> uuid.UUID | None:
        """The event this record belongs to. None unless a type says otherwise."""
        return None


# The fields every record has. save() looks after them, so they are not parts.
RECORD_FIELDS = frozenset({"id", "created_at", "created_by", "deleted", "deleted_by_parent"})


def all_kinds() -> dict[str, type[Record]]:
    """Every record type, by the name it has in the log."""
    kinds = {}
    for model in apps.get_models():
        if issubclass(model, Record) and not model._meta.proxy:
            if kinds.setdefault(model.kind, model) is not model:
                raise ImproperlyConfigured(f"Two record types are called {model.kind!r}.")
    return kinds


# Every table that is not a record type, and why it doesn't need to be.
NOT_RECORDS = {
    "contenttypes.ContentType": "Django's own list of model names, rebuilt by migrate",
    "auth.Permission": "Django's own, not used: our permissions come from tags",
    "auth.Group": "Django's own, not used: we have Roles",
    "auth.User": "Django's own, not used: people.Person replaces it in the accounts task",
    "sessions.Session": "who is signed in just now, which is nothing to audit or sync",
    "core.Change": "the change log itself",
    "core.PartVersion": "worked out from the change log: the last change to each part",
}
