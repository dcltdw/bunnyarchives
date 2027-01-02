"""Roles: the list, adding one, changing, deleting and putting back (§15).

Every change goes through the access-change warning (core/views/warning.py). The rules about
what a Role may be are in core.roles, and hold here as anywhere.

The edit form carries, signed, what it was loaded with. So only the boxes that were changed are
sent on, and an edit to one that someone else has changed since is kept as Awaiting Merge
instead of being saved over theirs (§12).
"""

import uuid

from django import forms
from django.core import signing
from django.core.validators import MaxLengthValidator
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from core.access import NeedsTags, declare
from core.merge import save_or_keep
from core.models import Role
from core.names import folded
from core.pages import page
from core.roles import DEFAULT_ROLES, SUGGESTED, put_back_default
from core.save import Create, Delete, Update, save, versions
from core.tags import TAGS
from core.views.warning import (
    CONFIRMATION,
    Proposal,
    confirm,
    listed,
    nothing_changed,
    role_shown,
    saved_just_now,
    warn,
)

declare("role.read", NeedsTags("TagAdmin"), "see the Roles")
declare("role.create", NeedsTags("TagAdmin"), "add a Role")
declare("role.edit", NeedsTags("TagAdmin"), "change a Role")
declare("role.delete", NeedsTags("TagAdmin"), "delete a Role")

_LOADED = "core.role-form"  # the salt of what an edit form was loaded with
UNCHANGED = "You didn't change anything."
UNREADABLE = "This form couldn't be read, so nothing was changed. Here it is as things are now."
DELETED = "This Role has been deleted."


class RoleForm(forms.Form):
    """What the boxes may hold. The rules of what a Role may be are core.roles's to say.

    Nothing is stripped or cut short: a name with a space at an end is refused, with the
    reason. "root" is let through so that the refusal can be the Role's own.
    """

    name = forms.CharField(
        required=False,
        strip=False,
        validators=[MaxLengthValidator(Role._meta.get_field("name").max_length)],
    )
    tags = forms.MultipleChoiceField(required=False, choices=[(name, name) for name in TAGS])

    def clean_tags(self):
        return sorted(set(self.cleaned_data["tags"]))  # as a Role's tags are kept

    def messages(self):
        labels = {"name": "Name", "tags": "Tags"}
        return [f"{labels[box]}: {told}" for box, errors in self.errors.items() for told in errors]


@page("role.read", during_setup=True)
def role_list(request):
    roles = sorted(Role.objects.all(), key=lambda role: folded(role.name))
    live_defaults = {role.default_key for role in roles}
    gone = Role.all_objects.filter(deleted=True, default_key__in=DEFAULT_ROLES).exclude(
        default_key__in=live_defaults
    )
    held = {tag for role in roles for tag in role.tags}
    context = {
        "suggested": [(TAGS[tag], role) for tag, role in SUGGESTED.items() if tag not in held],
        "roles": [(role, listed(role.tags)) for role in roles],
        "deleted_defaults": gone.order_by("default_key", "pk"),
        "saved": saved_just_now(request),
    }
    return render(request, "role_list.html", context)


@page("role.create", during_setup=True)
def new_role(request):
    if request.method != "POST":
        return _form(request, None, name="", chosen=())
    if CONFIRMATION in request.POST:
        back = reverse("role_list")
        return confirm(request, "role.create", lambda data: RoleCreate(request, data), back=back)
    form = RoleForm(request.POST)
    if not form.is_valid():
        return _form(request, None, **_typed(request), errors=form.messages())
    data = {"name": form.cleaned_data["name"], "tags": form.cleaned_data["tags"]}
    return warn(RoleCreate(request, data))


@page("role.edit", during_setup=True)
def edit_role(request, role_id):
    role = _role(role_id)
    if request.method != "POST":
        if role.deleted:
            raise Http404
        return _loaded_form(request, role_id)
    if CONFIRMATION in request.POST:
        return confirm(
            request,
            f"role.edit:{role_id}",
            lambda data: RoleEdit(request, data, role_id),
            back=reverse("edit_role", args=[role_id]),
        )
    return _edit_posted(request, role_id)


@page("role.delete", during_setup=True)
def delete_role(request, role_id):
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("edit_role", role_id)
    return _one_button(request, role_id, "role.delete", RoleDelete)


