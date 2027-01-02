"""Documents (§4): the list, one document, its PDF, and the steps it takes.

A player sees of a document its title, text and PDF, and which of their own characters holds it.
Who else does, who wrote it, its status and what it replaced are for staff, on pages of their own.

Issuing, committing, replacing, taking back and deleting ask first, and carry, signed, what was
read (writing.documents.shown), so that a yes is to that. The new and edit forms work as a
character's do (characters.views.characters).
"""

import logging
import uuid

from django import forms
from django.core import signing
from django.db import DatabaseError
from django.db.models import Q
from django.db.models.functions import Lower
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.http import content_disposition_header

from characters.models import Character
from characters.views.common import UNCHANGED, UNREADABLE, as_id
from core.access import may
from core.editing import Unreadable, changed, loaded, reloaded
from core.forms import text_box, told
from core.merge import Refused, save_or_keep
from core.models import AwaitingMerge
from core.pages import page, require
from core.save import Refusal
from core.status import COMMITTED, DRAFT, ISSUED, STATUSES, WORKING
from core.views.warning import note_saved, nothing_changed, saved_just_now
from files import held, store, uploads
from writing import documents
from writing.models import LONGEST_TEXT, LONGEST_TITLE, Document, Issuance
from writing.rules import NEEDS_TITLE, NEVER_CHANGED
from writing.uploading import file_name
from writing.versions import Versions

TEXT_PARTS = ("title", "text")

MOVED = (
    "This document has changed since you opened this form, so the boxes you didn't change now "
    "show what is stored."
)
NEW_UNREADABLE = "This form couldn't be read, so no document was made. Here is what you typed."
MADE_ALREADY = (
    "A document has been made from this form already, so what is here wasn't saved. Send it "
    "again to make another."
)
DELETED_SINCE = (
    "The document made from this form has been deleted, so what is here wasn't saved. Send it "
    "again to make another."
)
# Why a document's words and PDF can't be changed.
FIXED = {
    COMMITTED: (
        "This document is committed, so it isn't changed. Someone with Committer can move it "
        "back to Working."
    ),
    ISSUED: "An issued document is never changed. To correct one, replace it with another.",
}
NOBODY_CHOSEN = "Choose at least one character."
NONE_CHOSEN = "Choose a committed document to take its place."
TOO_BIG = "That file is over 20 MB, so it wasn't saved."
NOT_A_PDF = "That isn't a PDF, so it wasn't saved."
NO_FILE = "Choose a PDF to send."
# Said as a page is shown again, if the PDF isn't the one it showed.
PDF_CHANGED = (
    "The PDF has changed since you opened this form. Open the one there now, below, before "
    "you send another."
)
PDF_GONE = "The PDF has been taken off since you opened this form, so there is none now."
NOT_SAVED = "The PDF couldn't be saved just now. Nothing was changed. Try again in a minute."
BUSY = "Too many files are being sent just now. Wait a minute, then try again."
LOST = "This document's PDF has been lost. Ask staff for another copy."
UNREADABLE_FILE = "This document's PDF couldn't be read. Tell whoever looks after the site."
_NEW = "writing.new"  # the salt of what the form for a new document carries

logger = logging.getLogger(__name__)


class DocumentForm(forms.Form):
    """What the boxes may hold. What a document may be is writing.rules's to say."""

    # A title can't be saved with a space at either end, so trimming one alters nothing stored.
    title = text_box("Title", LONGEST_TITLE, strip=True, needed=NEEDS_TITLE)
    text = text_box("Text", LONGEST_TEXT)

    def messages(self):
        return told(self, NEEDS_TITLE)


def seen(request, document_id, *, deleted_too=False) -> Document:
    """The document at this address, for whoever may read it.

    To anyone else, and of a deleted one unless `deleted_too`, answered as an address with
    nothing at it. Ask this before anything else about the document.
    """
    document = Document.all_objects.filter(pk=document_id).first()
    if document is None or not may(request.viewer, "document.read", document).allowed:
        raise Http404
    if document.deleted and not deleted_too:
        raise Http404
    require(request, "document.read", document)
    return document


