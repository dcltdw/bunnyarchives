"""The steps a document takes, and who holds what (§4, §23).

Who may take a step is for the page to ask. What a document and an issuance may be, and who
may make each change, is in writing.rules, and holds however it is saved.

A step that a person takes from a page is to what that page showed them: it carries, signed,
the title, the text and the PDF, and which versions of the document there were (`shown`).
Nothing is done if any of that has changed.
"""

from django.db import transaction

from core.editing import asked_about, same_as_asked
from core.models import AwaitingMerge
from core.save import Create, Delete, Refusal, Saved, Update, save
from core.status import COMMITTED, DRAFT, ISSUED, WORKING, move
from writing.models import Document, Issuance
from writing.versions import Versions

# What of a document is typed or sent into it, and is the same for all who hold it.
CONTENT = ("title", "text", "file_id")

DELETED = "This document has been deleted."
REPLACED = "This document has been replaced, so issue the one that replaced it."
REPLACED_ALREADY = "This document has been replaced already."
NOT_ISSUED = "Only an issued document is replaced."
NOT_COMMITTED = "A document has to be committed before it is issued."
NEW_NOT_COMMITTED = (
    "What takes its place has to be committed, and not issued or a replacement already."
)
NOBODY = "Nobody holds this document, so there is nothing to replace. Issue the new one instead."
COMMITTED_ALREADY = "This document is committed already."
TAKEN_ALREADY = "It has been taken back already."


class Changed(Refusal):
    """The document, or which versions of it there are, has changed since it was shown."""

    def __init__(self):
        super().__init__("This has changed since you were shown it, so nothing was done.")


def shown(document) -> str:
    """What a question about this document carries. Brings `document` up to date, so show it
    afterwards.
    """
    return asked_about(_as_shown(document))


def shown_with(old, new) -> str:
    """What the question about replacing `old` with `new` carries. As `shown` otherwise."""
    return asked_about(_as_shown(old, new))


def _as_shown(*documents) -> list:
    """The records and parts that were read of these, as core.editing takes them: what is in
    each, and every other live version of it, so that one replaced or put back is a change.
    """
    versions = Versions()
    found = {document.pk: (document, CONTENT) for document in documents}
    ids = {each for document in documents for each in versions.family(document.pk)}
    for other in Document.objects.filter(pk__in=ids - found.keys()).order_by("pk"):
        found[other.pk] = (other, ("replaces",))
    return list(found.values())


def as_shown(seen: str, *documents) -> bool:
    """Whether these are as `seen` says they were shown. Raises core.editing.Unreadable for a
    `seen` that was altered or is missing.
    """
    return same_as_asked(seen, _as_shown(*documents))


def _check_shown(seen, *documents):
    """Raise Changed unless `seen` shows these as they are. None is a step not from a page."""
    if seen is not None and not as_shown(seen, *documents):
        raise Changed


def _stored(document) -> Document:
    """The document as it is stored now, which has to be one that isn't deleted."""
    found = Document.all_objects.get(pk=document.pk)
    if found.deleted:
        raise Refusal(DELETED)
    return found


def create_once(document: Document, by) -> Document | None:
    """Make a document, unless the one with its ID has been made: then that one is returned.

    For a form that may be sent twice, whose ID was chosen as it was shown. Raises Refusal.
    """
    # The write lock is taken as this starts, so of two sent at once the second finds it made.
    with transaction.atomic():
        made = Document.all_objects.filter(pk=document.pk).first()
        if made is None:
            save(Create(document), by=by)
        return made


def share(document, by) -> Saved:
    """A Draft becomes Working, which all staff see."""
    return move(document, WORKING, by, allowed={DRAFT: {WORKING}})


def commit(document, by, seen: str | None = None) -> Saved:
    """Working becomes Committed. Raises Refusal, Changed among them, or Unreadable."""
    # Each of these takes the write lock as it starts, so what is read still holds at the save.
    with transaction.atomic():
        stored = _stored(document)
        if stored.status == COMMITTED:
            raise Refusal(COMMITTED_ALREADY)
        _check_shown(seen, stored)
        return move(document, COMMITTED, by, allowed={WORKING: {COMMITTED}})


def reopen(document, by) -> Saved:
    """Committed goes back to Working. An issued one never does."""
    with transaction.atomic():
        if _stored(document).status == ISSUED:
            raise Refusal("An issued document is never changed.")
        return move(document, WORKING, by, allowed={COMMITTED: {WORKING}})


