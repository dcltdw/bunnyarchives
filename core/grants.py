"""Grants: who holds which Role or tag, now and at any past moment (§15).

The rules below are checked after every save of a grant or an account, so they hold however
the change is made.
"""

import datetime
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from core import policies
from core.models import Change, Grant, PartVersion, Role
from core.roles import DEFAULT_ROLES
from core.save import (
    WHEN_MADE,
    Actor,
    Create,
    Delete,
    Refusal,
    Restore,
    Update,
    after_save,
    save,
    versions,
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


def _removal_versions(grant):
    """Which changes gave removed_by and removed_at what they hold."""
    found = versions(grant)
    return found["removed_by"], found["removed_at"]


def _grants_before(ops):
    """Each stored grant that `ops` are about, with the versions of its removal."""
    return {pk: (grant, _removal_versions(grant)) for pk, grant in _grants_named(ops).items()}


def _need_root(by):
    """Refuse unless in root mode, or the program itself: who may give and take away root."""
    if not (by.root_mode or by.person_id is None):
        raise Refusal("Root can only be given or taken away from root mode.")


def _check_removal(grant, by):
    """Refuse a removal, as this save records it, that isn't true of when it was made or by whom.

    It may be saved late, with the `made_at` of when it was made, as a laptop's will be.
    """
    # In force or not: a removal says what someone held until it.
    if grant.tag == "root":
        _need_root(by)
    if grant.removed_at < grant.created_at:
        raise Refusal("Nothing can be taken away before it was given.")
    recorded = PartVersion.objects.get(
        record_kind=grant.kind, record_id=grant.pk, part="removed_at"
    )
    # save() has already refused a made_at in the future.
    if (grant.removed_at, grant.removed_by) != (recorded.made_at, by.person_id):
        raise Refusal(
            "A removal is recorded under the name of whoever makes it, at the time they "
            "make it."
        )


def _check_history(grant, was, by):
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
    elif grant.removed_at is not None:  # this save records the removal
        _check_removal(grant, by)


@after_save("grant", before=_grants_before)
def _check_grants(ops, by, stood):
    marked = {op.record.pk for op in ops if isinstance(op, (Delete, Restore))}
    for pk, grant in _grants_named(ops).items():
        # A delete or restore says whether a grant counted from when it is dated, and that
        # can be in the past.
        if pk in marked and grant.tag == "root":
            _need_root(by)
        was, versions_were = stood.get(pk, (None, None))
        _check_history(grant, was, by)
        if was:
            # A new version on a grant still in force, even with nothing changed by the end,
            # would get in the way of a true removal that arrives later, dated before it.
            if grant.removed_at is None and _removal_versions(grant) != versions_were:
                raise Refusal(
                    "Who took something away, and when, are only recorded together, as it is "
                    "taken away."
                )
            continue  # what it gives was checked when it was new, and hasn't changed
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
    if changed:
        _need_root(by)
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


def _limits_before(ops):
    """The root limits as they stood, if a policy is being saved."""
    if any(op.record.kind == "policy_value" for op in ops):
        return root_limits()
    return None


@after_save("policy_value", before=_limits_before)
def _check_new_limits(ops, by, stood):
    """New root limits (P14) have to suit who holds root now.

    Only the minimum waits until setup is finished: a new site starts with nobody, so it may
    well be above the holders there are.

    It is checked here, inside the save's transaction, so that root can't be given or taken
    away between the look and the change. core.policies has checked the limits themselves
    by now, as its check was registered first.
    """
    fewest, most = root_limits()
    if (fewest, most) == stood:
        return
    holders = len(root_holder_ids())
    now = f"{holders} {'person holds' if holders == 1 else 'people hold'} root now"
    if holders < fewest and policies.setup_is_finished():
        raise Refusal(f"{now}, fewer than that minimum. Give root to more people first.")
    if holders > most:
        raise Refusal(f"{now}, more than that maximum. Take it away from someone first.")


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
    """Take a Role or tag away. The grant is kept, saying who did it and when.

    There can be two grants in force for the same thing, such as when an old one is restored
    after it was given again. They all go, or none do, or the person would still have it.
    """
    with transaction.atomic():
        stored = Grant.all_objects.get(pk=grant.pk)
        others = Grant.objects.filter(
            person_id=stored.person_id, role_id=stored.role_id, tag=stored.tag, removed_at=None
        ).exclude(pk=stored.pk)
        grants = list(others.order_by("created_at", "pk"))
        in_force = stored.removed_at is None
        if in_force:  # even if deleted, so restoring it gives nothing back
            grants.append(stored)
        if grants:
            _remove(grants, by)
    if in_force:  # only now that none of it can be undone
        grant.removed_by, grant.removed_at = stored.removed_by, stored.removed_at


def remove_all_staff_access(person_id, by: Actor) -> None:
    """Take away every Role and tag a person holds, except root: all of them, or none."""
    _check_person_id(person_id)
    with transaction.atomic():
        held = Grant.objects.filter(person_id=person_id, removed_at=None).exclude(tag="root")
        if held := list(held.order_by("created_at", "pk")):
            _remove(held, by)


def _dated_ahead(grant, now):
    """The date ahead of the clock that a removal of this grant would be dated after, or None."""
    versions_of_removal = PartVersion.objects.filter(
        record_kind=grant.kind, record_id=grant.pk, part__in=("removed_by", "removed_at")
    )
    last = versions_of_removal.aggregate(Max("made_at"))["made_at__max"]
    return last if last and last >= now else None


def _remove(grants, by):
    """Record these grants as taken away. In a transaction, so that it is all of them or none.

    One save gives everything one date, so a grant that is dated ahead of the clock, as after
    it has been wrong, is saved apart: its date mustn't be given to a removal that is made now.
    """
    removal = {"removed_by": by.person_id, "removed_at": WHEN_MADE}
    now = timezone.now()
    together = {}  # a date ahead of the clock, or None -> the grants to save as one action
    for grant in grants:
        together.setdefault(_dated_ahead(grant, now), []).append(grant)
    for group in together.values():
        save(*(Update(grant, removal) for grant in group), by=by)


def _tags_from(grants) -> dict[uuid.UUID, frozenset[str]]:
    """What each person has now from these grants, in one query."""
    tags = {}
    grants = grants.filter(person__deleted=False, removed_at=None)
    for grant in grants.select_related("role"):
        held = tags.setdefault(grant.person_id, set())
        if grant.role is None:
            held.add(grant.tag)
        elif not grant.role.deleted:
            held.update(grant.role.tags)
    return {person_id: frozenset(held) for person_id, held in tags.items()}


def tags_of(person_id) -> frozenset[str]:
    """The tags a person has now: their own, and those of their Roles."""
    _check_person_id(person_id)
    found = _tags_from(Grant.objects.filter(person_id=person_id))
    return found.get(person_id, frozenset())


def tags_held_or_waiting(person_id) -> frozenset[str]:
    """Every tag the grants not taken away from a person give, or could give again.

    To `tags_of` it adds what a deleted grant or a deleted Role would give back if it were
    restored, and counts a deleted account's grants. For deciding who may get into an
    account, not for what its owner may do.
    """
    _check_person_id(person_id)
    tags = set()
    grants = Grant.all_objects.filter(person_id=person_id, removed_at=None)
    for grant in grants.select_related("role"):
        if grant.role is None:
            tags.add(grant.tag)
            continue
        tags.update(grant.role.tags)
        if grant.role.deleted:  # putting a default one back gives the tags it ships with
            tags.update(DEFAULT_ROLES.get(grant.role.default_key, ()))
    return frozenset(tags)


def tags_by_person() -> dict[uuid.UUID, frozenset[str]]:
    """What `tags_of` would say for everyone. Someone with no grant in force is left out."""
    return _tags_from(Grant.objects.all())


def tags_at(person_id, moment: datetime.datetime) -> frozenset[str]:
    """The tags a person had at a past moment.

    For a moment older than the retention period (P13) the answer may be wrong: the change log
    lines it would go by have been cleared (core.tidy).
    """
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
    _, holders = _grants_and_holders(_root_in_force())
    return frozenset(holders)


def root_standing(person_id) -> frozenset[str]:
    """A name for each root grant in force for this person, new if it has ever stopped counting.

    Root mode notes these as it starts, and goes on only while one of them is still here. So
    taking root away ends it even if root is given back before their next page: that is
    another grant. So does deleting and restoring the grant or the account, as the name holds
    the last time each was.
    """
    _check_person_id(person_id)
    grants = list(
        Grant.objects.filter(
            person_id=person_id, person__deleted=False, tag="root", removed_at=None
        ).values_list("pk", flat=True)
    )
    marks = dict(
        PartVersion.objects.filter(
            record_kind__in=("grant", "person"), record_id__in=[*grants, person_id], part=""
        ).values_list("record_id", "change_id")
    )
    return frozenset(f"{grant} {marks.get(grant)} {marks.get(person_id)}" for grant in grants)


def root_limits() -> tuple[int, int]:
    """The fewest and the most people who may hold root (policy P14)."""
    limits = policies.get("root-holders")
    return limits["min"], limits["max"]
