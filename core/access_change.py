"""The access-change warning (§15): who would gain or lose which tags, and confirming it.

`preview` answers that by making the change and then undoing it, so the answer is what would
really happen, refusals included.

A confirmation is what the warning's button sends back: a signed copy of what was asked for,
who was asked, and a fingerprint of what the warning was based on. It is not permission: ask
that again before acting on it.
"""

import datetime
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction

from core.grants import tags_by_person
from core.models import PartVersion
from core.tags import NEEDS_SECOND_STEP, TAGS, Tag

# How long after a warning is shown its button still makes the change.
LASTS = datetime.timedelta(minutes=10)
_SALT = "core.access_change"


@dataclass(frozen=True)
class AccessChange:
    """What one person would gain and lose."""

    person_id: uuid.UUID
    gained: tuple[Tag, ...]
    lost: tuple[Tag, ...]


def _listed(names) -> tuple[Tag, ...]:
    """These tags, in the order the registry has them."""
    return tuple(tag for name, tag in TAGS.items() if name in names)


def preview(change: Callable[[], None]) -> tuple[AccessChange, ...]:
    """Everyone whose tags `change` would change. Nothing it does is kept.

    `change` is run, inside a transaction that is then undone. It must load what it changes
    itself: save() alters the objects it is given, and those stay altered. Whatever it
    raises, such as Refusal or StaleEdit, is passed on.
    """
    with transaction.atomic():
        before = tags_by_person()
        change()
        after = tags_by_person()
        transaction.set_rollback(True)
    found = []
    for person_id in sorted(before.keys() | after.keys()):
        had, has = before.get(person_id, frozenset()), after.get(person_id, frozenset())
        gained, lost = _listed(has - had), _listed(had - has)
        if gained or lost:
            found.append(AccessChange(person_id, gained, lost))
    return tuple(found)


def _no_app_known(person_id) -> bool:
    return False


_has_app: Callable[[uuid.UUID], bool] = _no_app_known


def set_app_check(check: Callable[[uuid.UUID], bool]) -> None:
    """Say how to tell whether an account has an authenticator app set up.

    For the app that has them, as the program starts: core can't import it. Until one
    does, no account counts as having one, so that the warning is given.
    """
    global _has_app
    _has_app = check


def temporary_among(changes: tuple[AccessChange, ...]) -> frozenset[uuid.UUID]:
    """Those who would gain a tag that needs a code, and still have a temporary password.

    Whoever set it knows it, and could sign in as them, so the warning says so.
    """
    accounts = get_user_model().all_objects.filter(
        pk__in=_gaining_a_code_tag(changes), must_change_password=True
    )
    return frozenset(accounts.values_list("pk", flat=True))


def without_app_among(changes: tuple[AccessChange, ...]) -> frozenset[uuid.UUID]:
    """Those who would gain a tag that needs a code, and have no authenticator app.

    Whoever knows such an account's password could set one up and get the tag, so the
    warning says so.
    """
    return frozenset(who for who in _gaining_a_code_tag(changes) if not _has_app(who))


def _gaining_a_code_tag(changes: tuple[AccessChange, ...]) -> list[uuid.UUID]:
    return [
        each.person_id
        for each in changes
        if NEEDS_SECOND_STEP.intersection(tag.name for tag in each.gained)
    ]


def _passwords(changes: tuple[AccessChange, ...]) -> dict[str, str]:
    """For each who would gain a tag that needs a code, which change stored their password.

    A person's ID to a change's. Nothing of the password or its hash.
    """
    versions = PartVersion.objects.filter(
        record_kind=get_user_model().kind,
        part="password",
        record_id__in=_gaining_a_code_tag(changes),
    )
    return {str(who): str(change) for who, change in versions.values_list("record_id", "change_id")}


def _hashed(value) -> str:
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _records() -> str:
    """Stands for every Role and grant as they are now."""
    versions = PartVersion.objects.filter(record_kind__in=("role", "grant"))
    return _hashed(
        [
            [kind, str(record_id), part, str(change_id)]
            for kind, record_id, part, change_id in versions.order_by(
                "record_kind", "record_id", "part"
            ).values_list("record_kind", "record_id", "part", "change_id")
        ]
    )


def fingerprint(changes: tuple[AccessChange, ...]) -> str:
    """Stands for every Role and grant as they are now, and what `changes` says would happen.

    It is three parts joined by ".": the Roles and grants, what would happen, and whose
    password was stored by which change (see password_changes).

    Ask in the same transaction as the preview. `changes` is what preview gave: it also
    moves with things that are no Role or grant, such as an account being deleted, with who
    the warning says has a temporary password or no authenticator app, and with a new
    password for anyone who would gain a tag that needs a code. Someone could set a
    temporary one, sign in with it and choose another between the warning and its button,
    leaving nothing else to show it.
    """
    would = sorted(
        [str(each.person_id), [t.name for t in each.gained], [t.name for t in each.lost]]
        for each in changes
    )
    temporary = sorted(map(str, temporary_among(changes)))
    without_app = sorted(map(str, without_app_among(changes)))
    passwords = ",".join(f"{who}:{change}" for who, change in sorted(_passwords(changes).items()))
    return f"{_records()}.{_hashed([would, temporary, without_app])}.{passwords}"


def password_changes(then: str, changes: tuple[AccessChange, ...]) -> frozenset[uuid.UUID]:
    """Those whose password has been stored anew since `fingerprint` gave `then`.

    Only those who would have gained a tag that needs a code then, and still would by
    `changes`. A password is stored anew when it is changed, and also when its owner types it
    in and its hash is made again to newer settings.
    """
    stored = then.split(".")[2]
    before = dict(each.split(":") for each in stored.split(",") if each)
    return frozenset(
        uuid.UUID(who)
        for who, change in _passwords(changes).items()
        if before.get(who, change) != change
    )


def records_stand(then: str) -> bool:
    """Whether every Role and grant is as it was when `fingerprint` gave `then`."""
    return then.partition(".")[0] == _records()


@dataclass(frozen=True)
class Confirmation:
    data: dict  # what was asked for
    fingerprint: str  # of what its warning was based on
    expired: bool  # the warning is older than LASTS


def sign_confirmation(name: str, data: dict, *, by: uuid.UUID, fingerprint: str) -> str:
    """What the warning's button sends back.

    `name` says which change to which thing, such as "role.edit:<ID>", and `by` who was
    warned. It is no use for another of either.
    """
    said = {"data": data, "by": str(by), "fingerprint": fingerprint}
    return signing.dumps(said, salt=f"{_SALT}:{name}", compress=True)


def read_confirmation(token: str, name: str, *, by: uuid.UUID) -> Confirmation | None:
    """What `sign_confirmation` was given. None if it was altered, or is for something else."""
    salt = f"{_SALT}:{name}"
    try:
        said = signing.loads(token, salt=salt)
    except signing.BadSignature:
        return None
    if said["by"] != str(by):
        return None
    try:
        signing.loads(token, salt=salt, max_age=LASTS)
    except signing.SignatureExpired:
        expired = True
    else:
        expired = False
    return Confirmation(said["data"], said["fingerprint"], expired)
