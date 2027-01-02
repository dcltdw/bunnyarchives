"""Documents, and who they have been issued to (§4, §23).

What they may be is in writing.rules, and the steps they take in writing.documents.
"""

from django.db import models

from core.records import Part, PartKind, Record
from core.status import status_field

LONGEST_TITLE, LONGEST_TEXT = 200, 100_000


class Document(Record):
    """A letter, a rumour or the like: text, a PDF, or both. It is the same for all who hold it.

    A newer one that `replaces` it takes its place, for as long as the newer one isn't
    deleted.
    """

    title = models.CharField(max_length=LONGEST_TITLE)
    text = models.TextField(max_length=LONGEST_TEXT, blank=True)
    # The PDF, in the database of uploaded files (files.store). None: there is none.
    file_id = models.UUIDField("PDF", null=True, blank=True)
    owner_id = models.UUIDField(null=True, blank=True)  # of a Draft: who alone sees it
    status = status_field()
    replaces = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    kind = "document"
    # The root log's reader may be a player, and its lines are never deleted. Only those a
    # document was issued to may read it, or learn who wrote it or what it took the place of.
    parts = {
        "title": Part(PartKind.CONTENT, confidential=True),
        "text": Part(PartKind.CONTENT, confidential=True),
        "file_id": Part(PartKind.CONTENT),
        "owner_id": Part(PartKind.STATE, confidential=True),
        "status": Part(PartKind.STATE),
        "replaces": Part(PartKind.STATE, confidential=True),
    }


class Issuance(Record):
    """One character was given one document, on the day it was created.

    It is never altered. Deleting it takes the document back from that character, and
    deleting the document takes it from all of them.
    """

    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="+")
    character = models.ForeignKey(
        "characters.Character", on_delete=models.PROTECT, related_name="+"
    )
    # The event it was handed out at, if it was at one.
    event = models.ForeignKey(
        "events.Event", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    kind = "issuance"
    parent_field = "document"
    parts = {
        "document": Part(PartKind.STATE),
        "character": Part(PartKind.STATE),
        "event": Part(PartKind.STATE),
    }

    # Who holds what is not for others to learn (§4), and the root log may be a player's.
    values_in_root_log = False

    def event_id_for_log(self):
        return self.event_id