def _gone(request):
    return nothing_changed(request, documents.DELETED, reverse("document_list"))


def _back(document) -> str:
    return reverse("show_document", args=[document.pk])


def _done(request, document):
    note_saved(request)
    return redirect("show_document", document.pk)


# The list and one document.


@page("document.list")
def document_list(request):
    viewer = request.viewer
    staff = may(viewer, "document.list_all").allowed
    characters = Character.objects.filter(owner=viewer.person_id)
    if not staff:  # a player never learns of an NPC
        characters = characters.filter(npc=False)
    characters = list(characters.order_by("npc", Lower("name"), "pk"))
    held_now = documents.held_by(characters)
    context = {
        "yours": [(each, held_now[each.pk]) for each in characters if each.pk in held_now],
        "groups": None,
        "saved": saved_just_now(request),
    }
    if staff:
        context |= _all_documents(viewer)
    return render(request, "documents.html", context)


def _all_documents(viewer) -> dict:
    """Every document staff may see, by status, and apart from them those that don't count."""
    found = Document.objects.filter(~Q(status=DRAFT) | Q(owner_id=viewer.person_id))
    found = list(found.defer("text").order_by(Lower("title"), "pk"))
    gone = Versions().superseded()
    headings = {DRAFT: "Your drafts", WORKING: "Working", COMMITTED: "Committed", ISSUED: "Issued"}
    groups = [
        (words, [each for each in found if each.status == status and each.pk not in gone])
        for status, words in headings.items()
    ]
    return {
        "groups": [(words, some) for words, some in groups if some],
        "superseded": [each for each in found if each.pk in gone],
    }


@page("document.list")
def show_document(request, document_id):
    document = seen(request, document_id)
    if may(request.viewer, "document.see_workings", document).allowed:
        return _show_to_staff(request, document)
    mine = Issuance.objects.filter(
        document=document.pk,
        character__owner=request.viewer.person_id,
        character__npc=False,
        character__deleted=False,
    )
    context = {
        "document": document,
        "mine": mine.select_related("character").order_by(Lower("character__name"), "pk"),
        "file": _file(document),
    }
    return render(request, "document_held.html", context)


def _show_to_staff(request, document):
    viewer = request.viewer

    def may_now(action):
        return may(viewer, action, document).allowed

    versions = Versions()
    current = versions.current(document.pk)
    if current and "old" not in request.GET:
        context = {"document": document, "current": Document.objects.get(pk=current)}
        return render(request, "document_superseded.html", context)
    takes = not current and may_now("document.take_back")
    # Signed first, which brings the document up to date with what is shown of it.
    offered = documents.shown(document) if takes else ""
    recipients = documents.holders(document)
    earlier = Document.objects.in_bulk(versions.earlier(document.pk))
    status = document.status
    context = {
        "document": document,
        "superseded": bool(current),
        "current": current and Document.objects.get(pk=current),
        "file": _file(document, old=bool(current)),
        "status": STATUSES[status],
        "earlier": [earlier[each] for each in versions.earlier(document.pk) if each in earlier],
        "counts_again": versions.counts_again(document.pk),
        "recipients": recipients,
        "seen": offered,
        "may_take_back": takes,
        "may_edit": status in (DRAFT, WORKING) and may_now("document.edit"),
        "may_share": status == DRAFT and may_now("document.edit"),
        "may_commit": status == WORKING and may_now("document.commit"),
        "may_reopen": status == COMMITTED and may_now("document.commit"),
        "may_issue": not current
        and status in (COMMITTED, ISSUED)
        and may_now("document.issue"),
        "may_replace": not current and status == ISSUED and may_now("document.replace"),
        "may_delete": may_now("document.delete"),
        "saved": saved_just_now(request),
    }
    return render(request, "document.html", context)


