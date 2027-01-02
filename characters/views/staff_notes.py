"""A character's staff notes, on a page of their own that only staff have.

Its player is told there is nothing at the address, whether there are notes or not, and of a
character of their own as of any other. Nothing of the notes is on any other page.
"""

from django import forms
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from characters import sheets
from characters.models import StaffNotes
from characters.views.common import UNCHANGED, UNREADABLE, seen
from core.access import may
from core.editing import Unreadable, changed, loaded, reloaded
from core.forms import text_box, told
from core.merge import Refused, save_or_keep
from core.pages import page, require
from core.save import Refusal
from core.views.warning import note_saved, nothing_changed, saved_just_now


class NotesForm(forms.Form):
    text = text_box("Staff notes", StaffNotes._meta.get_field("text").max_length)


PARTS = ("text",)


@page("character.list")
def staff_notes(request, character_id):
    if not may(request.viewer, "staff_notes.read").allowed:  # before anything is looked up
        raise Http404
    posted = request.method == "POST"
    character = seen(request, character_id, deleted_too=posted)
    # One that was deleted with its character is still found, to keep an edit of it.
    notes = StaffNotes.all_objects.get(character=character)
    require(request, "staff_notes.read", notes)
    if not posted:
        return _loaded_form(request, character, notes)
    require(request, "staff_notes.edit", notes)
    return _posted(request, character, notes)


def _posted(request, character, notes):
    def gone():
        return nothing_changed(request, sheets.DELETED, reverse("character_list"))

    def afresh(message):
        return gone() if notes.deleted else _loaded_form(request, character, notes, [message])

    state, typed = request.POST.get("state", ""), request.POST.get("text", "")
    form = NotesForm(request.POST)
    if not form.is_valid():
        if notes.deleted:
            return gone()
        return _form(request, character, typed, state, told(form, ""))
    try:
        update = changed(state, notes, form.cleaned_data)
    except Unreadable:
        return afresh(UNREADABLE)
    if update is None:
        return afresh(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        if notes.deleted:
            return gone()
        new_state, _ = reloaded(state, notes, PARTS, PARTS)
        return _form(request, character, typed, new_state, [str(refusal)])
    if isinstance(done, Refused):
        return _kept(request, character, done)
    note_saved(request)
    return redirect("staff_notes", character.pk)


def _kept(request, character, refused):
    now = StaffNotes.objects.filter(character=character).first()  # None if deleted meanwhile
    context = {"character": character, "items": refused.awaiting, "notes": now}
    return render(request, "staff_notes_kept.html", context)


def _loaded_form(request, character, notes, errors=()):
    state = loaded(notes, PARTS)  # which brings them up to date, so fill in the box after
    return _form(request, character, notes.text, state, errors)


def _form(request, character, text, state, errors):
    context = {
        "character": character,
        "text": text,
        "state": state,
        "errors": errors,
        "saved": saved_just_now(request),
    }
    return render(request, "staff_notes.html", context)
