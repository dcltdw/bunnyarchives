"""Roles: named sets of tags, and the nine that bunnyarchives ships with (§15).

A Role is a record, so it is created, edited, deleted and restored with core.save.save, and
the rules below hold however that is done.
"""

import unicodedata

from django.db import transaction

from core.models import Role
from core.save import (
    Actor,
    Create,
    Delete,
    Refusal,
    Restore,
    Update,
    after_save,
    now_or_after,
    save,
    versions,
)
from core.tags import TAGS

_STAFF_MEMBER = frozenset({"StaffFreeReg", "OfflineCopy"})
_CHECK_IN = frozenset(
    {"CheckIn", "PaperFormEntry", "PaymentRecorder", "WaiverReader", "DocumentIssuer", "BanViewer"}
)
_PLOT = frozenset(
    {
        "Committer",
        "CharacterApprover",
        "CustomSkillCreator",
        "DocumentIssuer",
        "LetterReader",
        "WikiPublisher",
    }
)
_RULES_AND_PROPS = frozenset({"CatalogEditor", "ItemCatalogEditor", "InventoryEditor"})
_EVENT_LEAD = frozenset(
    {
        "EventCreator",
        "EventCloser",
        "RegistrationManager",
        "Committer",
        "EventHost",
        "MedicalReader",
        "BanViewer",
    }
)
_MEDICAL = frozenset({"MedicalReader", "OfflineCopy"})
_TREASURER = frozenset(
    {"PaymentRecorder", "RefundRecorder", "RegistrationManager", "CommunityFundManager"}
)
_COMMUNITY = frozenset({"RegistrationApprover", "BanViewer", "BanManager", "WikiModerator"})
_DIRECTOR = (
    _STAFF_MEMBER
    | _CHECK_IN
    | _PLOT
    | _RULES_AND_PROPS
    | _EVENT_LEAD
    | _MEDICAL
    | _TREASURER
    | _COMMUNITY
) - {"CommunityFundManager"} | {
    "TagAdmin",
    "PolicyAdmin",
    "AuditReader",
    "AccountManager",
    "AccountDeleter",
    "AccountRestorer",
    "DeletedContentReader",
    "DocumentDeleter",
}

_STAFF = frozenset({"Staff"})

# The key is the Role's name, and what its default_key holds.
DEFAULT_ROLES: dict[str, frozenset[str]] = {
    "Staff member": _STAFF | _STAFF_MEMBER,
    "Check-in": _STAFF | _CHECK_IN,
    "Plot": _STAFF | _PLOT,
    "Rules and props": _STAFF | _RULES_AND_PROPS,
    "Event lead": _STAFF | _EVENT_LEAD,
    "Medical": _MEDICAL,  # this one and Treasurer can be held by someone who isn't staff
    "Treasurer": _TREASURER,
    "Community": _STAFF | _COMMUNITY,
    "Director": _STAFF | _DIRECTOR,
}


def _folded(name):
    """What two names have in common when they differ only in capitals."""
    return unicodedata.normalize("NFC", name.casefold())


@after_save("role")
def _check_roles(ops, by):
    """Every Role saved, however it was saved, is one a campaign may have."""
    # A delete must always work, whatever the Role holds.
    saved = {op.record.pk for op in ops if op.record.kind == "role" and not isinstance(op, Delete)}
    for role in Role.all_objects.filter(pk__in=saved):
        _check_tags(role.tags)
        if not role.deleted:  # a deleted Role keeps no name from anyone
            _check_name(role)


def _check_tags(tags):
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise Refusal("A Role's tags have to be a list of tag names.")
    if "root" in tags:
        raise Refusal("A Role can never include root.")
    if not set(tags) <= TAGS.keys():
        raise Refusal("A Role can only include tags from the list of tags.")


def _check_name(role):
    if not role.name.strip():
        raise Refusal("A Role needs a name.")
    if role.name != role.name.strip():
        raise Refusal("A Role's name can't start or end with a space.")
    others = Role.objects.exclude(pk=role.pk).values_list("name", flat=True)
    if _folded(role.name) in map(_folded, others):
        raise Refusal("Another Role already has this name. Change the name of one of them first.")


def install_default_roles(by: Actor) -> None:
    """Add the default Roles that are missing.

    One that was edited or deleted is not missing, and is left as it is. A default whose
    name a campaign's own Role already has is left out.
    """
    with transaction.atomic():
        installed = set(Role.all_objects.values_list("default_key", flat=True))
        names = {_folded(name) for name in Role.objects.values_list("name", flat=True)}
        missing = [
            Create(Role(name=name, tags=sorted(tags), default_key=name))
            for name, tags in DEFAULT_ROLES.items()
            if name not in installed and _folded(name) not in names
        ]
        if missing:
            save(*missing, by=by)


def put_back_default(role: Role, by: Actor) -> None:
    """Give a default Role its own name and tags again, restoring it if it was deleted."""
    with transaction.atomic():
        stored = Role.all_objects.get(pk=role.pk)
        if stored.default_key not in DEFAULT_ROLES:
            raise Refusal("This Role didn't come with bunnyarchives, so it can't be put back.")
        values = {
            "name": stored.default_key,
            "tags": sorted(DEFAULT_ROLES[stored.default_key]),
        }
        ops = [Restore(role)] if stored.deleted else []
        ops.append(Update(role, values, versions(stored)))
        save(*ops, by=by, made_at=now_or_after(stored, ""))