def _file(document, *, old=False) -> dict | None:
    """What a page says of the document's PDF: where it is, or that it is lost."""
    if document.file_id is None:
        return None
    try:
        row = store.row_of(document.file_id)
    except store.NoDatabase:
        return {"problem": UNREADABLE_FILE}
    if row is not None and row.lost_at is not None:
        return {"problem": LOST}
    address = reverse("document_file", args=[document.pk])
    return {"address": f"{address}?old=1" if old else address}


# Making and changing one.


@page("document.create")
def new_document(request):
    viewer = request.viewer
    if request.method != "POST":
        return _new_form(request, {}, _new_state(viewer))
    state = request.POST.get("state", "")

    def again(errors, state=state):
        return _new_form(request, _typed(request), state, errors)

    new = _new_id(viewer, state)
    if new is None:
        return again([NEW_UNREADABLE], _new_state(viewer))
    form = DocumentForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    document = Document(pk=new, owner_id=viewer.person_id, status=DRAFT, **form.cleaned_data)
    try:
        made = documents.create_once(document, by=viewer.actor())
    except Refusal as refusal:
        return again([str(refusal)])
    if made:  # this form has been sent before
        # With something else in the boxes, as after the Back button, it mustn't be lost.
        if any(getattr(made, name) != value for name, value in form.cleaned_data.items()):
            message = DELETED_SINCE if made.deleted else MADE_ALREADY
            return again([message], _new_state(viewer))
        if made.deleted:
            return _gone(request)
    return _done(request, document)


def _new_state(viewer) -> str:
    """What the form for a new document carries: its ID, and for whom it was chosen."""
    return signing.dumps([str(viewer.person_id), str(uuid.uuid4())], salt=_NEW)


def _new_id(viewer, state) -> uuid.UUID | None:
    """The ID the form was given, or None if this person wasn't given it."""
    try:
        person, new = signing.loads(state, salt=_NEW)
    except signing.BadSignature:
        return None
    return uuid.UUID(new) if person == str(viewer.person_id) else None


def _new_form(request, boxes, state, errors=()):
    context = {"document": None, "boxes": boxes, "state": state, "errors": errors}
    return render(request, "document_form.html", context)


@page("document.list")
def edit_document(request, document_id):
    posted = request.method == "POST"
    # A deleted one's form is never shown, but an edit of it that was sent is still kept.
    document = seen(request, document_id, deleted_too=posted)
    require(request, "document.edit", document)
    if not posted:
        return _edit_form(request, document)
    return _edit_posted(request, document)


