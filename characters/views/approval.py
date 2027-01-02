"""Submitting a character, and answering it: approve, or ask for changes (§6).

The approver's page shows the sheet and its skills, and carries them, signed, so that an
answer is to what was read. Of the staff notes it shows nothing. Each answer emails the
player (characters.sheets).
"""

from django import forms
from django.shortcuts import redirect, render
from django.urls import reverse

from characters import sheets
from characters.models import Character
from characters.sheet_rules import NEEDS_CHANGES
from characters.views.common import seen, skill_rows
from core.editing import Unreadable
from core.forms import text_box, told
from core.pages import page, require
from core.save import Refusal
from core.views.warning import note_saved, nothing_changed

UNREADABLE = "This page couldn't be read, so nothing was done. Here is the character as it is now."
NOT_SUBMITTED = "This page couldn't be read, so the character wasn't submitted."
CHANGED = (
    "This character has changed since you were shown it, so nothing was done. Here it is as it "
    "is now."
)


class ChangesForm(forms.Form):
    wanted = text_box(
        "What should be changed", Character._meta.get_field("changes_wanted").max_length
    )


@page("character.list")
def submit_character(request, character_id):
    posted = request.method == "POST"
    character = seen(request, character_id, deleted_too=posted)
    require(request, "character.submit", character)
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if not posted:
        return redirect("show_character", character.pk)
    back = reverse("show_character", args=[character.pk])
    try:
        sheets.submit(character, request.POST.get("seen", ""), by=request.viewer.actor())
    except Unreadable:
        return nothing_changed(request, NOT_SUBMITTED, back)
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("show_character", character.pk)


@page("character.list")
def character_approval(request, character_id):
    posted = request.method == "POST"
    character = seen(request, character_id, deleted_too=posted)
    require(request, "character.approve", character)
    back = reverse("show_character", args=[character.pk])
    if reason := _no_answer(character):
        return nothing_changed(request, reason, back)
    if not posted:
        return _page(request, character)
    state, by = request.POST.get("seen", ""), request.viewer.actor()
    try:
        if request.POST.get("answer") == "approve":
            sheets.approve(character, state, by=by)
        else:
            form = ChangesForm(request.POST)
            if not form.is_valid():
                return _page(request, character, errors=told(form, NEEDS_CHANGES))
            sheets.ask_for_changes(character, form.cleaned_data["wanted"], state, by=by)
    except Unreadable:
        return _page(request, character, errors=[UNREADABLE])
    except sheets.Changed:
        return _page(request, character, errors=[CHANGED])
    except Refusal as refusal:
        if reason := _no_answer(Character.all_objects.get(pk=character.pk)):
            return nothing_changed(request, reason, back)
        return _page(request, character, errors=[str(refusal)])
    note_saved(request)
    return redirect("show_character", character.pk)


def _no_answer(character) -> str:
    """Why there is nothing to answer, or ""."""
    if character.deleted:
        return sheets.DELETED
    if character.npc:
        return sheets.NPC_NOT_APPROVED
    if character.approval == Character.APPROVED:
        return sheets.APPROVED_ALREADY
    if character.approval != Character.AWAITING:
        return sheets.NOT_WAITING
    return ""


def _page(request, character, errors=()):
    # Signed first, which brings the character up to date: what is shown after it is no older
    # than what is signed, so a change in between is refused rather than approved unread.
    signed = sheets.fingerprint(character)
    # Shown again after an answer that wasn't taken, the page carries the sheet as it is now.
    # So it has to say if that isn't what was read, or the next press approves it unread.
    errors = list(errors)
    if request.method == "POST" and (news := _since_read(request, character)):
        if news not in errors:
            errors.insert(0, news)
    context = {
        "character": character,
        "skills": skill_rows(request, character),
        "seen": signed,
        "wanted": request.POST.get("wanted", ""),
        "errors": errors,
    }
    return render(request, "character_approval.html", context)


def _since_read(request, character) -> str:
    """What to say of the sheet now against what was answered, or "" if it is the same."""
    try:
        same = sheets.same_as_read(character, request.POST.get("seen", ""))
    except Unreadable:
        return UNREADABLE
    return "" if same else CHANGED