@page("role.edit", during_setup=True)
def put_back_role(request, role_id):
    if request.method != "POST":
        return redirect("role_list")
    return _one_button(request, role_id, "role.put-back", RolePutBack)


def _one_button(request, role_id, what, kind):
    """A change to one Role that has nothing to fill in."""
    _role(role_id)

    def make(data):
        return kind(request, data, role_id)

    if CONFIRMATION in request.POST:
        return confirm(request, f"{what}:{role_id}", make, back=reverse("role_list"))
    return warn(make({}))


def _role(role_id) -> Role:
    """The Role with this ID, deleted or not. Only after permission has been asked."""
    role = Role.all_objects.filter(pk=role_id).first()
    if role is None:
        raise Http404
    return role


def _typed(request) -> dict:
    """What was in the boxes, to show them again."""
    return {"name": request.POST.get("name", ""), "chosen": request.POST.getlist("tags")}


def _form(request, role, *, name, chosen, state="", errors=()):
    """The form to add a Role, or, given one, to change it."""
    context = {
        "role": role,
        "name": name,
        "chosen": set(chosen),
        "tags": [tag for tag in TAGS.values() if tag.name != "root"],
        "state": state,
        "errors": errors,
    }
    return render(request, "role_form.html", context)


def _loaded(role_id):
    """A Role, and what its form is to carry: its values and their versions, read together."""
    with transaction.atomic():
        role = Role.all_objects.get(pk=role_id)
        found = versions(role)
    loaded = {
        "id": str(role.pk),
        "name": role.name,
        "tags": sorted(role.tags),
        "versions": {part: found[part] and str(found[part]) for part in ("name", "tags")},
    }
    return role, loaded


def _loaded_form(request, role_id, errors=()):
    """The edit form, with what is stored now."""
    role, loaded = _loaded(role_id)
    state = signing.dumps(loaded, salt=_LOADED, compress=True)
    return _form(request, role, name=role.name, chosen=role.tags, state=state, errors=errors)


def _read_state(state, role_id) -> dict | None:
    try:
        loaded = signing.loads(state, salt=_LOADED)
    except signing.BadSignature:
        return None
    return loaded if loaded["id"] == str(role_id) else None


def _edit_posted(request, role_id):
    """An edit form has been sent.

    A deleted Role's form is never shown again, as it would show what the Role held. A real
    edit of one is still kept for whoever made it.
    """

    def gone():
        return nothing_changed(request, DELETED, reverse("role_list"))

    state = request.POST.get("state", "")
    loaded = _read_state(state, role_id)
    if loaded is None:
        if _role(role_id).deleted:
            return gone()
        return _loaded_form(request, role_id, errors=[UNREADABLE])

    def again(message_or_errors):
        role = _role(role_id)
        if role.deleted:
            return gone()
        errors = [message_or_errors] if isinstance(message_or_errors, str) else message_or_errors
        return _form(request, role, **_typed(request), state=state, errors=errors)

    form = RoleForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    name, tags = form.cleaned_data["name"], form.cleaned_data["tags"]
    # Only what was changed is sent on, or an untouched box could clash with, or undo,
    # someone else's change to it.
    values = {}
    if name != loaded["name"]:
        values["name"] = name
    if set(tags) != set(loaded["tags"]):
        values["tags"] = tags
    if not values:
        return again(UNCHANGED)
    return warn(RoleEdit(request, {"values": values, "loaded": loaded}, role_id, again=again))


class RoleCreate(Proposal):
    about = "role.create"

    def __init__(self, request, data):
        super().__init__(request, data)
        self.back = self.done = reverse("role_list")
        self.done_needs = "role.read"

    def change(self):
        save(Create(Role(name=self.data["name"], tags=self.data["tags"])), by=self.by)

    def shown(self):
        return {
            "headline": f"Add the Role “{self.data['name']}”",
            "added": listed(self.data["tags"]),
        }

    def refused(self, message):
        return _form(
            self.request,
            None,
            name=self.data["name"],
            chosen=self.data["tags"],
            errors=[message],
        )