def _edit_posted(request, document):
    def afresh(message):
        return _gone(request) if document.deleted else _edit_form(request, document, [message])

    state = request.POST.get("state", "")
    form = DocumentForm(request.POST)
    if not form.is_valid():
        if document.deleted:
            return _gone(request)
        try:
            update = changed(state, document, _typed(request))
        except Unreadable:
            return _edit_form(request, document, form.messages(), _typed(request), state)
        typed = update.values if update else ()
        return _shown_again(request, document, form.messages(), state, typed)
    try:
        update = changed(state, document, form.cleaned_data)
    except Unreadable:
        return afresh(UNREADABLE)
    if update is None:
        return afresh(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        if document.deleted:
            return _gone(request)
        return _shown_again(request, document, [str(refusal)], state, update.values)
    if isinstance(done, Refused):
        return _kept(request, document, done)
    return _done(request, document)


def _shown_again(request, document, errors, state, keep):
    """The edit page after words that weren't saved: the boxes named in `keep` as typed, and the
    rest as stored now, if any of it has changed since the form was opened.
    """
    # What is wrong may be about a box that now shows something other than is stored.
    new_state, moved = reloaded(state, document, TEXT_PARTS, keep)
    boxes = _typed(request)
    if moved:
        boxes = _stored(document) | {name: boxes[name] for name in keep}
        state, errors = new_state, [*errors, MOVED]
    return _edit_form(request, document, errors, boxes, state)


def _edit_form(request, document, errors=(), boxes=None, state=""):
    """The edit page: the words as `boxes` has them, or as stored, and the PDF."""
    if boxes is None:
        state = loaded(document, TEXT_PARTS)  # which brings it up to date, so fill in after
    file_state, since = _file_since(request, document)
    open_ = document.status in (DRAFT, WORKING)
    if since and open_:
        errors = [*errors, since]
    # What was typed is shown again even if it has since been committed, so it isn't lost.
    if boxes is None and open_:
        boxes = _stored(document)
    context = {
        "document": document,
        "boxes": boxes,
        "state": state,
        "errors": errors,
        "fixed": FIXED.get(document.status),
        "file": _file(document),
        "file_state": file_state if open_ else "",
    }
    return render(request, "document_form.html", context)


def _file_since(request, document) -> tuple[str, str]:
    """What the form to send a PDF is to carry, and, if the PDF has changed since the form that
    was sent was opened, what to say of it: the next one sent from this page would otherwise
    take the place of one its sender never saw.
    """
    try:
        sent = request.POST.get("file_state", "")
        state, moved = reloaded(sent, document, ("file_id",), ())
    except Unreadable:  # as when nothing has been sent
        return loaded(document, ("file_id",)), ""
    if not moved:
        return state, ""
    return state, PDF_CHANGED if document.file_id else PDF_GONE


def _stored(document) -> dict:
    return {name: getattr(document, name) for name in TEXT_PARTS}


def _typed(request) -> dict:
    """What was in the boxes, to show them again, with line endings as they are stored."""
    return {name: request.POST.get(name, "").replace("\r\n", "\n") for name in TEXT_PARTS}


def _kept(request, edited, refused):
    """An edit that came too late: where it is kept, and the document as it is now, if there."""
    document = Document.objects.filter(pk=edited.pk).first()
    if document and not may(request.viewer, "document.see_workings", document).allowed:
        document = None
    parts = [Document._meta.get_field(item.part).verbose_name for item in refused.awaiting]
    context = {"items": list(zip(refused.awaiting, parts)), "document": document}
    if document:
        context["file"] = _file(document)
    return render(request, "document_kept.html", context)


# The PDF.


@page("document.list")
def document_file(request, document_id):
    posted = request.method == "POST"
    if not posted and "kept" in request.GET:
        return _kept_file(request, document_id, request.GET["kept"])
    document = seen(request, document_id, deleted_too=posted)
    if posted:
        require(request, "document.edit", document)
        return _upload(request, document)
    superseded = Versions().current(document.pk)
    if superseded and "old" not in request.GET:
        return redirect("show_document", document.pk)  # which warns first
    if document.file_id is None:
        raise Http404
    # One that has been saved to a phone still says what it is.
    title = f"SUPERSEDED {document.title}" if superseded else document.title
    return _send(request, document.file_id, title, _back(document))


def _kept_file(request, document_id, item_id):
    """A PDF that was sent too late, for whoever may read that edit awaiting merge."""
    item = AwaitingMerge.objects.filter(
        pk=as_id(item_id),
        record_kind="document",
        record_id=document_id,
        part="file_id",
        settled=False,
    ).first()
    if item is None or not may(request.viewer, "awaiting_merge.read", item).allowed:
        raise Http404
    require(request, "awaiting_merge.read", item)
    if not item.submitted:
        raise Http404
    document = Document.all_objects.get(pk=document_id)
    # A title they may no longer read isn't put in the file's name.
    title = document.title if may(request.viewer, "document.read", document).allowed else ""
    return _send(request, uuid.UUID(item.submitted), title, reverse("awaiting_list"))


class _Download(HttpResponse):
    """An answer that is sending a file, which it holds with every other that sends the same."""

    def close(self):
        held.let_go(self)
        super().close()


def _send(request, file_id, title, back):
    answer = _Download(content_type="application/pdf")
    try:
        answer.content = held.hold(file_id, answer)  # the bytes themselves, not a copy
    except held.Busy:
        answer = _no_file(request, BUSY, back, status=503)
        answer["Retry-After"] = "60"
        return answer
    except store.Lost:
        return _no_file(request, LOST, back)
    except (store.Missing, store.NoDatabase):
        return _no_file(request, UNREADABLE_FILE, back)
    answer["Content-Disposition"] = content_disposition_header(False, file_name(title))
    answer["Content-Length"] = str(len(answer.content))
    add_never_cache_headers(answer)  # who may read it can change at any time
    return answer


def _no_file(request, message, back, *, status=200):
    context = {"message": message, "back": back}
    return render(request, "document_no_file.html", context, status=status)


def _upload(request, document):
    """The PDF form of the edit page: send one, or take off the one there is."""

    def refused(message):
        return _edit_form(request, document, [message])

    removing = "remove" in request.POST  # reading the form takes in the file
    if document.deleted:
        return _gone(request)
    if document.status in FIXED:
        return refused(FIXED[document.status])
    state = request.POST.get("file_state", "")
    try:
        changed(state, document, {"file_id": document.file_id})  # before anything is kept
    except Unreadable:
        return refused(UNREADABLE)
    new = None
    if not removing:
        if uploads.dropped(request):
            return refused(TOO_BIG)
        sent = request.FILES.get("pdf")
        if sent is None:
            return refused(NO_FILE)
        data = sent.read()
        if not data.startswith(b"%PDF-"):
            return refused(NOT_A_PDF)
        try:
            new = store.keep(data)  # first, and then the record that names it
        except DatabaseError as failed:
            logger.error("An uploaded file couldn't be kept (%s).", type(failed).__name__)
            return refused(NOT_SAVED)
    update = changed(state, document, {"file_id": new})
    if update is None:
        return refused(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        return _gone(request) if document.deleted else refused(str(refusal))
    if isinstance(done, Refused):
        return _kept(request, document, done)
    return _done(request, document)


# The steps. Each is asked for by a POST.


def _step(request, document_id, action):
    """(the document, None) for a step that may go on, or (it, what to answer instead)."""
    posted = request.method == "POST"
    document = seen(request, document_id, deleted_too=posted)
    require(request, action, document)
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if not posted:
        return document, redirect("show_document", document.pk)
    if document.deleted:
        return document, _gone(request)
    return document, None


def _confirm(request, heading, button, says, *, document=None, errors=(), **more):
    """A question before a step. `more` may hold `hidden`, (name, value) pairs to send on,
    `names` of characters, and `back`.
    """
    context = {
        "heading": heading,
        "button": button,
        "says": says,
        "document": document,
        "file": _file(document) if document else None,
        "errors": errors,
        "hidden": (),
        "names": (),
    } | more
    context.setdefault("back", _back(document) if document else reverse("document_list"))
    return render(request, "document_confirm.html", context)


@page("document.list")
def share_document(request, document_id):
    document, answer = _step(request, document_id, "document.edit")
    if answer:
        return answer
    if document.status != DRAFT:
        return nothing_changed(request, "This document is shared already.", _back(document))
    if "confirm" not in request.POST:
        says = ["All staff can see it at once, and it can't be made a Draft again."]
        return _confirm(
            request,
            "Share this document?",
            "Share it",
            says,
            hidden=[("confirm", "1")],
            back=_back(document),
        )
    try:
        documents.share(document, by=request.viewer.actor())
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), _back(document))
    return _done(request, document)


