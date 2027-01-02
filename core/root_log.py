"""The root log: everything done in root mode, in a table the database won't change (§15).

`save` adds a line for each change made in root mode, in the same transaction as the change,
and `note_root` adds one when root mode starts or ends. Lines are never cleared and nobody
can delete one, so a medical, contact or confidential part is named without its values: they
could otherwise never be removed, after an event say (P24). The tag that reads this log may
also be given to someone who may not read a confidential one, which is what a part is
declared as if only some may read it (core.records.Part). The same goes for every part of a
record that only some may know of, such as an NPC (core.records.Record.only_some_may_read).
The change log has the values, for as long as it keeps its line. A password or other
credential is in neither.

While someone in root mode has a request being answered, whatever is saved goes in this log
under their name, even if the page saved it in another. What they save in their own name is
saved as root even if the page forgot to say so. See `root_request`.
"""

import threading
from contextlib import contextmanager
from contextvars import ContextVar

from django.utils import timezone

from core.models import Change, RootLogEntry
from core.place import here
from core.records import Part, writing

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


def root_request_person():
    """Whose root mode request this thread is answering, if it is answering one. Or None."""
    request = _request.get()
    return request[1] if request and request[0] == threading.get_ident() else None


def note_root(actor, what: str) -> None:
    """Write that root mode started or ended. `what` is "entered" or "left".

    `actor` is the core.save.Actor whose root mode it is.
    """
    if what not in ("entered", "left"):
        raise ValueError('What is noted about root mode is "entered" or "left".')
    if actor.person_id is None:
        raise ValueError("Only a person can be in root mode.")
    now = timezone.now()
    _write(at=now, made_at=now, made_where=here(), actor_id=actor.person_id, what=what)


def log_change(change: Change, part: Part | None, *, actor_id, only_some=False) -> None:
    """For core.save only: the line for a change made in root mode, as it writes that.

    `part` says what kind of part was changed. None: the line is about the record itself.
    `actor_id` is who was in root mode, which the change needn't name. `only_some` says that
    only some may read the record it is about, whatever the part (core.records.Record).
    """
    hidden = part is not None and (part.named_only_in_root_log or only_some)
    _write(
        at=change.received_at,
        made_at=change.made_at,
        made_where=change.made_where,
        actor_id=actor_id,
        change_actor_id=change.actor_id,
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
