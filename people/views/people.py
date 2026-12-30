"""Accounts set up by staff: the list of people, adding one, temporary passwords, and
resetting someone's sign-in (§15).

The rules about who may get a temporary password, and whose sign-in may be reset, are in
people.temporary, and hold here as anywhere. A temporary password is sent only in the answer
to the form that made it: never in an address, a cookie or the session, and no page shows it
again.
"""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.access import NeedsTags, declare, may, refused_reading
from core.names import folded
from core.pages import page
from core.save import Refusal
from people.forms import AccountForm
from people.hashing import Busy
from people.models import Person
from people.temporary import (
    create_account,
    password_seen,
    reset_sign_in,
    set_temporary_password,
    why_not_reset,
    why_not_temporary,
)

declare("person.list", NeedsTags("Staff"), "see the list of people")
declare("person.read", NeedsTags("Staff"), "see who someone is")
# Contact details are how to reach someone, and any staff may read them. Emergency contacts
# must also be marked medical=True (core.records.Part), or all staff would see them.
declare("person.read_contact", NeedsTags("Staff"), "see how to reach someone")
# Adding an account, setting a temporary password and resetting a sign-in are declared in
# people.temporary.


@page("person.list", during_setup=True)
def people_list(request):
    ordered = sorted(
        Person.objects.all(), key=lambda each: (folded(each.name), each.email, str(each.pk))
    )
    context = {
        "people": [_who(request.viewer, person) for person in ordered],
        "may_set": may(request.viewer, "person.set_temporary_password").allowed,
        "may_reset": may(request.viewer, "person.reset_sign_in").allowed,
    }
    return render(request, "people_list.html", context)


@sensitive_variables()
@sensitive_post_parameters("name", "email")
@never_cache
@page("person.create", during_setup=True)
def add_account(request):
    form = AccountForm(request.POST if request.method == "POST" else None)
    status = 200
    if form.is_valid():
        try:
            person, password = create_account(**form.cleaned_data, by=request.viewer.actor())
        except Refusal as refusal:
            form.add_error(None, str(refusal))
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
        else:
            # Whoever typed the name and email may be shown them back.
            who = _shown(person, person.name, person.email)
            return _password_page(request, who, password, made=True)
    return render(request, "add_account.html", {"form": form}, status=status)


@sensitive_variables()
@never_cache
@page("person.set_temporary_password", during_setup=True)
def temporary_password(request, person_id):
    person = Person.all_objects.filter(pk=person_id).first()
    if person is None:
        raise Http404
    by = request.viewer.actor()
    # Nothing is said of who a deleted account was.
    who = None if person.deleted else _who(request.viewer, person)
    error, status = "", 200
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method == "POST":
        try:
            password = set_temporary_password(person, by, seen=request.POST.get("seen", ""))
        except Refusal as refusal:
            error = str(refusal)
        except Busy as busy:
            error, status = str(busy), 503
        else:
            return _password_page(request, who, password, made=False)
        # It may have been deleted while the password was being hashed.
        person = Person.all_objects.filter(pk=person_id).first()
        if person is None:
            raise Http404
        if person.deleted:
            who = None
    why_not = why_not_temporary(person, by)
    context = {
        "who": who,
        "person_id": person.pk,
        "why_not": why_not,
        "error": "" if why_not else error,
        "seen": "" if why_not else password_seen(person),
        "may_list": may(request.viewer, "person.list").allowed,
    }
    return render(request, "temporary_password.html", context, status=status)


@sensitive_variables()
@never_cache
@page("person.reset_sign_in", during_setup=True)
def reset_sign_in_page(request, person_id):
    person = Person.all_objects.filter(pk=person_id).first()
    if person is None:
        raise Http404
    by = request.viewer.actor()
    # Nothing is said of who a deleted account was.
    who = None if person.deleted else _who(request.viewer, person)
    context = {"person_id": person.pk, "may_list": may(request.viewer, "person.list").allowed}
    error, status = "", 200
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method == "POST":
        try:
            password = reset_sign_in(person, by, seen=request.POST.get("seen", ""))
        except Refusal as refusal:
            error = str(refusal)
        except Busy as busy:
            error, status = str(busy), 503
        else:
            context |= {"who": who, "password": password}
            return render(request, "reset_sign_in.html", context)
        # It may have been deleted while the password was being hashed.
        person = Person.all_objects.filter(pk=person_id).first()
        if person is None:
            raise Http404
        if person.deleted:
            who = None
    why_not = why_not_reset(person, by)
    context |= {
        "who": who,
        "why_not": why_not,
        "error": "" if why_not else error,
        "seen": "" if why_not else password_seen(person),
    }
    return render(request, "reset_sign_in.html", context, status=status)


@sensitive_variables()
def _password_page(request, who, password, *, made):
    """The one page that shows a temporary password."""
    context = {
        "who": who,
        "password": password,
        "made": made,
        "may_list": may(request.viewer, "person.list").allowed,
    }
    return render(request, "temporary_password_shown.html", context)


def _shown(person, name: str, email: str) -> dict:
    """An account to show by name, as _who.html takes it."""
    return {
        "pk": person.pk,
        # As core.views.warning tells apart those with no email.
        "ending": person.pk.hex[-6:],
        "known": True,
        "name": name or "No name",
        "email": email,
        "no_email": not person.email,
    }


def _who(viewer, person) -> dict:
    """What `viewer` may be told of who this account is."""
    if not may(viewer, "person.read", person).allowed:
        return {"pk": person.pk, "ending": person.pk.hex[-6:], "known": False}
    hidden = refused_reading(viewer, "person", "email", person)
    return _shown(person, person.name, "" if hidden else person.email)
