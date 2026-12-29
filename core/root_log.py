"""The root log: everything done in root mode, in a table the database won't change (§15).

`save` adds a line for each change made in root mode, in the same transaction as the change,
and `note_root` adds one when root mode starts or ends. Lines are never cleared and nobody
can delete one, so a medical or contact part is named without its values: they could
otherwise never be removed, after an event say (P24). The change log has them.

While someone in root mode has a request being answered, what they save is saved as root
even if the page forgot to say so: see `root_request`.
"""

import threading
from contextlib import contextmanager
from contextvars import ContextVar

from django.utils import timezone

from core.models import Change, RootLogEntry
from core.records import Part, PartKind, writing

# (thread, person ID) while a request in root mode is being answered. A thread started from
# there may get a copy of this value, which is why it holds the thread's own number.
_request = ContextVar("bunnyarchives_root_request", default=None)


@contextmanager
def root_request(person_id):
    """For core.middleware: while this lasts, `person_id` is in root mode, in this thread.

    Give None for a request that isn't in root mode. Afterwards things are as they were.
    """
    token = _request.set(None if person_id is None else (threading.get_ident(), person_id))
    try:
        yield
    finally:
        _request.reset(token)


def end_root_request() -> None:
    """Root mode has been left part of the way through a request."""
    _request.set(None)


def in_root_request(person_id) -> bool:
    """Whether this thread is answering a request that `person_id` made in root mode."""
    return person_id is not None and _request.get() == (threading.get_ident(), person_id)


def note_root(actor, what: str) -> None:
    """Write that root mode started or ended. `what` is "entered" or "left".

    `actor` is the core.save.Actor whose root mode it is.
    """
    if what not in ("entered", "left"):
        raise ValueError('What is noted about root mode is "entered" or "left".')
    if actor.person_id is None:
        raise ValueError("Only a person can be in root mode.")
    _write(at=timezone.now(), actor_id=actor.person_id, what=what)


def log_change(change: Change, part: Part | None) -> None:
    """For core.save only: the line for a change made in root mode, as it writes that.

    `part` says what kind of part was changed. None: the line is about the record itself.
    """
    hidden = part is not None and (
        part.medical or part.contact or part.kind is PartKind.CREDENTIAL
    )
    _write(
        at=change.received_at,
        actor_id=change.actor_id,
        what="change",
        change_id=change.id,
        action_id=change.action_id,
        op=change.op,
        record_kind=change.record_kind,
        record_id=change.record_id,
        part=change.part,
        before=None if hidden else change.before,
        after=None if hidden else change.after,
        superseded=change.superseded,
    )


def _write(**values):
    with writing():
        RootLogEntry.objects.bulk_create([RootLogEntry(**values)])