@page("document.list")
def commit_document(request, document_id):
    document, answer = _step(request, document_id, "document.commit")
    if answer:
        return answer
    if document.status == COMMITTED:
        return nothing_changed(request, documents.COMMITTED_ALREADY, _back(document))
    if document.status == ISSUED:
        return nothing_changed(request, NEVER_CHANGED, _back(document))
    errors = []
    if "confirm" in request.POST:
        try:
            documents.commit(document, by=request.viewer.actor(), seen=request.POST.get("seen"))
        except Unreadable:
            errors = [UNREADABLE]
        except Refusal as refusal:
            errors = [str(refusal)]
        else:
            return _done(request, document)
    shown = documents.shown(document)  # which brings it up to date
    says = [
        "A committed document isn't changed. Someone with Committer can move it back to "
        "Working until it is issued."
    ]
    return _confirm(
        request,
        "Commit this document?",
        "Commit it",
        says,
        document=document,
        errors=errors,
        hidden=[("seen", shown), ("confirm", "1")],
    )


@page("document.list")
def reopen_document(request, document_id):
    document, answer = _step(request, document_id, "document.commit")
    if answer:
        return answer
    try:
        documents.reopen(document, by=request.viewer.actor())
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), _back(document))
    return _done(request, document)


@page("document.list")
def delete_document(request, document_id):
    document, answer = _step(request, document_id, "document.delete")
    if answer:
        return answer
    versions = Versions()
    old = None
    if versions.current(document.pk) is None:  # what this replaced counts again without it
        live = Document.objects.in_bulk(versions.earlier(document.pk))
        old = next((live[each] for each in versions.earlier(document.pk) if each in live), None)
    errors = []
    if "confirm" in request.POST:
        try:
            documents.delete(document, by=request.viewer.actor(), seen=request.POST.get("seen"))
        except Unreadable:
            errors = [UNREADABLE]
        except Refusal as refusal:
            errors = [str(refusal)]
        else:
            note_saved(request)
            return redirect("show_document", old.pk) if old else redirect("document_list")
    shown = documents.shown(document)
    count = len(documents.holders(document))
    have = "1 character has it and loses" if count == 1 else f"{count} characters have it and lose"
    says = [f"{have} it." if count else "No character has it."]
    if versions.current(document.pk):
        says = ["It has been replaced, so no player sees it now."]
    if old:
        says.append(f"“{old.title}” counts again, for everyone who holds it.")
    says.append("There is no button to bring it back.")
    return _confirm(
        request,
        "Delete this document?",
        "Delete it",
        says,
        document=document,
        errors=errors,
        hidden=[("seen", shown), ("confirm", "1")],
    )


