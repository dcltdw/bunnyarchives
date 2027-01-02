"""What an event may be, checked after every save, which events have been published, and who
has attended.

Who may change one is for the page to ask.
"""

from django.core.exceptions import ValidationError
from django.db.models import QuerySet

from core.names import check_line, check_name
from core.save import Delete, Refusal, after_save
from core.status import COMMITTED, DRAFT, ISSUED, WORKING
from events.models import Event

PUBLISHED = (WORKING, COMMITTED)  # Committed: closed out, and still there for players
# The steps there are so far: publishing. Closing and reopening are a later piece.
STEPS = {DRAFT: {WORKING}}

LARGEST_CAPACITY = 10_000
# A mistyped year is refused, and so is one too near the ends of what can be shown in a zone.
YEARS = range(2000, 3000)
NEEDS_NAME = "The event needs a name."
WRONG_CAPACITY = "The capacity is from 1 to 10,000, or empty for no limit."
WRONG_YEAR = f"Give a year from {YEARS[0]} to {YEARS[-1]}."


def published() -> QuerySet[Event]:
    """The events that players may see, by when they start."""
    return Event.objects.filter(status__in=PUBLISHED).order_by("starts_at", "pk")


def next_event(now) -> Event | None:
    """The first published event that isn't over yet."""
    return published().filter(ends_at__gt=now).first()


def checked_in_since(person_id, when) -> bool:
    """Whether this person has been checked in at an event, to play, since `when`.

    Never, for now: check-in is a later piece, which will answer this from attendance. Only
    being checked in as a player will count, not as staff alone.
    """
    return False


def _check_values(event):
    if not event.name.strip():
        raise Refusal(NEEDS_NAME)
    if event.name != event.name.strip():
        raise Refusal("The event's name can't start or end with a space.")
    try:
        check_name(event.name)
        check_line(event.place, "The place")  # which may be empty
    except ValidationError as error:
        raise Refusal(error.messages[0]) from None
    for time in (event.starts_at, event.ends_at):
        if time.year not in YEARS:
            raise Refusal(WRONG_YEAR)
        # A form's boxes hold minutes, so seconds would look like a change to an untouched one.
        if time.second or time.microsecond:
            raise Refusal("Give times to the minute.")
    if event.ends_at <= event.starts_at:
        raise Refusal("The event has to end after it starts.")
    if event.capacity is not None and not 1 <= event.capacity <= LARGEST_CAPACITY:
        raise Refusal(WRONG_CAPACITY)


def _check_status(status, was):
    """`was` is the stored status before this save, or None if the event is new."""
    if status == ISSUED:
        raise Refusal("An event is never Issued.")
    if was is None or status == was:
        return
    if status == DRAFT:
        raise Refusal("A published event can't be made a Draft again.")
    if was == DRAFT and status not in STEPS[DRAFT]:
        raise Refusal("A Draft event can only be published.")
    # Between Working and Committed, closing and reopening, is for that later piece to rule on.


def _statuses(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "event"}
    return dict(Event.all_objects.filter(pk__in=ids).values_list("pk", "status"))


@after_save("event", before=_statuses)
def _check_events(ops, by, stood):
    """Every event saved, however it was saved, is one there may be."""
    for op in ops:
        if op.record.kind != "event":
            continue
        event = Event.all_objects.get(pk=op.record.pk)
        if isinstance(op, Delete):
            if event.status != DRAFT:
                raise Refusal("Only a Draft event can be deleted.")
            continue
        _check_status(event.status, stood.get(event.pk))
        _check_values(event)
