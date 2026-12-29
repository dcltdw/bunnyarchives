"""Who holds which Roles and tags, and giving and taking them away (§15).

Every change goes through the access-change warning (core/views/warning.py). Who may give and
take away root, and how many may hold it, are core.grants's rules and hold here as anywhere.
That root isn't offered outside root mode is only so that nobody is offered a refusal.

Names and email addresses are shown to whoever may see these pages: names can be blank or
shared. Deleted accounts are not offered.
"""

import uuid

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.html import format_html

from core.access import NeedsTags, declare
from core.grants import give, remove_all_staff_access, tags_of, take_away
from core.models import Grant, Role
from core.names import folded
from core.pages import page
from core.tags import TAGS
from core.views.warning import (
    CONFIRMATION,
    Proposal,
    confirm,
    listed,
    nothing_changed,
    person_label,
    role_shown,
    saved_just_now,
    warn,
)
from people.models import Person

declare("grant.read", NeedsTags("TagAdmin"), "see who has which Roles and tags")
declare("grant.create", NeedsTags("TagAdmin"), "give someone a Role or a tag")
declare("grant.edit", NeedsTags("TagAdmin"), "take a Role or tag away")

_DELETED = "That account has been deleted, so there is nothing to change."


class GiveForm(forms.Form):
    """One thing to give. "root" is let through: core.grants says who may give it."""

    role = forms.UUIDField(required=False)
    tag = forms.ChoiceField(required=False, choices=[("", ""), *((name, name) for name in TAGS)])

    def clean(self):
        cleaned = super().clean()
        if not self.errors:
            if not (cleaned["role"] or cleaned["tag"]):
                raise ValidationError("Choose a Role or a tag to give.")
            if cleaned["role"] and cleaned["tag"]:
                raise ValidationError("Choose one thing to give: a Role or a tag, not both.")
        return cleaned


@page("grant.read", during_setup=True)
def access_list(request):
    accounts = Person.objects.values_list("pk", "name", "email")
    ordered = sorted(accounts, key=lambda row: (folded(row[1]), row[2], str(row[0])))
    context = {"people": [(row[0], person_label(*row)) for row in ordered]}
    return render(request, "access_list.html", context)


@page("grant.read", during_setup=True)
def person_access(request, person_id):
    person = Person.objects.filter(pk=person_id).first()
    if person is None:
        raise Http404
    grants = Grant.objects.filter(person_id=person.pk, removed_at=None).select_related("role")
    # Two grants of the same thing are shown once, and are taken away together.
    roles, singles = {}, {}
    for grant in grants.order_by("created_at", "pk"):
        if grant.role is None:
            singles.setdefault(grant.tag, grant)
        else:
            roles.setdefault(grant.role_id, grant)
    root_mode = request.viewer.root_mode
    live = sorted(Role.objects.exclude(pk__in=roles), key=lambda role: folded(role.name))
    context = {
        "person": person,
        "ending": person.pk.hex[-6:],  # as person_label tells apart those with no email
        "roles": [(grant, role_shown(grant.role)) for grant in roles.values()],
        "singles": [(grant, listed([name])[0]) for name, grant in singles.items()],
        "now": listed(tags_of(person.pk)),
        "give_roles": live,
        "give_tags": [
            tag
            for name, tag in TAGS.items()
            if name not in singles and (name != "root" or root_mode)
        ],
        "anything_to_remove": bool(roles) or bool(singles.keys() - {"root"}),
        "saved": saved_just_now(request),
    }
    return render(request, "access_person.html", context)


@page("grant.create", during_setup=True)
def give_access(request, person_id):
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("person_access", person_id)
    _account(person_id)
    back = reverse("person_access", args=[person_id])
    about = f"grant.create:{person_id}"

    def make(data):
        return Give(request, data, person_id, about)

    if CONFIRMATION in request.POST:
        return confirm(request, about, make, back=back)
    form = GiveForm(request.POST)
    if not form.is_valid():
        told = " ".join(message for errors in form.errors.values() for message in errors)
        return nothing_changed(request, told, back)
    role = form.cleaned_data["role"]
    return warn(make({"role": str(role) if role else "", "tag": form.cleaned_data["tag"]}))


@page("grant.edit", during_setup=True)
def take_away_access(request, person_id, grant_id):
    if request.method != "POST":
        return redirect("person_access", person_id)
    _account(person_id)
    if not Grant.all_objects.filter(pk=grant_id, person_id=person_id).exists():
        raise Http404
    about = f"grant.take-away:{person_id}:{grant_id}"

    def make(data):
        return TakeAway(request, data, person_id, about, grant_id)

    if CONFIRMATION in request.POST:
        return confirm(request, about, make, back=reverse("person_access", args=[person_id]))
    return warn(make({}))


