"""What a document and an issuance may be, checked after every save, however it was saved.

Unlike the pages of most records, these hold who may make each change as well: a step taken
by someone who may not is refused here too. Nothing holds the program itself, which repeats
deletions after a restore. The steps are in writing.documents.
"""

from django.core.exceptions import ValidationError

from characters.models import Character
from core.access import Viewer, may
from core.grants import tags_of
from core.names import check_name
from core.save import SYSTEM, Create, Delete, Purge, Refusal, Restore, Update, after_save, save
from core.status import COMMITTED, DRAFT, ISSUED, WORKING
from core.tags import NEEDS_SECOND_STEP
from writing.documents import CONTENT, NOT_COMMITTED, REPLACED
from writing.models import Document, Issuance
from writing.versions import Versions

# The steps a document takes. From Issued there is none.
STEPS = {DRAFT: {WORKING}, WORKING: {COMMITTED}, COMMITTED: {WORKING, ISSUED}}

NEEDS_TITLE = "The document needs a title."
NEEDS_BODY = "A document with neither text nor a PDF can't be committed."
NEVER_CHANGED = "An issued document is never changed."
COMMITTED_KEPT = "A committed document isn't changed. Move it back to Working first."
NEEDS_HOLDER = "A document becomes Issued only as it is issued to a character."
NOT_EMPTIED = "What a document says, and who it went to, is not emptied."
FORKED = (
    "This can't be restored: another document has taken the place of the one this replaced."
)


def _may_not(by, action: str, record=None) -> bool:
    """Whether a person is saving who may not do `action`. The program itself is not held to it.

    No tag asked about this way needs a code.
    """
    if by.person_id is None:
        return False
    held = tags_of(by.person_id)
    viewer = Viewer(by.person_id, held, held - NEEDS_SECOND_STEP, by.root_mode)
    return not may(viewer, action, record).allowed


def _require(by, action: str, what: str, record=None):
    if _may_not(by, action, record):
        raise Refusal(f"You may not {what}.")


def _check_values(document):
    if not document.title.strip():
        raise Refusal(NEEDS_TITLE)
    if document.title != document.title.strip():
        raise Refusal("The document's title can't start or end with a space.")
    try:
        check_name(document.title)  # one line, which doesn't turn the writing round
    except ValidationError:
        raise Refusal(
            "The title can't have line breaks or characters that turn the direction of "
            "writing round, and needs at least one that can be seen."
        ) from None
    committed = document.status in (COMMITTED, ISSUED)
    if committed and not document.text.strip() and document.file_id is None:
        raise Refusal(NEEDS_BODY)


def _changed(document, was, parts) -> bool:
    for name in parts:
        attname = Document._meta.get_field(name).attname
        if getattr(document, attname) != getattr(was, attname):
            return True
    return False


def _check_new(document, by):
    _require(by, "document.create", "write a document")
    if document.status == ISSUED:
        raise Refusal(NEEDS_HOLDER)
    if document.status == COMMITTED:
        _require(by, "document.commit", "commit a document")
    if document.replaces_id is not None:
        raise Refusal("A document replaces another only as it is issued in its place.")


def _check_change(document, was, by):
    """`was` is the document as it was stored before this save."""
    if was.status == ISSUED:
        if _changed(document, was, Document.parts):
            raise Refusal(NEVER_CHANGED)
        return
    if document.status != was.status:
        if was.deleted:
            raise Refusal("A deleted document's status isn't changed.")
        if document.status == ISSUED and was.status != COMMITTED:
            raise Refusal(NEEDS_HOLDER)
        if document.status not in STEPS[was.status]:
            if was.status == DRAFT:
                raise Refusal("A Draft is shared before it is committed.")
            raise Refusal("A shared document can't be made a Draft again.")
        if was.status == DRAFT:
            _require(by, "document.edit", "share this document", was)
        elif document.status != ISSUED:
            _require(by, "document.commit", "commit a document")
    if _changed(document, was, CONTENT):
        unfinished = (DRAFT, WORKING)
        if was.status not in unfinished or document.status not in unfinished:
            raise Refusal(COMMITTED_KEPT)
        _require(by, "document.edit", "change this document", was)
    if _changed(document, was, ("owner_id",)) and by.person_id is not None:
        raise Refusal("A document keeps its owner.")
    if _changed(document, was, ("replaces",)):
        if was.replaces_id is not None or document.status != ISSUED:
            raise Refusal("A document replaces another only as it is issued in its place.")
        _require(by, "document.replace", "replace a document")


def _check_replacement(document, was):
    """A document that now names what it replaced: an issued one, which isn't deleted."""
    if was is not None and was.replaces_id == document.replaces_id:
        return
    old = Document.all_objects.get(pk=document.replaces_id)
    if old.pk == document.pk or old.status != ISSUED or old.deleted:
        raise Refusal("Only an issued document is replaced.")


