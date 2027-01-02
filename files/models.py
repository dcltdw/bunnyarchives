"""The files that have been uploaded, in a database of their own (files.router)."""

import uuid

from django.db import models


class StoredFile(models.Model):
    """One file's bytes. Not a record (core.records): it has no history, is never changed, and
    goes once nothing has used it for a day (files.store). What names it is a record in the main
    database.

    A migration of this database may only ever add: an update that goes back leaves it as the
    newer version made it.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)  # of the bytes, checked at every read
    data = models.BinaryField()
    stored_at = models.DateTimeField()
    # When the tidy first found that nothing uses it. None while something does.
    unused_since = models.DateTimeField(null=True)
