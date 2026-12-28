"""What a record's fields may hold, and how the change log keeps it.

Used by core.save. No exception raised here may quote a value.
"""

import datetime
import json
import uuid
from decimal import Decimal

from django.db import models
from django.utils import timezone

from core.records import RECORD_FIELDS, PartKind, Record

# The field types a record may use: those `save` can store and log without altering a value.
# A type of our own, even one built on these, is not on the list. To add one, give it a
# field in core_tests.EveryType, which reads each back and compares it with the log.
FIELD_TYPES = (
    models.CharField,
    models.EmailField,
    models.SlugField,
    models.URLField,
    models.TextField,
    models.IntegerField,  # money is in whole cents, so there is no decimal type
    models.BigIntegerField,
    models.SmallIntegerField,
    models.PositiveIntegerField,
    models.PositiveBigIntegerField,
    models.PositiveSmallIntegerField,
    models.BooleanField,
    models.UUIDField,
    models.DateField,
    models.DateTimeField,
    models.JSONField,
    models.ForeignKey,
    models.OneToOneField,
)


def to_log(field: models.Field, value):
    """`value`, as held in `field`, in a form that JSON can keep."""
    if value is None:
        return None
    if field.is_relation:
        field = field.target_field
    if isinstance(field, models.JSONField):
        return value
    if isinstance(field, models.DateTimeField):  # before DateField: it is one too
        return value.astimezone(datetime.UTC).isoformat()
    if isinstance(field, models.DateField):
        return value.isoformat()
    if isinstance(field, models.UUIDField):
        return str(value)
    if isinstance(field, models.BooleanField):
        return bool(value)
    if isinstance(field, models.IntegerField):
        return int(value)
    if isinstance(field, (models.CharField, models.TextField)):
        return str(value)
    raise TypeError(f"The change log can't hold a {type(field).__name__}.")


def from_log(field: models.Field, stored):
    """The opposite of `to_log`."""
    if stored is None:
        return None
    if field.is_relation:
        field = field.target_field
    if isinstance(field, models.JSONField):
        return stored
    return field.to_python(stored)


def _refusal(record_type, name):
    return ValueError(f"That is not a value {record_type.kind}.{name} can hold.")


def _cleaned(record_type, name, value):
    """`value` as it will be stored. One that would have to be altered is refused."""
    field = record_type._meta.get_field(name)
    refused = _refusal(record_type, name)
    target = field
    if field.is_relation:
        target = field.target_field
        if isinstance(value, models.Model):
            if not isinstance(value, field.related_model):
                raise refused
            value = value.pk
    if value is None:
        if not field.null:
            raise refused
        return None
    if isinstance(target, models.JSONField):
        try:
            text = json.dumps(value, cls=target.encoder, allow_nan=False)
            stored = json.loads(text, cls=target.decoder)
        except (TypeError, ValueError, RecursionError):
            raise refused from None
        if stored != value:  # such as a tuple, or a number used as a name
            raise refused
        return stored
    if isinstance(target, (models.CharField, models.TextField)):
        if not isinstance(value, str):
            raise refused
        try:
            value.encode()  # half of a character pair can't be stored
        except UnicodeError:
            raise refused from None
        if record_type.parts[name].kind is PartKind.CREDENTIAL:
            return value
        # A browser sends back "\r\n" line endings, which alone are not an edit.
        return value.replace("\r\n", "\n").replace("\r", "\n")
    # Django would make an ID out of a number, and a time out of a bare date.
    if isinstance(target, models.UUIDField) and not isinstance(value, (uuid.UUID, str)):
        raise refused
    if isinstance(target, models.DateTimeField) and not isinstance(value, (datetime.datetime, str)):
        raise refused
    try:
        cleaned = target.to_python(value)
    except Exception:  # Django's message quotes the value
        raise refused from None
    if isinstance(value, (float, Decimal)) and cleaned != value:
        raise refused
    if isinstance(target, models.DateTimeField):
        # A date alone, even as text, is read as a time with no time zone.
        if timezone.is_naive(cleaned):
            raise refused
        try:
            return cleaned.astimezone(datetime.UTC)
        except OverflowError:
            raise refused from None
    if isinstance(target, models.DateField) and isinstance(value, datetime.datetime):
        raise refused  # the time of day would be dropped
    return cleaned