def issue(document, characters, by, event=None, seen: str | None = None) -> Saved:
    """Give a committed document to each of `characters` who doesn't have it. The first such
    gift makes it Issued. Raises as `commit` does.
    """
    with transaction.atomic():
        stored = _stored(document)
        _check_shown(seen, stored)
        if Versions().current(stored.pk):
            raise Refusal(REPLACED)
        if stored.status not in (COMMITTED, ISSUED):
            raise Refusal(NOT_COMMITTED)
        have = set(
            Issuance.objects.filter(document=stored.pk).values_list("character_id", flat=True)
        )
        wanted = {each.pk: each for each in characters if each.pk not in have}
        ops = [
            Create(Issuance(document=stored, character=each, event=event))
            for each in wanted.values()
        ]
        if ops and stored.status == COMMITTED:
            ops.insert(0, Update(document, {"status": ISSUED}))
        return save(*ops, by=by)


def take_back(issuance, by, seen: str | None = None) -> Saved:
    """Take a document back from one character: every version of it they were given, so that
    none comes back if a later one is deleted. Raises as `commit` does.
    """
    with transaction.atomic():
        stored = Issuance.all_objects.get(pk=issuance.pk)
        if stored.deleted and not stored.deleted_by_parent:
            raise Refusal(TAKEN_ALREADY)
        document = Document.all_objects.get(pk=stored.document_id)
        if document.deleted:
            raise Refusal(DELETED)
        _check_shown(seen, document)
        theirs = Issuance.all_objects.filter(
            character=stored.character_id, document__in=Versions().family(document.pk)
        )
        # Those of a deleted version too, which would come back with it.
        ops = [Delete(each) for each in theirs if not each.deleted or each.deleted_by_parent]
        return save(*ops, by=by)


def replace(old, new, by, seen: str | None = None) -> Saved:
    """Have `new`, which is committed, take the place of `old`, which is issued: everyone who
    has `old` is issued `new` in the same save. `seen` is `shown_with` them.

    Done already, it does nothing. Raises as `commit` does.
    """
    with transaction.atomic():
        stored_old, stored_new = _stored(old), _stored(new)
        if stored_new.replaces_id == old.pk:
            return save(by=by)
        if stored_old.status != ISSUED:
            raise Refusal(NOT_ISSUED)
        if Versions().current(old.pk):
            raise Refusal(REPLACED_ALREADY)
        if stored_new.status != COMMITTED or stored_new.replaces_id or new.pk == old.pk:
            raise Refusal(NEW_NOT_COMMITTED)
        _check_shown(seen, stored_old, stored_new)
        have = Issuance.objects.filter(document=old.pk).order_by("created_at", "pk")
        ids = list(have.values_list("character_id", flat=True))
        if not ids:
            raise Refusal(NOBODY)
        return save(
            Update(new, {"replaces": old.pk, "status": ISSUED}),
            *(Create(Issuance(document=stored_new, character_id=each)) for each in ids),
            by=by,
        )


def delete(document, by, seen: str | None = None) -> Saved:
    """Delete a document, which takes it from everyone who holds it. Raises as `commit` does."""
    with transaction.atomic():
        stored = _stored(document)
        _check_shown(seen, stored)
        return save(Delete(stored), by=by)


def for_character(character) -> list[Issuance]:
    """What the character holds, the newest first: each with its document."""
    return held_by([character]).get(character.pk, [])


def held_by(characters) -> dict:
    """{character's ID: what for_character gives of it}, asked once for all of them. One with
    nothing isn't in it.
    """
    gone = Versions().superseded()
    found = Issuance.objects.filter(character__in=[each.pk for each in characters])
    held = {}
    for each in found.select_related("document").order_by("-created_at", "pk"):
        if each.document_id not in gone:
            held.setdefault(each.character_id, []).append(each)
    return held


def holders(document) -> list[Issuance]:
    """Who the document has been issued to, of those not deleted: each with its character, by
    name.
    """
    found = Issuance.objects.filter(document=document.pk, character__deleted=False)
    found = found.select_related("character", "character__owner")
    return sorted(found, key=lambda each: (each.character.name.casefold(), str(each.pk)))


def files_in_use():
    """The files that documents name, for files.store: those of deleted documents, which can
    be restored, and those sent too late, which wait for their sender (§12).
    """
    yield from Document.all_objects.exclude(file_id=None).values_list("file_id", flat=True)
    kept = AwaitingMerge.all_objects.filter(
        record_kind="document", part="file_id", settled=False
    )
    yield from (each for each in kept.values_list("submitted", flat=True) if each)
