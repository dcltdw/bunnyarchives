"""Grants: who holds which Role or tag, now and at any past moment (§15).

The rules below are checked after every save of a grant or an account, so they hold however
the change is made.
"""

import datetime
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from core.models import Change, Grant, Role
from core.save import (
    MAX_CLOCK_AHEAD,
    Actor,
    Create,
    Refusal,
    Update,
    after_save,
    now_or_after,
    save,
)
from core.tags import TAGS


def _check_person_id(person_id):
    # Django's own complaint about a bad ID quotes it.
    if not isinstance(person_id, uuid.UUID | None):
        raise ValueError("A person's ID must be a UUID.")


def _check_can_receive(person_id, role_id):
    """Refuse to give something that would not take effect."""
    if not get_user_model().all_objects.filter(pk=person_id, deleted=False).exists():
        raise Refusal("There is no account to give this to, or it has been deleted.")
    if role_id is not None and not Role.objects.filter(pk=role_id).exists():
        raise Refusal("There is no such Role, or it has been deleted.")


def _grants_named(ops):
    """The stored grants that `ops` are about."""
    ids = {op.record.pk for op in ops if op.record.kind == "grant"}
    return {grant.pk: grant for grant in Grant.all_objects.filter(pk__in=ids)}


def _check_history(grant, was):
    """Refuse to make up, or alter, what someone held at a past moment: tags_at goes by it.

    `was` is the grant as it was stored before, or None if it is new.
    """
    if was is None:
        if grant.removed_at is not None or grant.removed_by is not None:
            raise Refusal("A new grant can't have been taken away already.")
        return
    # The history of what someone held depends on these.
    if (grant.person_id, grant.role_id, grant.tag) != (was.person_id, was.role_id, was.tag):
        raise Refusal(
            "Who a grant is for, and what it gives, can't be changed. Take it away and "
            "give the other one."
        )
    if was.removed_at is not None:
        if (grant.removed_at, grant.removed_by) != (was.removed_at, was.removed_by):
            raise Refusal("A removal can't be changed or undone: give it again instead.")
    elif grant.removed_at is not None and grant.removed_at - timezone.now() > MAX_CLOCK_AHEAD:
        # Until then it would count as taken away, and yet as held.
        raise Refusal("Nothing can be taken away at a time in the future.")


@after_save("grant", before=_grants_named)
def _check_grants(ops, by, stood):
    for pk, grant in _grants_named(ops).items():
        was = stood.get(pk)
        _check_history(grant, was)
        if was:  # what it gives was checked when it was new, and hasn't changed
            continue
        if (grant.role_id is None) == (grant.tag == ""):
            raise Refusal("A grant gives either a Role or a single tag.")
        if grant.tag and grant.tag not in TAGS:
            raise Refusal("That isn't a tag.")
        _check_can_receive(grant.person_id, grant.role_id)


def _root_in_force():
    """Each root grant not taken away or deleted: (grant, person, whether they are deleted)."""
    grants = Grant.objects.filter(tag="root", removed_at=None)
    return frozenset(grants.values_list("pk", "person_id", "person__deleted"))


def _grants_and_holders(rows):
    grants = {grant for grant, _, _ in rows}
    return grants, {person for _, person, deleted in rows if not deleted}


@after_save("grant", "person", before=lambda ops: _root_in_force())
def _check_root(ops, by, stood):
    """Who may give and take away root, and how many may hold it (§15).

    It compares what stands now with what stood before, so it doesn't matter which
    operations did it.
    """
    grants_before, holders_before = _grants_and_holders(stood)
    grants, holders = _grants_and_holders(_root_in_force())
    # Deleting an account takes no root grant away, so it needs no root mode.
    changed = grants != grants_before or holders - holders_before
    if changed and not (by.root_mode or by.person_id is None):
        raise Refusal("Root can only be given or taken away from root mode.")
    fewest, most = root_limits()
    # Only an action that moves the count the wrong way: a new site starts with no holders.
    if len(holders) < min(fewest, len(holders_before)):
        raise Refusal(
            f"This would leave fewer than {fewest} people with root. Give root to someone "
            "else first."
        )
    if len(holders) > max(most, len(holders_before)):
        raise Refusal(
            f"More than {most} people can't hold root. Take it away from someone else first."
        )


