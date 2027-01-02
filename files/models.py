"""The files that have been uploaded, in a database of their own (files.router).

Two tables, one row in each to a file: what the daily tidy looks through, and changes, is kept
apart from the bytes, which are big. SQLite would read them all on the way to a column after
them, and write them all again to change one.

A migration of this database may only ever add: an update that goes back leaves it as the newer
version made it.
"""

import uuid

from django.db import models


class StoredFile(models.Model):
    """One uploaded file: which, and how it is. Not a record (core.records): it has no history,
    its bytes are never changed, and it goes once nothing has used it for a day (files.store).
    What names it is a record in the main database.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)  # of the bytes, checked at every read
    stored_at = models.DateTimeField(null=True)  # None only for one noted as lost, unseen
    # When the tidy first found that nothing uses it. None while something does.
    unused_since = models.DateTimeField(null=True)
    # When someone at the server gave it up, damaged or missing (accept_lost_file). It has no
    # bytes then, and neither a backup nor anything else looks for them.
    lost_at = models.DateTimeField(null=True)


class FileBytes(models.Model):
    """A file's bytes. Saved and deleted with its StoredFile, in one transaction."""

    file = models.OneToOneField(
        StoredFile, on_delete=models.CASCADE, primary_key=True, related_name="content"
    )
    data = models.BinaryField()