@page("document.list")
def issue_document(request, document_id):
    posted = request.method == "POST"
    document = seen(request, document_id, deleted_too=posted)
    require(request, "document.issue", document)
    if document.deleted:
        return _gone(request)
    if not posted:
        return _issue_picker(request, document)
    ids = [each for each in map(as_id, request.POST.getlist("character")) if each]
    chosen = list(Character.objects.filter(pk__in=ids).order_by(Lower("name"), "pk"))
    read = request.POST.get("seen", "")
    errors = [] if chosen else [NOBODY_CHOSEN]
    try:
        if not documents.as_shown(read, document):
            errors.append(str(documents.Changed()))
    except Unreadable:
        errors.append(UNREADABLE)
    if errors:
        return _issue_picker(request, document, errors)
    if "confirm" not in request.POST:
        says = [
            "Each of these characters gets it, and their players can read it at once. No email "
            "is sent.",
            "Once issued, it is never changed.",
        ]
        return _confirm(
            request,
            "Issue this document?",
            "Issue it",
            says,
            document=document,
            hidden=[
                *(("character", each.pk) for each in chosen),
                ("seen", read),
                ("confirm", "1"),
            ],
            names=chosen,
        )
    try:
        documents.issue(document, chosen, by=request.viewer.actor(), seen=read)
    except Refusal as refusal:
        return _issue_picker(request, document, [str(refusal)])
    return _done(request, document)


def _issue_picker(request, document, errors=()):
    shown = documents.shown(document)  # which brings it up to date
    why = ""
    if Versions().current(document.pk):
        why = documents.REPLACED
    elif document.status not in (COMMITTED, ISSUED):
        why = documents.NOT_COMMITTED
    context = {"document": document, "errors": errors, "why": why, "seen": shown}
    if not why:
        have = set(
            Issuance.objects.filter(document=document.pk).values_list("character_id", flat=True)
        )
        everyone = list(Character.objects.select_related("owner").order_by(Lower("name"), "pk"))
        active = [each for each in everyone if each.standing == Character.ACTIVE]
        context |= {
            "active": [(each, each.pk in have) for each in active],
            "others": [
                (each, each.pk in have) for each in everyone if each.standing != Character.ACTIVE
            ],
        }
    return render(request, "document_issue.html", context)