def _check_allowed(record_type, name, value):
    """Refuse what the field itself forbids: too long, out of range, not one of its choices.

    Only for a value that is new or really changes, so a limit lowered later doesn't block
    other edits. Blank is left to forms.
    """
    field = record_type._meta.get_field(name)
    if value in field.empty_values:
        return
    target = field.target_field if field.is_relation else field
    try:
        for each in dict.fromkeys((field, target)):
            each.run_validators(value)
    except Exception:  # Django's message can quote the value
        raise _refusal(record_type, name) from None
    if field.choices and value not in [choice for choice, _ in field.flatchoices]:
        raise _refusal(record_type, name)
    # Django holds a CharField to its max_length, but not a TextField.
    if isinstance(value, str) and field.max_length and len(value) > field.max_length:
        raise _refusal(record_type, name)


def _empty_value(record_type, name):
    """What a part holds once it is purged: the field's default, or nothing. Never a guess."""
    if name == record_type.parent_field:
        raise ValueError(
            f"{record_type.kind}.{name} says what the record belongs to, so it can't be purged."
        )
    field = record_type._meta.get_field(name)
    refused = ValueError(
        f"{record_type.kind}.{name} has no empty value, so it can't be purged: give the "
        "field a default it can hold, or let it be null."
    )
    if field.has_default():
        value = field.get_default()
    elif field.null:
        value = None
    elif field.blank and isinstance(field, (models.CharField, models.TextField)):
        value = ""
    else:
        raise refused
    try:
        value = _cleaned(record_type, name, value)
        _check_allowed(record_type, name, value)
    except ValueError:
        raise refused from None
    return value


def _same(field, old, new):
    if isinstance(field, models.JSONField):  # where True and 1 are different things
        return json.dumps(old, sort_keys=True, cls=field.encoder) == json.dumps(
            new, sort_keys=True, cls=field.encoder
        )
    return old == new


def _check_type(record_type):
    """Refuse a record type that could change without the log knowing."""
    name = record_type.__name__
    fields = {
        f.name: f
        for f in (*record_type._meta.fields, *record_type._meta.many_to_many)
        if f.name not in RECORD_FIELDS
    }
    if wrong := sorted(set(fields) ^ set(record_type.parts)):
        raise ValueError(f"{name}.parts must list each field it adds, and no other: {wrong}")
    for field_name, model_field in fields.items():
        if model_field.many_to_many:
            raise ValueError(
                f"{name}.{field_name}: make a many-to-many link a record type of its own."
            )
        if type(model_field) not in FIELD_TYPES:
            raise ValueError(
                f"{name}.{field_name}: the change log doesn't support a "
                f"{type(model_field).__name__}. See core.values.FIELD_TYPES."
            )
        if (
            getattr(model_field, "auto_now", False)
            or getattr(model_field, "auto_now_add", False)
            or model_field.has_db_default()
        ):
            raise ValueError(
                f"{name}.{field_name}: Django or the database would fill this in behind the "
                "log's back, so don't use auto_now, auto_now_add or db_default."
            )
        if model_field.is_relation and model_field.remote_field.on_delete not in (
            models.PROTECT,
            models.RESTRICT,
            models.DO_NOTHING,
        ):
            raise ValueError(
                f"{name}.{field_name}: the database may not change a record by itself, "
                "so use on_delete=PROTECT."
            )
    if (link := record_type.parent_field) is not None:
        model_field = fields.get(link)
        if not (
            model_field is not None
            and model_field.is_relation
            and issubclass(model_field.related_model, Record)
        ):
            raise ValueError(f"{name}.parent_field must name its link to another record.")
