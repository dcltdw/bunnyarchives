"""Policies: the campaign's settings (§22).

Only those that something uses are here: core's own, and those an app adds with `add` as the
program starts, as core can't name them. Each has its default in the code, and a row
(core.models.PolicyValue) only once it has been changed. The rules on what a value may be
are checked after every save, so they hold however the change is made. That new root limits
suit whoever holds root is checked in core.grants, which knows who does.

Who may change them is for the page to ask (policy.edit): `change` doesn't.
"""

import copy
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from core.merge import Refused, save_or_keep
from core.models import PolicyValue
from core.names import check_name, folded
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

FOREVER = "forever"  # of audit-retention

# The floor on the minimum number of root holders, which no policy can lower (§15).
_FLOOR = 2


def _check_text(value, what: str, longest: int):
    """Refuse a short text that would be altered, would mislead or can't be seen."""
    if not isinstance(value, str) or not value.strip():
        raise Refusal(f"{what} can't be blank.")
    if value != value.strip():
        raise Refusal(f"{what} can't start or end with a space.")
    if len(value) > longest:
        raise Refusal(f"{what} is too long: {longest} characters at most.")
    try:
        check_name(value)
    except ValidationError as error:
        raise Refusal(f"{what}: {error.messages[0]}") from None


def _is_id(value) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def _check_waivers(value):
    shape = "The waivers have to be a list, each with its own ID, a name and a version."
    if not isinstance(value, list):
        raise Refusal(shape)
    ids, names = set(), set()
    for waiver in value:
        if not isinstance(waiver, dict) or waiver.keys() != {"id", "name", "version"}:
            raise Refusal(shape)
        for part in ("name", "version"):
            if not isinstance(waiver[part], str) or not waiver[part].strip():
                raise Refusal(f"Every waiver needs a {part}.")
        _check_text(waiver["name"], "A waiver's name", 200)
        _check_text(waiver["version"], "A waiver's version", 50)
        if not _is_id(waiver["id"]) or waiver["id"] in ids:
            raise Refusal(shape)
        if folded(waiver["name"]) in names:
            raise Refusal("Two waivers have the same name. Give each its own.")
        ids.add(waiver["id"])
        names.add(folded(waiver["name"]))


def _check_switch(value):
    if not isinstance(value, bool):
        raise Refusal("This is either on or off.")


def _check_retention(value):
    if value == FOREVER:
        return
    if type(value) is not int or value < 1:  # not isinstance: True is an int
        raise Refusal("Keep entries for at least 1 year, in whole years, or forever.")


def _check_root_holders(value):
    if (
        not isinstance(value, dict)
        or value.keys() != {"min", "max"}
        or not all(type(number) is int for number in value.values())
    ):
        raise Refusal("The limits are two whole numbers: a minimum and a maximum.")
    if value["min"] < _FLOOR:
        raise Refusal(f"The minimum must be ≥ {_FLOOR}.")
    if value["max"] < value["min"]:
        raise Refusal("The maximum can't be less than the minimum.")


def _check_edition(value):
    _check_text(value, "The rulebook edition", 100)


@dataclass(frozen=True)
class Policy:
    number: str  # in the registry in §22 of the requirements
    name: str  # as it is there
    default: Any
    check: Callable[[Any], None]  # raises Refusal, saying why, for a value it may not have
    # For one that an app adds, whose page core can't write for it: what it does, in words,
    # and, for a whole number, the least and most it may be, or, for a list, what may be in it,
    # each as (value, what it is called). With neither it is a switch.
    says: str = ""
    limits: tuple[int, int] | None = None
    options: tuple[tuple[str, str], ...] = ()


def switch(number: str, name: str, default: bool, *, says: str) -> Policy:
    """A policy that is on or off."""
    return Policy(number, name, default, _check_switch, says=says)


def whole_number(
    number: str, name: str, default: int, *, least: int, most: int, says: str
) -> Policy:
    """A policy that is a whole number from `least` to `most`."""

    def check(value):
        if type(value) is not int or not least <= value <= most:  # True is an int
            raise Refusal(f"Give a whole number from {least} to {most}.")

    return Policy(number, name, default, check, says=says, limits=(least, most))


def choices(number: str, name: str, options, *, says: str) -> Policy:
    """A policy that is a list of some of `options`, each (value, what it is called), and
    empty until it is changed.
    """
    values = {value for value, _ in options}
    words = ", ".join(called for _, called in options)

    def check(value):
        if not isinstance(value, list) or not all(
            isinstance(each, str) and each in values for each in value
        ):
            raise Refusal(f"Choose from: {words}.")
        if len(set(value)) != len(value):
            raise Refusal("Choose each one once at most.")

    return Policy(number, name, [], check, says=says, options=tuple(options))