@page("document.list")
def replace_document(request, document_id):
    posted = request.method == "POST"
    old = seen(request, document_id, deleted_too=posted)
    require(request, "document.replace", old)
    if old.deleted:
        return _gone(request)
    if not posted:
        return _replace_picker(request, old)
    new = Document.objects.filter(pk=as_id(request.POST.get("new", ""))).first()
    if new and new.replaces_id == old.pk:  # the button was pressed again
        return redirect("show_document", new.pk)
    read = request.POST.get("seen", "")
    if not new or new.status != COMMITTED or new.replaces_id or new.pk == old.pk:
        errors = [NONE_CHOSEN]
        try:
            if not documents.as_shown(read, old):
                errors.append(str(documents.Changed()))
        except Unreadable:
            errors.append(UNREADABLE)
        return _replace_picker(request, old, errors)
    errors = []
    if "confirm" in request.POST:
        try:
            documents.replace(old, new, by=request.viewer.actor(), seen=read)
        except Unreadable:
            errors = [UNREADABLE]
        except Refusal as refusal:
            errors = [str(refusal)]
        else:
            return _done(request, new)
    shown = documents.shown_with(old, new)  # which brings both up to date
    says = [
        f"Everyone who has “{old.title}” gets “{new.title}” instead, at once.",
        "No email is sent.",
        f"“{new.title}” is then issued, and never changed.",
    ]
    return _confirm(
        request,
        "Replace this document?",
        "Replace it",
        says,
        document=new,
        errors=errors,
        hidden=[("new", new.pk), ("seen", shown), ("confirm", "1")],
        names=[each.character for each in documents.holders(old)],
        back=_back(old),
    )


def _replace_picker(request, old, errors=()):
    shown = documents.shown(old)  # which brings it up to date
    why = ""
    if old.status != ISSUED:
        why = documents.NOT_ISSUED
    elif Versions().current(old.pk):
        why = documents.REPLACED_ALREADY
    waiting = Document.objects.filter(status=COMMITTED, replaces=None).exclude(pk=old.pk)
    context = {
        "document": old,
        "errors": errors,
        "why": why,
        "seen": shown,
        "choices": waiting.defer("text").order_by(Lower("title"), "pk"),
    }
    return render(request, "document_replace.html", context)


@page("document.list")
def take_back_document(request, document_id):
    document, answer = _step(request, document_id, "document.take_back")
    if answer:
        return answer
    issuance = (
        Issuance.all_objects.select_related("character")
        .filter(pk=as_id(request.POST.get("issuance", "")), document=document.pk)
        .first()
    )
    if issuance is None:
        raise Http404
    if issuance.deleted and not issuance.deleted_by_parent:
        return nothing_changed(request, documents.TAKEN_ALREADY, _back(document))
    read = request.POST.get("seen", "")
    try:
        if "confirm" in request.POST:
            documents.take_back(issuance, by=request.viewer.actor(), seen=read)
            return _done(request, document)
        if not documents.as_shown(read, document):
            raise documents.Changed
    except Unreadable:
        return nothing_changed(request, UNREADABLE, _back(document))
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), _back(document))
    says = [f"“{document.title}” is taken from this character at once. No email is sent."]
    theirs = Issuance.objects.filter(
        character=issuance.character_id, document__in=Versions().earlier(document.pk)
    )
    if theirs.exists():
        says.append("The versions it replaced, which they were given, are taken back too.")
    return _confirm(
        request,
        "Take this document back?",
        "Take it back",
        says,
        hidden=[("issuance", issuance.pk), ("seen", read), ("confirm", "1")],
        names=[issuance.character],
        back=_back(document),
    )
