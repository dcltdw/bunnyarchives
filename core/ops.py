"""Server settings: the OpsParameters table (§22).

Settings of the running site that are not secret, and are not policies. Passwords and keys
never go here: the table and the change log hold what is typed as it is. Each has its default
in the code, and a row (core.models.OpsParameter) only once it has been changed. The rules
hold however a setting is saved.

Who may change them is for the page to ask (ops.edit): `change` doesn't.
"""

import datetime
import functools
import logging
import uuid
import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, transaction
from django.utils.functional import SimpleLazyObject

from bunnyarchives.keys import BadKey, MissingKey
from core import logo
from core.merge import Refused, save_or_keep
from core.models import OpsParameter
from core.names import check_name
from core.save import (
    Actor,
    Create,
    Delete,
    Refusal,
    Saved,
    Update,
    after_save,
    save,
    value_and_version,
    versions,
)

logger = logging.getLogger(__name__)

# Entries in the system's list that aren't places or zones anyone should choose.
_NOT_ZONES = {"Factory", "localtime", "posixrules"}

# The ready-made sets of colours: what is stored, and what it is called. Each is drawn by
# static/site.css, which a test holds to this list.
COLOUR_SETS: dict[str, str] = {"plain": "Plain", "library": "Library"}


@functools.cache
def time_zones() -> frozenset[str]:
    """The names of the time zones this machine knows, and UTC, which needs no knowing.

    The rest come from the machine's time zone data, which whoever hosts the site provides.
    """
    return frozenset(zoneinfo.available_timezones()) - _NOT_ZONES | {"UTC"}


def _check_site_name(value):
    if not isinstance(value, str) or not value.strip():
        raise Refusal("The site needs a name.")
    if value != value.strip():
        raise Refusal("The site's name can't start or end with a space.")
    if len(value) > 60:
        raise Refusal("The site's name is too long: 60 characters at most.")
    try:
        check_name(value)
    except ValidationError as error:
        raise Refusal(error.messages[0]) from None


def _check_time_zone(value):
    # Asked of the list, not by loading it: some machines load a name in the wrong capitals.
    if not isinstance(value, str) or value not in time_zones():
        raise Refusal("That isn't a time zone this server knows. Choose one from the list.")


def _check_colours(value):
    if not isinstance(value, str) or value not in COLOUR_SETS:
        raise Refusal("Choose one of the sets of colours on the list.")


def _check_email_address(value):
    """Plain letters only, as SES takes no others, and nothing that would end the address."""
    if value == "":  # none is set, so nothing is sent
        return
    wrong = "That isn't an email address. Write one such as post@example.org."
    if not isinstance(value, str) or not value.isascii() or len(value) > 200:
        raise Refusal(wrong)
    if any(character in value for character in ' <>(),;:"\\'):
        raise Refusal(wrong)
    try:
        validate_email(value)
    except ValidationError:
        raise Refusal(wrong) from None


def _check_email_name(value):
    if value == "":  # the site's name is used
        return
    if not isinstance(value, str) or value != value.strip():
        raise Refusal("The name can't start or end with a space.")
    if len(value) > 60:
        raise Refusal("The name is too long: 60 characters at most.")
    try:
        check_name(value)
    except ValidationError as error:
        raise Refusal(error.messages[0]) from None


@dataclass(frozen=True)
class Setting:
    label: str
    default: str
    check: Callable[[str], None]  # raises Refusal, saying why


SETTINGS: dict[str, Setting] = {
    "site-name": Setting("Site name", "bunnyarchives", _check_site_name),
    "time-zone": Setting("Time zone", "UTC", _check_time_zone),
    "colours": Setting("Colours", "plain", _check_colours),
    "email-address": Setting("Address emails come from", "", _check_email_address),
    "email-name": Setting("Name emails come from", "", _check_email_name),
}


def _row(name):
    return OpsParameter.objects.filter(name=name).first()


