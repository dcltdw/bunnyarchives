"""Characters: the list, one sheet, making and changing one, and deleting (§6).

The list is of PCs. NPCs have one of their own (npcs.py), and are made by staff with the same
form. What the sheet offers to move a character or hand it over goes to views/standing.py.

Deleting asks first. The form for a new character carries, signed, the ID it will have, so that
sending it twice makes one. The edit form carries, signed, what it was loaded with, so that an edit
to a box that someone else has changed since is kept as Awaiting Merge (§12). It holds the
parts of the sheet alone, which are the same for the player and for staff.
"""

import uuid

from django import forms
from django.core import signing
from django.db.models.functions import Lower
from django.shortcuts import redirect, render
from django.urls import reverse

from characters import sheets, standing
from characters.models import Character
from characters.sheet_rules import (
    NEEDS_NAME,
    ONLY_SPECULATIVE,
    PLAYER_RETIRED,
    STAFF_RETIRED,
    active_already,
    active_of,
)
from characters.views.common import (
    UNCHANGED,
    UNREADABLE,
    list_of,
    over_cap,
    over_caps,
    seen,
    skill_rows,
    staff_choices,
)
from core.access import may
from core.editing import Unreadable, changed, loaded, reloaded
from core.forms import text_box, told
from core.merge import Refused, save_or_keep
from core.pages import page, require
from core.save import Refusal
from core.views.warning import note_saved, nothing_changed, saved_just_now

MOVED = (
    "This sheet has changed since you opened this form, so the boxes you didn't change now "
    "show what is stored."
)
NEW_UNREADABLE = "This form couldn't be read, so no character was made. Here is what you typed."
MADE_ALREADY = (
    "A character has been made from this form already, so what is here wasn't saved. Send it "
    "again to make another."
)
DELETED_SINCE = (
    "The character made from this form has been deleted, so what is here wasn't saved. Send it "
    "again to make another."
)
# The salts of what the forms for a new character carry. Of two kinds, so that neither form
# takes the other's: an old NPC's would tell someone who is staff no longer that it is there.
_NEW, _NEW_NPC = "characters.new", "characters.new-npc"


def _box(part, label, **options):
    return text_box(label, Character._meta.get_field(part).max_length, **options)


class SheetForm(forms.Form):
    """What the boxes may hold. What a sheet may be is characters.sheet_rules's to say."""

    # A name can't be saved with a space at either end, so trimming one alters nothing stored.
    name = _box("name", "Name", strip=True, needed=NEEDS_NAME)
    pronouns = _box("pronouns", "Pronouns", strip=True)
    background = _box("background", "Background")
    long_term_goals = _box("long_term_goals", "Long-term goals")
    short_term_goals = _box("short_term_goals", "Short-term goals")
    notes = _box("notes", "Open notes")

    def messages(self):
        return told(self, NEEDS_NAME)


PARTS = sheets.SHEET


@page("character.list")
def character_list(request):
    viewer = request.viewer
    # NPCs have pages of their own.
    pcs = Character.objects.filter(npc=False).select_related("owner")
    everyones = None
    if may(viewer, "character.list_all").allowed:
        everyones = sorted(
            pcs.order_by(Lower("name"), "pk"),
            key=lambda each: each.approval != Character.AWAITING,  # which keeps the order
        )
    mine = list(pcs.filter(owner=viewer.person_id).order_by(Lower("name"), "pk"))
    over = over_caps(request, [*mine, *(everyones or [])])
    context = {
        "mine": [_item(each, over) for each in mine],
        "everyones": None if everyones is None else [_item(each, over) for each in everyones],
        "saved": saved_just_now(request),
    }
    return render(request, "character_list.html", context)


def _item(character, over) -> dict:
    return {"character": character, "over": over.get(character.pk, ""), **_words(character)}


def _words(character) -> dict:
    return {
        "standing": Character.STANDINGS[character.standing],
        "approval": "" if character.npc else Character.APPROVALS[character.approval],
    }