def give(person_id, *, role: Role | None = None, tag: str | None = None, by: Actor) -> Grant:
    """Give a person a Role or a single tag. If they have it already, that grant is returned."""
    _check_person_id(person_id)
    if (role is None) == (tag is None):
        raise ValueError("give() needs a Role or a tag, and not both.")
    wanted = {
        "person_id": person_id,
        "role_id": None if role is None else role.pk,
        "tag": "" if tag is None else tag,
    }
    with transaction.atomic():
        _check_can_receive(person_id, wanted["role_id"])
        held = Grant.objects.filter(**wanted, removed_at=None).order_by("created_at", "pk").first()
        if held:
            return held
        grant = Grant(**wanted)
        save(Create(grant), by=by)
        return grant


def take_away(grant: Grant, by: Actor) -> None:
    """Take a Role or tag away. The grant is kept, saying who did it and when."""
    with transaction.atomic():
        if Grant.all_objects.get(pk=grant.pk).removed_at is None:
            _remove([grant], by)


def remove_all_staff_access(person_id, by: Actor) -> None:
    """Take away every Role and tag a person holds, except root, as one action."""
    _check_person_id(person_id)
    with transaction.atomic():
        held = Grant.objects.filter(person_id=person_id, removed_at=None).exclude(tag="root")
        if held := list(held.order_by("created_at", "pk")):
            _remove(held, by)


def _remove(grants, by):
    when = max(now_or_after(grant, "removed_at", "removed_by") for grant in grants)
    removal = {"removed_by": by.person_id, "removed_at": when}
    save(*(Update(grant, removal) for grant in grants), by=by, made_at=when)


def tags_of(person_id) -> frozenset[str]:
    """The tags a person has now: their own, and those of their Roles."""
    _check_person_id(person_id)
    grants = Grant.objects.filter(person_id=person_id, person__deleted=False, removed_at=None)
    tags = set()
    for grant in grants.select_related("role"):
        if grant.role is None:
            tags.add(grant.tag)
        elif not grant.role.deleted:
            tags.update(grant.role.tags)
    return frozenset(tags)


def tags_at(person_id, moment: datetime.datetime) -> frozenset[str]:
    """The tags a person had at a past moment."""
    _check_person_id(person_id)
    if timezone.is_naive(moment):
        raise ValueError("The moment needs a time zone.")
    person = get_user_model().all_objects.filter(pk=person_id).first()
    if person is None or _deleted_at(person, moment):
        return frozenset()
    grants = Grant.all_objects.filter(person_id=person_id, created_at__lte=moment)
    tags = set()
    for grant in grants.select_related("role"):
        if grant.removed_at is not None and grant.removed_at <= moment:
            continue
        if _deleted_at(grant, moment):
            continue
        if grant.role is None:
            tags.add(grant.tag)
        elif not _deleted_at(grant.role, moment):
            lines = _lines(grant.role, "tags")
            tags.update(_value_at(lines, moment, grant.role.tags) or ())
    return frozenset(tags)


def _lines(record, part):
    """The changes that took effect on one part of a record, or with "" its deleted marks."""
    return Change.objects.filter(
        record_kind=record.kind, record_id=record.pk, part=part, superseded=False
    )


def _value_at(lines, moment, now):
    """What a part held at `moment`, going by its change log `lines`. `now` is what it holds.

    Old lines may have been cleared from the log, so with none from before the moment, the
    first one after it says what stood until then.
    """
    if line := lines.filter(made_at__lte=moment).order_by("-seq").first():
        return line.after
    if line := lines.filter(made_at__gt=moment).order_by("seq").first():
        return line.before
    return now


def _deleted_at(record, moment):
    marks = _lines(record, "").filter(op__in=("delete", "restore"))
    return _value_at(marks, moment, {"deleted": record.deleted})["deleted"]


def root_holder_ids() -> frozenset[uuid.UUID]:
    """The accounts that hold root and are not deleted."""
    grants = Grant.objects.filter(tag="root", removed_at=None, person__deleted=False)
    return frozenset(grants.values_list("person_id", flat=True))


def root_limits() -> tuple[int, int]:
    """The fewest and the most people who may hold root (policy P14, from Task 13 on)."""
    return (2, 4)