def _hand_on(document_id):
    """A version that was deleted is back: everyone who holds an earlier one is issued the one
    that counts now, if they haven't it, so that all who had the old one have the new (§4).
    One it was taken back from holds no earlier one, so is not given it.
    """
    versions = Versions()
    family = versions.family(document_id)
    first = versions.current(family[0]) or family[0]
    current = Document.objects.filter(pk=first).first()
    if current is None or current.status != ISSUED:
        return
    # Those they have now: one taken back, and since given the old one again, has none.
    have = set(Issuance.objects.filter(document=current).values_list("character_id", flat=True))
    older = Issuance.objects.filter(document__in=versions.earlier(current.pk))
    wanted = dict.fromkeys(older.values_list("character_id", flat=True))
    ops = [
        Create(Issuance(document=current, character_id=each))
        for each in wanted
        if each not in have
    ]
    if ops:
        save(*ops, by=SYSTEM)


def _stored_documents(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "document"}
    return {each.pk: each for each in Document.all_objects.filter(pk__in=ids)}


@after_save("document", before=_stored_documents)
def _check_documents(ops, by, stood):
    """Every document saved, however it was saved, is one there may be."""
    mine = [op for op in ops if op.record.kind == "document"]
    restored = set()
    for op in mine:
        document = Document.all_objects.get(pk=op.record.pk)
        was = stood.get(document.pk)
        if isinstance(op, Delete):
            _require(by, "document.delete", "delete a document")
            continue
        # Which would change one that is never changed. Only the program may, to erase (§16).
        if isinstance(op, Purge) and by.person_id is not None:
            raise Refusal(NOT_EMPTIED)
        if isinstance(op, Restore):
            _require(by, "document.delete", "restore a document")
            if was is not None and was.deleted and not document.deleted:
                restored.add(document.pk)
        if was is None:
            _check_new(document, by)
        elif isinstance(op, Update):
            _check_change(document, was, by)
        if document.deleted:
            continue
        _check_values(document)
        if document.status == ISSUED and (was is None or was.status != ISSUED):
            if not Issuance.objects.filter(document=document).exists():
                raise Refusal(NEEDS_HOLDER)
        if document.replaces_id is not None:
            if document.status != ISSUED:
                raise Refusal("A document replaces another only as it is issued in its place.")
            _check_replacement(document, was)
    # Once everything is as the save leaves it.
    versions = Versions()
    for op in mine:
        if versions.forked(op.record.pk):
            raise Refusal(FORKED if op.record.pk in restored else REPLACED)
    for pk in restored:
        _hand_on(pk)


def _stored_issuances(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "issuance"}
    return {each.pk: each for each in Issuance.all_objects.filter(pk__in=ids)}


def _check_given(issuance, by, versions):
    """A new issuance: of an issued document that counts, to a character who hasn't it."""
    document = Document.all_objects.get(pk=issuance.document_id)
    if document.status != ISSUED:
        raise Refusal(NOT_COMMITTED)
    _require(by, "document.issue", "issue a document")
    if versions.current(document.pk):
        raise Refusal(REPLACED)
    if Character.all_objects.get(pk=issuance.character_id).deleted:
        # But to one who holds what this replaced, so that a restored character has the new.
        earlier = Issuance.objects.filter(
            character=issuance.character_id, document__in=versions.earlier(document.pk)
        )
        if not earlier.exists():
            raise Refusal("That character has been deleted.")


@after_save("issuance", before=_stored_issuances)
def _check_issuances(ops, by, stood):
    """Every issuance saved, however it was saved, is one there may be."""
    versions = Versions()  # once: a save may issue to hundreds
    for op in ops:
        if op.record.kind != "issuance":
            continue
        issuance = Issuance.all_objects.get(pk=op.record.pk)
        was = stood.get(issuance.pk)
        if isinstance(op, Delete):
            _require(by, "document.take_back", "take a document back")
            continue
        if isinstance(op, Purge) and by.person_id is not None:
            raise Refusal(NOT_EMPTIED)
        if isinstance(op, Update):
            if any(
                getattr(issuance, f"{name}_id") != getattr(was, f"{name}_id")
                for name in Issuance.parts
            ):
                raise Refusal("An issuance isn't altered: take it back and issue again.")
            continue
        if was is None:
            _check_given(issuance, by, versions)
        elif isinstance(op, Restore):
            _require(by, "document.issue", "issue a document")
        if not issuance.deleted:
            same = Issuance.objects.filter(
                document=issuance.document_id, character=issuance.character_id
            )
            if same.exclude(pk=issuance.pk).exists():
                raise Refusal("That character has this document already.")