@page("grant.edit", during_setup=True)
def remove_access(request, person_id):
    if request.method != "POST":
        return redirect("person_access", person_id)
    _account(person_id)
    about = f"grant.remove-all:{person_id}"

    def make(data):
        return RemoveAll(request, data, person_id, about)

    if CONFIRMATION in request.POST:
        return confirm(request, about, make, back=reverse("person_access", args=[person_id]))
    return warn(make({}))


def _account(person_id) -> Person:
    """The account with this ID, deleted or not: one deleted since its page was shown is
    told so. Only after permission has been asked.
    """
    person = Person.all_objects.filter(pk=person_id).first()
    if person is None:
        raise Http404
    return person


class _OfOnePerson(Proposal):
    """A change to what one person holds."""

    def __init__(self, request, data, person_id, about):
        super().__init__(request, data)
        self.person_id = person_id
        self.about = about
        self.back = self.done = reverse("person_access", args=[person_id])
        self.done_needs = "grant.read"

    def person(self) -> Person:
        return _account(self.person_id)

    def who(self) -> str:
        person = self.person()
        return person_label(person.pk, person.name, person.email)

    def in_force(self):
        return Grant.objects.filter(person_id=self.person_id, removed_at=None)

    def nothing_to_do(self):
        if self.person().deleted:
            self.back = reverse("access_list")
            return _DELETED
        return ""


class Give(_OfOnePerson):
    """`data` is {"role": an ID or "", "tag": a name or ""}: one of the two."""

    def role_id(self):
        return uuid.UUID(self.data["role"]) if self.data["role"] else None

    def nothing_to_do(self):
        if reason := super().nothing_to_do():
            return reason
        if self.in_force().filter(role_id=self.role_id(), tag=self.data["tag"]).exists():
            return "They already have it, so there is nothing to give."
        return ""

    def change(self):
        role = self.role_id()
        # give() only needs the Role's ID, and says if there is no such Role now.
        what = {"role": Role(id=role)} if role else {"tag": self.data["tag"]}
        give(self.person_id, by=self.by, **what)

    def role_now(self):
        role = self.role_id()
        return role_shown(Role.all_objects.get(pk=role)) if role else None

    def shown(self):
        if role := self.role_now():
            return {"headline": format_html("Give {} the Role “{}”", self.who(), role["name"])}
        tag = self.data["tag"]
        return {"headline": format_html("Give {} the tag {}", self.who(), tag), "tag": TAGS[tag]}


class TakeAway(_OfOnePerson):
    def __init__(self, request, data, person_id, about, grant_id):
        super().__init__(request, data, person_id, about)
        self.grant_id = grant_id

    def grant(self) -> Grant:
        return Grant.all_objects.select_related("role").get(pk=self.grant_id)

    def nothing_to_do(self):
        if reason := super().nothing_to_do():
            return reason
        grant = self.grant()
        if not self.in_force().filter(role_id=grant.role_id, tag=grant.tag).exists():
            return "It has already been taken away."
        return ""

    def change(self):
        take_away(self.grant(), by=self.by)

    def role_now(self):
        role = self.grant().role
        return role_shown(role) if role else None

    def shown(self):
        grant = self.grant()
        if grant.role is None:
            headline = format_html("Take the tag {} away from {}", grant.tag, self.who())
            return {"headline": headline, "tag": listed([grant.tag])[0]}
        role = role_shown(grant.role)
        called = "a deleted Role" if role["deleted"] else f"the Role “{role['name']}”"
        return {"headline": format_html("Take {} away from {}", called, self.who())}


class RemoveAll(_OfOnePerson):
    def nothing_to_do(self):
        if reason := super().nothing_to_do():
            return reason
        if not self.in_force().exclude(tag="root").exists():
            return "They hold nothing this would take away."
        return ""

    def change(self):
        remove_all_staff_access(self.person_id, by=self.by)

    def shown(self):
        taken = {}
        grants = self.in_force().exclude(tag="root").select_related("role")
        for grant in grants.order_by("created_at", "pk"):
            if grant.role is None:
                taken[grant.tag] = f"the tag {grant.tag}"
            else:
                role = role_shown(grant.role)
                taken[grant.role_id] = (
                    "a deleted Role" if role["deleted"] else f"the Role “{role['name']}”"
                )
        return {
            "headline": format_html("Remove all staff access from {}", self.who()),
            "taken": list(taken.values()),
        }