@page("character.list")
def show_character(request, character_id):
    character = seen(request, character_id)
    viewer = request.viewer
    mine = character.owner_id == viewer.person_id
    # Signed first, which brings the character up to date: what is shown of it is no older than
    # what the Submit button carries.
    offered = sheets.submission(character) if mine else ""
    moves = standing.shown(character)
    owned = standing.shown_owner(character) if character.npc else ""
    waiting = character.approval == Character.AWAITING
    unsent = character.approval in (Character.NOT_SUBMITTED, Character.CHANGES_REQUESTED)
    context = _sheet(request, character) | {
        "saved": saved_just_now(request),
        "may_edit": may(viewer, "character.edit", character).allowed,
        "may_submit": mine and unsent and not character.npc,
        "moves": moves,
        "again": character.approval == Character.CHANGES_REQUESTED,
        "seen": offered,
        "may_approve": waiting and may(viewer, "character.approve").allowed,
        # The link is there whatever the notes hold.
        "may_read_notes": may(viewer, "staff_notes.read").allowed,
        "may_delete": character.standing == Character.SPECULATIVE
        and may(viewer, "character.delete", character).allowed,
    }
    if character.npc:  # only staff get this far
        context |= {
            "standings": Character.STANDINGS.items(),
            "owned": owned,
            "staff": staff_choices(other_than=character.owner_id),
        }
    else:
        context |= _play(request, character)
    return render(request, "character.html", context)


def _play(request, character) -> dict:
    """What a PC's sheet offers of putting it in play, or taking it out, and says instead."""
    viewer = request.viewer
    mine = character.owner_id == viewer.person_id

    def may_now(action):
        return may(viewer, action, character).allowed

    found = {}
    if character.standing == Character.ACTIVE:
        found["may_retire"] = may_now("character.retire")
        return found
    if character.standing == Character.SPECULATIVE:
        approved = character.approval == Character.APPROVED
        button = "may_activate" if approved and may_now("character.activate") else ""
    else:
        button = "may_bring_back" if may_now("character.bring_back") else ""
        # Why there is none, for those who might look for it.
        if not button and may_now("character.retire"):
            found["held_back"] = STAFF_RETIRED if character.retired_by_staff else PLAYER_RETIRED
    if button:
        if other := active_of(character.owner_id, other_than=character.pk):
            found["held_back"] = active_already(other, yours=mine)
        else:
            found[button] = True
    return found


def _sheet(request, character) -> dict:
    """What _sheet.html shows of a character to whoever is asking."""
    return {
        "character": character,
        "skills": skill_rows(request, character),
        "over": over_cap(request, character),
        **_words(character),
    }


@page("character.create")
def new_character(request):
    return _new(request, npc=False)


@page("character.create_npc")
def new_npc(request):
    return _new(request, npc=True)


def _new(request, *, npc):
    viewer = request.viewer
    salt = _NEW_NPC if npc else _NEW
    if request.method != "POST":
        return _form(request, None, {}, state=_new_state(viewer, salt), npc=npc)
    state = request.POST.get("state", "")

    def again(errors, state=state):
        return _form(request, None, _typed(request), state=state, errors=errors, npc=npc)

    new = _new_id(viewer, state, salt)
    if new is None:
        return again([NEW_UNREADABLE], _new_state(viewer, salt))
    form = SheetForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    character = Character(pk=new, owner_id=viewer.person_id, npc=npc, **form.cleaned_data)
    try:
        made = sheets.create_once(character, by=viewer.actor())
    except Refusal as refusal:
        return again([str(refusal)])
    if made:  # this form has been sent before
        # With something else in the boxes, as after the Back button, it mustn't be lost.
        if any(getattr(made, name) != value for name, value in form.cleaned_data.items()):
            message = DELETED_SINCE if made.deleted else MADE_ALREADY
            return again([message], _new_state(viewer, salt))
        if made.deleted:
            return nothing_changed(request, sheets.DELETED, list_of(npc))
    note_saved(request)
    return redirect("show_character", new)


def _new_state(viewer, salt) -> str:
    """What the form for a new character carries: its ID, and for whom it was chosen."""
    return signing.dumps([str(viewer.person_id), str(uuid.uuid4())], salt=salt)


