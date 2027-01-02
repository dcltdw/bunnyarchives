"""Records: what `core.save.save` writes, and nothing else may.

A record type says what it is made of in `parts`, one entry for every field it adds. The
ways Django offers to write one, its change log lines or its versions raise UseSave unless
`save` is writing. Raw SQL gets past that; in tests, core.testing watches for it.
"""

import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum, auto
from functools import wraps
from typing import ClassVar

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.models.signals import class_prepared, pre_delete


class UseSave(Exception):
    """Someone tried to write a record some other way than core.save.save."""


# The thread that is writing. A thread started from there may get a copy of this value,
# which is why it holds the thread's own number rather than "yes".
_writer = ContextVar("bunnyarchives_writer", default=None)


@contextmanager
def writing():
    """For core.save, core.root_log and core.tidy only, and only around their own writes."""
    token = _writer.set(threading.get_ident())
    try:
        yield
    finally:
        _writer.reset(token)


def is_writing() -> bool:
    return _writer.get() == threading.get_ident()


def _check_writing(**kwargs):
    if not is_writing():
        raise UseSave("Records and the change log are written only by core.save.save.")


def _guarded(name):
    """QuerySet's method `name`, refused outside save."""
    original = getattr(models.QuerySet, name)

    @wraps(original)  # also copies the marks Django puts on it, such as queryset_only
    def method(self, *args, **kwargs):
        _check_writing()
        return original(self, *args, **kwargs)

    return method


class GuardedQuerySet(models.QuerySet):
    bulk_create = _guarded("bulk_create")
    bulk_update = _guarded("bulk_update")
    update = _guarded("update")
    delete = _guarded("delete")
    _insert = _guarded("_insert")  # what saving one object comes down to
    _update = _guarded("_update")
    _raw_delete = _guarded("_raw_delete")


GuardedManager = models.Manager.from_queryset(GuardedQuerySet, "GuardedManager")


class Guarded(models.Model):
    """A table only save writes."""

    objects = GuardedManager()

    class Meta:
        abstract = True
        # What Django itself uses behind the scenes, and as guarded as `objects`.
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        _check_writing()
        super().save(*args, **kwargs)

    save.alters_data = True

    def delete(self, *args, **kwargs):
        _check_writing()
        return super().delete(*args, **kwargs)

    delete.alters_data = True


def _guard_deletes(sender, **kwargs):
    # A cascade, or Django's own delete called directly, skips the method above and writes
    # without asking a query set. This signal still reaches us.
    if issubclass(sender, Guarded):
        pre_delete.connect(_check_writing, sender=sender)


class_prepared.connect(_guard_deletes)


class PartKind(Enum):
    CONTENT = auto()  # written content: the first edit in wins
    STATE = auto()  # a status or a signal: the last one made wins
    CREDENTIAL = auto()  # like STATE, and its value never goes in a log


@dataclass(frozen=True)
class Part:
    kind: PartKind
    medical: bool = False
    # How to reach someone, which all staff may read of a person. Emergency contacts must
    # also be medical=True, or all staff would see them.
    contact: bool = False
    # Read by fewer than may read the root log, whose lines are never deleted: it names such a
    # part without its values. Who may read one is still for the record's rules to say.
    confidential: bool = False

    @property
    def named_only_in_root_log(self) -> bool:
        return self.medical or self.contact or self.confidential or self.kind is PartKind.CREDENTIAL


class LiveManager(GuardedManager):
    """Leaves out records that are marked deleted."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted=False)


class Record(Guarded):
    """The base of every record type."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # save() fills these two in.
    created_at = models.DateTimeField(editable=False)
    created_by = models.UUIDField(null=True, editable=False)
    deleted = models.BooleanField(default=False, editable=False)
    deleted_by_parent = models.BooleanField(default=False, editable=False)

    kind: ClassVar[str]  # its name in the log, e.g. "role". Never changes
    parts: ClassVar[dict[str, Part]]  # field name -> Part
    # Its link to the record it is part of, if any: deleting that one deletes this one too.
    parent_field: ClassVar[str | None] = None
    always_logged: ClassVar[bool] = False
    # The same for some of what happens to a record: "delete", "restore" or "purge".
    always_logged_ops: ClassVar[frozenset[str]] = frozenset()
    # For a record that fewer may read than may read the root log, whose lines are never
    # deleted: False keeps every value and deleted mark of it out of that log, and, for the
    # second, the name of every part too, where a name alone would tell one record of the
    # kind from another. See core.root_log.
    values_in_root_log: ClassVar[bool] = True
    part_names_in_root_log: ClassVar[bool] = True

    objects = LiveManager()
    all_objects = GuardedManager()

    class Meta:
        abstract = True
        # What Django itself uses to follow a link to a record must see deleted ones too.
        base_manager_name = "all_objects"

    def __str__(self):
        # Never a name or an email: this ends up in error messages and logs.
        return f"{self.kind} {self.pk}"

    @classmethod
    def root_log_hides(cls, part: Part | None) -> bool:
        """Whether the root log holds no value of this part. None: of the record itself."""
        if not (cls.values_in_root_log and cls.part_names_in_root_log):
            return True
        return part is not None and part.named_only_in_root_log

    def always_logs_part(self, op: str, part: str, by: uuid.UUID | None) -> bool:
        """Whether the change log line for this part is always logged, whatever P12 says.

        That is for a line kept though the rest of the same action need not be: see also
        always_logged and always_logged_ops. The record holds what the change leaves. `by`
        is who made it; None: the program.
        """
        return False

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
    "sessions.Session": "who is signed in just now, which is nothing to audit or sync",
    "core.Change": "the change log itself",
    "core.PartVersion": "the last change to each part, which outlasts its change log line",
    "core.RootLogEntry": "the root log, written only by save and core.root_log",
    "people.FailedSignIn": "a count for the lock on signing in: nothing to audit or sync",
    "people.UsedCode": "so a code works only once, for a minute or so: nothing to audit or sync",
    "people.SecretLink": "a link sent by email, kept for days, as a hash of its secret",
    "people.Asked": "a count for the limits on asking for email: nothing to audit or sync",
    "first_run.WrongSetupCode": "a count for the lock on the setup code: nothing to audit or sync",
    "operations.Removal": "the removal list, written only as save makes a removal it lists",
    "mail.Email": "the email queue: kept 30 days, and some hold a secret link, which no log may",
    "files.StoredFile": "an uploaded file; the record that names it is one",
    "files.FileBytes": "an uploaded file's bytes, never changed",
}
