"""Every change on the Role and access screens goes through here: a warning, then a button.

`warn` is for a form that asks for a change. It saves nothing: it shows who would gain or lose
which tags, with a button that sends back a signed copy of what was asked (core.access_change).
`confirm` is for that button. It makes the change only if nothing behind the warning has moved,
checking and saving in one transaction, and otherwise shows things as they now are. A button
makes its change once: pressed again, it says so.

Neither asks whether the change is allowed: the view must, before it comes here, so that
someone who may not make it can't learn anything from a warning or a refusal.
"""

import hashlib

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.html import format_html
from django.utils.safestring import SafeString

from core.access import may
from core.access_change import (
    LASTS,
    fingerprint,
    password_changes,
    preview,
    read_confirmation,
    records_stand,
    sign_confirmation,
    temporary_among,
    without_app_among,
)
from core.middleware import viewer_now
from core.models import Role
from core.save import Refusal, StaleEdit
from core.tags import TAGS, Tag

CONFIRMATION = "confirmation"  # the field that the warning's button sends
_SAVED = "change_saved"  # in the session, until a page has said so
_MADE = "confirmations_made"  # in the session: what stands for the last few that made a change
_REMEMBERED = 10

CHANGED_SINCE = (
    "Someone else changed something after you were shown the warning, so nothing was changed."
)
_OLD = (
    f"That warning was shown more than {LASTS.seconds // 60} minutes ago, so nothing was "
    "changed."
)
_UNUSABLE = "That confirmation can't be used, so nothing was changed. Start again."


def listed(names) -> list[Tag]:
    """Tags with these names, to show: in the order of the registry, then any it hasn't got."""
    known = [tag for name, tag in TAGS.items() if name in names]
    return known + [Tag(name, "") for name in sorted(set(names) - TAGS.keys())]


def person_label(person_id, name: str, email: str) -> SafeString:
    """A person, as HTML. Two with the same name and no email are told apart by their IDs.

    The name and the address are each set apart, so that one written right to left can't
    move what is beside it.
    """
    name = name or "No name"
    if email:
        return format_html("<bdi>{}</bdi> (<bdi>{}</bdi>)", name, email)
    # The end of an ID is the part that differs even between those made together.
    return format_html("<bdi>{}</bdi> (no email, account ending {})", name, person_id.hex[-6:])


def role_shown(role: Role) -> dict:
    """A Role as it is stored now, to show. Nothing of a deleted one but what it shipped as."""
    if role.deleted:
        return {"deleted": True, "name": role.default_key, "tags": []}
    return {"deleted": False, "name": role.name, "tags": listed(role.tags)}


class Proposal:
    """One change that a screen asks for: how to make it, and what to say about it.

    `data` is what was asked for, as a confirmation carries it, so it must go into JSON.
    """

    about: str  # which change to which thing: a confirmation of one is no use for another
    back: str  # the address to go to instead of making it
    done: str  # and after making it
    done_needs: str  # the action that the page at `done` asks

    def __init__(self, request, data):
        self.request = request
        self.data = data

    @property
    def by(self):
        return self.request.viewer.actor()

    def rebase(self) -> None:
        """At confirming: go by what is stored now, whatever the change was asked against."""

    def nothing_to_do(self) -> str:
        """Why there is nothing to change, or ""."""
        return ""

    def change(self) -> None:
        """Make the change, loading what it changes afresh: it is made, and undone, first."""
        raise NotImplementedError

    def keep(self):
        """Keep what was typed, after `change` raised StaleEdit. Only a change that can needs it."""
        raise NotImplementedError

    def shown(self) -> dict:
        """What the warning says: "headline", and what else change_warning.html takes."""
        raise NotImplementedError

    def role_now(self) -> dict | None:
        """The Role this is about, as role_shown gives it."""
        return None

    def refused(self, message: str) -> HttpResponse:
        """What to answer when a rule says no."""
        return nothing_changed(self.request, message, self.back)


def warn(proposal: Proposal) -> HttpResponse:
    """A form has asked for a change: show what it would do. Nothing is saved.

    The one thing that is: an edit of something that has since been changed is kept for
    whoever made it (§12).
    """
    try:
        with transaction.atomic():
            if reason := proposal.nothing_to_do():
                return nothing_changed(proposal.request, reason, proposal.back)
            try:
                changes = preview(proposal.change)
            except StaleEdit:
                return _kept(proposal)
            return _warning(proposal, changes)
    except Refusal as refusal:
        return proposal.refused(str(refusal))


