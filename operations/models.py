import uuid

from django.db import models


class Removal(models.Model):
    """One entry on the removal list: something that has been removed, so that a restore of an
    older backup can't bring it back. Written only by operations.removals, in the transaction
    of the removal itself. IDs and names of parts and tags only, never a value.

    Rows are never cleared: a restored database counts a removal as in it already by its
    having this row. A row whose `what` is "skipped" is of an entry that a person had a
    restore leave undone for good: its `names` holds the one name on the list it stands for.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    what = models.CharField(max_length=20)  # one of the names operations.removals registers
    record_kind = models.CharField(max_length=40)
    record_id = models.UUIDField()
    person_id = models.UUIDField(null=True)  # from whom, if from anyone
    names = models.JSONField(default=list)  # of the parts or tags removed
    change_id = models.UUIDField()  # its line in the change log, which may since be cleared
    made_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True)  # when storage had it. None: still to be sent
