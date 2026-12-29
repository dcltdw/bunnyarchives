"""first_run's tables: how far setup has got, and wrong tries at the setup code."""

import uuid

from django.db import models

from core.records import Part, PartKind, Record


class SetupState(Record):
    """The setup code, and when setup was finished. There is one, at most.

    Its rules are in first_run.setup.
    """

    # A keyed hash of the code that works now. "": none does.
    code_hash = models.CharField(max_length=64, blank=True)
    # When that code, and the wizard it opened, run out.
    code_expires_at = models.DateTimeField(null=True, blank=True)
    # When the Bootstrap Lock lifted. None: the site is still locked. Once set it stays.
    finished_at = models.DateTimeField(null=True, blank=True)

    kind = "setup_state"
    parts = {
        "code_hash": Part(PartKind.CREDENTIAL),
        "code_expires_at": Part(PartKind.STATE),
        "finished_at": Part(PartKind.STATE),
    }
    always_logged = True
    # Only this server writes it, and setup must not be stuck behind a clock that was wrong.
    last_save_wins = True


class WrongSetupCode(models.Model):
    """One wrong try at the setup code that works now. A new code clears them."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