def confirm(request, about: str, make, *, back: str) -> HttpResponse:
    """The warning's button was pressed. `make(data)` gives the Proposal it was about."""
    found = read_confirmation(
        request.POST.get(CONFIRMATION, ""), about, by=request.viewer.person_id
    )
    if found is None:
        return nothing_changed(request, _UNUSABLE, back, status=400)
    proposal = make(found.data)
    mark = hashlib.sha256(request.POST[CONFIRMATION].encode()).hexdigest()
    try:
        # One transaction, which takes the write lock as it starts: nothing can be changed
        # between the check and the save.
        with transaction.atomic():
            if mark in _made(request):
                return _already_saved(request, proposal)
            proposal.rebase()
            if reason := proposal.nothing_to_do():
                return nothing_changed(request, f"{CHANGED_SINCE} {reason}", proposal.back)
            try:
                changes = preview(proposal.change)
                same = fingerprint(changes) == found.fingerprint
                if same and not found.expired:
                    proposal.change()
                    _remember(request, mark)
                    return _saved(request, proposal)
                why = _OLD if same else CHANGED_SINCE
                return _warning(proposal, changes, why=why, then=found.fingerprint)
            except StaleEdit:
                return _kept(proposal)
    except Refusal as refusal:
        if not records_stand(found.fingerprint):
            return proposal.refused(f"{CHANGED_SINCE} {refusal}")
        return proposal.refused(str(refusal))


def _made(request) -> list[str]:
    """What stands for the confirmations that have made their change, for this sign-in.

    Read from the database, as another request of the same sign-in may have added to it
    since this one read its session: a second press of a button, waiting for the first.
    """
    stored = request.session.__class__(request.session.session_key).load()
    return stored.get(_MADE, [])


def _remember(request, mark: str) -> None:
    """Note that this confirmation's change has been made, in the change's own transaction."""
    request.session[_MADE] = [*_made(request), mark][-_REMEMBERED:]
    # Stored now and not only as the request ends, so that whoever is waiting to make a
    # change finds it. A session ended meanwhile is not stored again.
    if request.session.exists(request.session.session_key):
        request.session.save()


def _saved(request, proposal) -> HttpResponse:
    """What to answer once the change is made."""
    viewer = viewer_now(request)
    if may(viewer, proposal.done_needs).allowed:
        request.session[_SAVED] = True
        return redirect(proposal.done)
    request.viewer = viewer  # so that the header offers only what is still open
    context = {"message": "The change was saved.", "gone": True}
    return render(request, "change_saved.html", context)


def _already_saved(request, proposal) -> HttpResponse:
    # This request's copy of the session is saved as it ends, over what is stored now.
    request.session[_MADE] = _made(request)
    request.session.pop(_SAVED, None)  # said here instead
    message = (
        "This change was already saved, so nothing more was done this time. "
        "It may have been changed again since."
    )
    return render(request, "change_saved.html", {"message": message, "on": proposal.done})


def note_saved(request) -> None:
    """Have the page a change redirects to say that it was saved."""
    request.session[_SAVED] = True


def saved_just_now(request) -> bool:
    """Whether to say that a change was saved. Says so once."""
    return request.method == "GET" and request.session.pop(_SAVED, False)


def nothing_changed(request, message: str, back: str, *, status: int = 200) -> HttpResponse:
    context = {"message": message, "back": back}
    return render(request, "change_message.html", context, status=status)


def _warning(proposal, changes, why="", then=""):
    """`then` is the fingerprint of the warning whose button was pressed, if one was."""
    request = proposal.request
    ids = [each.person_id for each in changes]
    accounts = get_user_model().all_objects.filter(pk__in=ids)
    who = {pk: (name, email) for pk, name, email in accounts.values_list("pk", "name", "email")}
    temporary = temporary_among(changes)
    without_app = without_app_among(changes)
    repassworded = password_changes(then, changes) if then else frozenset()
    # An action and a page of the people app's, which core names but doesn't import.
    may_reset = may(request.viewer, "person.reset_sign_in").allowed
    could_switch = not may_reset and may(request.viewer, "person.enter_root_mode").allowed
    people = [
        {
            "id": each.person_id,
            "name": who.get(each.person_id, ("", ""))[0],
            "label": person_label(each.person_id, *who.get(each.person_id, ("", ""))),
            "you": each.person_id == request.viewer.person_id,
            "temporary": each.person_id in temporary,
            "no_app": each.person_id in without_app,
            "gained": each.gained,
            "lost": each.lost,
        }
        for each in changes
    ]
    # Those who lose something first.
    people.sort(key=lambda row: (not row["lost"], row["name"].casefold(), row["label"]))
    token = sign_confirmation(
        proposal.about,
        proposal.data,
        by=request.viewer.person_id,
        fingerprint=fingerprint(changes),
    )
    context = proposal.shown() | {
        "why": why,
        "may_reset": may_reset,
        "could_switch": could_switch,
        "repassworded": [row["label"] for row in people if row["id"] in repassworded],
        "role_now": proposal.role_now(),
        "people": people,
        "losing": sum(1 for row in people if row["lost"]),
        "token": token,
        "back": proposal.back,
    }
    return render(request, "change_warning.html", context)


def _kept(proposal):
    context = {
        "items": proposal.keep().awaiting,
        "role_now": proposal.role_now(),
        "back": proposal.back,
    }
    return render(proposal.request, "change_kept.html", context)