class _OfOneRole(Proposal):
    """A change to a Role there already is."""

    def __init__(self, request, data, role_id):
        super().__init__(request, data)
        self.role_id = role_id
        self.about = f"{self.what}:{role_id}"
        self.back = reverse("edit_role", args=[role_id])
        self.done = reverse("role_list")
        self.done_needs = "role.read"

    def stored(self) -> Role:
        """The Role as the database has it: a new object each time."""
        return Role.all_objects.get(pk=self.role_id)

    def role_now(self):
        return role_shown(self.stored())


class RoleEdit(_OfOneRole):
    """`data` has the changed values, and all that the edit form was loaded with."""

    what = "role.edit"

    def __init__(self, request, data, role_id, again=None):
        super().__init__(request, data, role_id)
        self.again = again  # shows the form that was sent once more, with a message
        self.values = data["values"]
        versions_loaded = data["loaded"]["versions"]
        self.asked_from = {
            part: versions_loaded[part] and uuid.UUID(versions_loaded[part])
            for part in self.values
        }
        self.based_on = self.asked_from

    def rebase(self):
        found = versions(self.stored())
        self.based_on = {part: found[part] for part in self.values}

    def nothing_to_do(self):
        role = self.stored()
        now = {"name": role.name, "tags": sorted(role.tags)}
        if any(now[part] != value for part, value in self.values.items()):
            return ""  # if it is deleted, the change says so, and what was typed is kept
        if role.deleted:
            self.back = reverse("role_list")
            return "This Role has been deleted."
        return "The Role is already like that, so there is nothing to change."

    def change(self):
        save(Update(self.stored(), self.values, self.based_on), by=self.by)

    def keep(self):
        return save_or_keep(Update(self.stored(), self.values, self.asked_from), by=self.by)

    def shown(self):
        role = self.stored()
        name = self.values.get("name", role.name)
        tags = set(self.values.get("tags", role.tags))
        # Boxes changed by someone else too, since the form was loaded: only after `rebase`.
        theirs = [part for part in self.values if self.based_on[part] != self.asked_from[part]]
        return {
            "headline": f"Change the Role “{role.name}”",
            "overwrites": " and ".join(theirs),
            "renamed": name if name != role.name else None,
            "added": listed(tags - set(role.tags)),
            "removed": listed(set(role.tags) - tags),
        }

    def refused(self, message):
        """The form again, still holding what was typed."""
        if self.again:
            return self.again(message)
        role = self.stored()
        if role.deleted:
            return nothing_changed(self.request, message, reverse("role_list"))
        # What the first form was loaded with, not what is stored now: sent again, the
        # edit must be no newer than it was, or it could undo what was changed meanwhile.
        loaded = self.data["loaded"]
        typed = {"name": loaded["name"], "tags": loaded["tags"]} | self.values
        return _form(
            self.request,
            role,
            name=typed["name"],
            chosen=typed["tags"],
            state=signing.dumps(loaded, salt=_LOADED, compress=True),
            errors=[message],
        )


class RoleDelete(_OfOneRole):
    what = "role.delete"

    def nothing_to_do(self):
        if self.stored().deleted:
            self.back = reverse("role_list")  # its own page is gone
            return "This Role has already been deleted."
        return ""

    def change(self):
        save(Delete(self.stored()), by=self.by)

    def shown(self):
        return {"headline": f"Delete the Role “{self.stored().name}”", "deleting": True}


class RolePutBack(_OfOneRole):
    what = "role.put-back"

    def __init__(self, request, data, role_id):
        super().__init__(request, data, role_id)
        self.back = reverse("role_list")

    def nothing_to_do(self):
        role = self.stored()
        shipped = DEFAULT_ROLES.get(role.default_key)
        if (
            shipped is not None
            and not role.deleted
            and (role.name, sorted(role.tags)) == (role.default_key, sorted(shipped))
        ):
            return "This Role is already as it shipped, so there is nothing to put back."
        return ""

    def change(self):
        put_back_default(self.stored(), self.by)

    def shown(self):
        role = self.stored()
        shipped = DEFAULT_ROLES[role.default_key]
        had = set() if role.deleted else set(role.tags)
        called = role.default_key if role.deleted else role.name
        deleted = "deleted " if role.deleted else ""
        return {
            "headline": f"Put the {deleted}Role “{called}” back as it shipped",
            "renamed": role.default_key if called != role.default_key else None,
            "added": listed(shipped - had),
            "removed": listed(had - shipped),
        }