POLICIES: dict[str, Policy] = {
    "required-waivers": Policy("P5", "Required waivers", [], _check_waivers),
    PolicyValue.AUDIT_LOGGING: Policy("P12", "Audit logging enabled", True, _check_switch),
    "audit-retention": Policy("P13", "Audit retention", 3, _check_retention),
    "root-holders": Policy(
        "P14", "Root tag count min/max", {"min": 2, "max": 4}, _check_root_holders
    ),
    "rulebook-edition": Policy("P19", "Current rulebook edition", None, _check_edition),
    "new-registration": Policy("P30", "New player registration enabled", False, _check_switch),
}


def add(key: str, policy: Policy) -> None:
    """Add a policy that an app uses, as the program starts. It is then like any other."""
    # The same one again is fine: an app may be made ready more than once, as in tests.
    if POLICIES.setdefault(key, policy) != policy:
        raise ValueError(f"There is already another policy called {key}.")


def _same(one, other) -> bool:
    """Whether two values are the same as JSON, where true and 1 are different."""
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def _row(key):
    return PolicyValue.objects.filter(key=key).first()


def get(key: str) -> Any:
    """A policy's value now. Altering what this returns alters nothing."""
    policy = POLICIES[key]
    row = _row(key)
    return copy.deepcopy(policy.default) if row is None else row.value


def key_of(record_id) -> str | None:
    """Which policy a PolicyValue record is for, or None if there is no such record."""
    return PolicyValue.all_objects.filter(pk=record_id).values_list("key", flat=True).first()


def stored(key: str) -> tuple[Any, uuid.UUID | None]:
    """A policy's value now and its version, which is None while it has never been changed.

    The two belong together, and reading them doesn't take the write lock.
    """
    found = value_and_version(PolicyValue.objects.filter(key=key), "value")
    return (copy.deepcopy(POLICIES[key].default), None) if found is None else found


def _operations(key, value, based_on):
    """What saving `value` takes, going by what is stored. Empty if it is that already."""
    row = _row(key)
    if row is None:
        # A row only once a value has been changed.
        if _same(value, POLICIES[key].default):
            return ()
        return (Create(PolicyValue(key=key, value=value)),)
    return (Update(row, {"value": value}, {"value": based_on(row)}),)


def change(key: str, value: Any, by: Actor) -> Saved:
    """Set a policy. Raises Refusal, saying why, for a value it may not have."""
    POLICIES[key].check(value)
    # Takes the write lock as it starts, so what is read here still holds at the save.
    with transaction.atomic():
        return save(*_operations(key, value, lambda row: versions(row)["value"]), by=by)


def change_from(key: str, value: Any, seen: uuid.UUID | None, by: Actor) -> Saved | Refused:
    """As `change`, for someone who made their edit from the version `seen`.

    If it has been changed since, nothing is done, and what they entered is kept as
    Awaiting Merge (§12).
    """
    POLICIES[key].check(value)
    with transaction.atomic():
        return save_or_keep(*_operations(key, value, lambda row: seen), by=by)


def _finished_unless_told() -> bool:
    return True


_setup_finished: Callable[[], bool] = _finished_unless_told


def set_setup_check(check: Callable[[], bool]) -> None:
    """Say how to tell whether the site's setup is finished.

    For the app that sets a site up, as the program starts: core can't import it. Until
    one does, setup counts as finished, so that the stricter rules hold.
    """
    global _setup_finished
    _setup_finished = check


def setup_is_finished() -> bool:
    return _setup_finished()


def _keys_named(ops):
    """The key of each stored policy that `ops` are about."""
    ids = {op.record.pk for op in ops if op.record.kind == "policy_value"}
    return dict(PolicyValue.all_objects.filter(pk__in=ids).values_list("pk", "key"))


@after_save("policy_value", before=_keys_named)
def _check_policies(ops, by, stood):
    """Every policy saved, however it was saved, has a value it may have."""
    ids = set()
    for op in ops:
        if op.record.kind == "policy_value":
            if isinstance(op, Delete):
                raise Refusal("A policy can only be changed, not deleted.")
            ids.add(op.record.pk)
    for row in PolicyValue.all_objects.filter(pk__in=ids):
        if row.key not in POLICIES or stood.get(row.pk, row.key) != row.key:
            raise Refusal("There is no such policy.")
        POLICIES[row.key].check(row.value)