def get(name: str) -> str:
    """A setting's value now."""
    setting = SETTINGS[name]
    row = _row(name)
    return setting.default if row is None else row.value


def name_of(record_id) -> str | None:
    """Which setting an OpsParameter record is for, or None if there is no such record."""
    return OpsParameter.all_objects.filter(pk=record_id).values_list("name", flat=True).first()


def stored(name: str) -> tuple[str, uuid.UUID | None]:
    """A setting's value now and its version, which is None while it has never been changed.

    The two belong together, and reading them doesn't take the write lock.
    """
    found = value_and_version(OpsParameter.objects.filter(name=name), "value")
    return (SETTINGS[name].default, None) if found is None else found


def _operations(name, value, based_on):
    """What saving `value` takes, going by what is stored. Empty if it is that already."""
    row = _row(name)
    if row is None:
        if value == SETTINGS[name].default:
            return ()
        return (Create(OpsParameter(name=name, value=value)),)
    return (Update(row, {"value": value}, {"value": based_on(row)}),)


def change(name: str, value: str, by: Actor) -> Saved:
    """Set a server setting. Raises Refusal, saying why, for a value it may not have."""
    SETTINGS[name].check(value)
    with transaction.atomic():
        return save(*_operations(name, value, lambda row: versions(row)["value"]), by=by)


def change_from(name: str, value: str, seen: uuid.UUID | None, by: Actor) -> Saved | Refused:
    """As `change`, for someone who made their edit from the version `seen`.

    If it has been changed since, nothing is done, and what they entered is kept as
    Awaiting Merge (§12).
    """
    SETTINGS[name].check(value)
    with transaction.atomic():
        return save_or_keep(*_operations(name, value, lambda row: seen), by=by)


def _to_draw_with(name: str) -> str:
    """A setting, for drawing a page. Its default if the database can't be read.

    Every page is drawn with these, so without this a page that needs nothing from the
    database, such as "not found", would fail with it. A page that does need it still says
    what is wrong.
    """
    try:
        return get(name)
    except (DatabaseError, MissingKey, BadKey):
        return SETTINGS[name].default


def campaign_zone() -> datetime.tzinfo:
    """The time zone to show times in.

    UTC, said so on every time shown, if this machine doesn't know the stored one, as after
    a move to another machine: a page that failed instead couldn't be used to mend it.
    """
    name = _to_draw_with("time-zone")
    if name == "UTC":
        return datetime.UTC
    try:
        return zoneinfo.ZoneInfo(name)
    except (KeyError, ValueError):
        logger.error("The stored time zone isn't known here, so times are shown in UTC.")
        return datetime.UTC


def _colours_to_draw_with() -> str:
    """The set of colours for a page: the default one if the stored set has gone, as after
    an update that drops it.
    """
    name = _to_draw_with("colours")
    return name if name in COLOUR_SETS else SETTINGS["colours"].default


def context(request) -> dict:
    """What every template may use. Looked up only if the template does."""
    return {
        "site_name": SimpleLazyObject(lambda: _to_draw_with("site-name")),
        "colours": SimpleLazyObject(_colours_to_draw_with),
        "logo": SimpleLazyObject(logo.address),
    }


def _names_named(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "ops_parameter"}
    return dict(OpsParameter.all_objects.filter(pk__in=ids).values_list("pk", "name"))


@after_save("ops_parameter", before=_names_named)
def _check_settings(ops, by, stood):
    """Every setting saved, however it was saved, has a value it may have."""
    ids = set()
    for op in ops:
        if op.record.kind == "ops_parameter":
            if isinstance(op, Delete):
                raise Refusal("A setting can only be changed, not deleted.")
            ids.add(op.record.pk)
    for row in OpsParameter.all_objects.filter(pk__in=ids):
        if row.name not in SETTINGS or stood.get(row.pk, row.name) != row.name:
            raise Refusal("There is no such server setting.")
        SETTINGS[row.name].check(row.value)