def _new_id(viewer, state, salt) -> uuid.UUID | None:
    """The ID the form was given, or None if this person wasn't given it."""
    try:
        person, new = signing.loads(state, salt=salt)
    except signing.BadSignature:
        return None
    return uuid.UUID(new) if person == str(viewer.person_id) else None


@page("character.list")
def edit_character(request, character_id):
    posted = request.method == "POST"
    # A deleted one's form is never shown, but an edit of it that was sent is still kept.
    character = seen(request, character_id, deleted_too=posted)
    require(request, "character.edit", character)
    if not posted:
        return _loaded_form(request, character)
    return _edit_posted(request, character)


def _edit_posted(request, character):
    def gone():
        return nothing_changed(request, sheets.DELETED, list_of(character.npc))

    def afresh(message):
        return gone() if character.deleted else _loaded_form(request, character, [message])

    def shown_again(errors, keep):
        """The form with the boxes named in `keep` as typed, and the rest as stored now, if any
        of the sheet has changed since the form was opened.
        """
        # What is wrong may be about a box that now shows something other than is stored.
        new_state, moved = reloaded(state, character, PARTS, keep)
        boxes, sent = _typed(request), state
        if moved:
            boxes = _stored(character) | {name: boxes[name] for name in keep}
            sent, errors = new_state, [*errors, MOVED]
        return _form(request, character, boxes, state=sent, errors=errors)

    state = request.POST.get("state", "")
    form = SheetForm(request.POST)
    if not form.is_valid():
        if character.deleted:
            return gone()
        try:
            update = changed(state, character, _typed(request))
        except Unreadable:
            return _form(request, character, _typed(request), state=state, errors=form.messages())
        return shown_again(form.messages(), update.values if update else ())
    try:
        update = changed(state, character, form.cleaned_data)
    except Unreadable:
        return afresh(UNREADABLE)
    if update is None:
        return afresh(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        if character.deleted:
            return gone()
        return shown_again([str(refusal)], update.values)
    if isinstance(done, Refused):
        return _kept(request, character, done)
    note_saved(request)
    return redirect("show_character", character.pk)


def _kept(request, edited, refused):
    character = Character.objects.select_related("owner").filter(pk=edited.pk).first()
    parts = [Character._meta.get_field(item.part).verbose_name for item in refused.awaiting]
    context = {"items": list(zip(refused.awaiting, parts)), "npc": edited.npc}
    if character:  # not if it was deleted meanwhile
        context["character"] = character
    return render(request, "character_kept.html", context)


@page("character.list")
def delete_character(request, character_id):
    character = seen(request, character_id, deleted_too=request.method == "POST")
    require(request, "character.delete", character)
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("show_character", character.pk)
    back = reverse("show_character", args=[character.pk])
    if character.deleted:
        return nothing_changed(request, sheets.DELETED, list_of(character.npc))
    if character.standing != Character.SPECULATIVE:
        return nothing_changed(request, ONLY_SPECULATIVE, back)
    if "confirm" not in request.POST:
        return render(request, "character_delete.html", {"character": character})
    try:
        sheets.delete(character, by=request.viewer.actor())
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect(list_of(character.npc))


def _loaded_form(request, character, errors=()):
    """The edit form, with what is stored now."""
    state = loaded(character, PARTS)  # which brings it up to date, so fill in the boxes after
    return _form(request, character, _stored(character), state=state, errors=errors)


def _stored(character) -> dict:
    return {name: getattr(character, name) for name in PARTS}


def _typed(request) -> dict:
    """What was in the boxes, to show them again, with line endings as they are stored."""
    return {name: request.POST.get(name, "").replace("\r\n", "\n") for name in PARTS}


def _form(request, character, boxes, *, state="", errors=(), npc=False):
    """The form to make a character, an NPC with `npc`, or, given one, to change it."""
    context = {
        "character": character,
        "boxes": boxes,
        "state": state,
        "errors": errors,
        "npc": character.npc if character else npc,
    }
    return render(request, "character_form.html", context)
