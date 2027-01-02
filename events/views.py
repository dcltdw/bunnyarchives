"""The event pages: the list, one event, adding and changing one, publishing and deleting (§24).

A Draft is for staff. To anyone else its page is answered as an address with nothing at it is,
and no list has it. The capacity is for staff too.

Publishing and deleting ask first. The edit form carries, signed, what it was loaded with, so
that an edit to a box that someone else has changed since is kept as Awaiting Merge (§12).
"""

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.access import AnyOf, InStatus, NeedsTags, SignedIn, declare, may
from core.editing import Unreadable, changed, loaded, reloaded
from core.merge import Refused, save_or_keep
from core.pages import page, require
from core.save import Create, Delete, Refusal, save
from core.status import DRAFT, WORKING, move
from core.views.warning import note_saved, nothing_changed, saved_just_now
from events.models import Event
from events.rules import LARGEST_CAPACITY, NEEDS_NAME, PUBLISHED, STEPS, WRONG_YEAR, YEARS

_STAFF = AnyOf(NeedsTags("Staff"), NeedsTags("EventCreator"))  # who sees what players don't

declare("event.list", SignedIn(), "see the events")
declare("event.read", AnyOf(_STAFF, InStatus(*PUBLISHED)), "see this event")
declare("event.read_capacity", _STAFF, "see an event's capacity")
declare("event.create", NeedsTags("EventCreator"), "add an event")
declare("event.edit", NeedsTags("EventCreator"), "change an event")
declare("event.publish", NeedsTags("EventCreator"), "publish an event")
declare("event.delete", NeedsTags("EventCreator"), "delete a Draft event")

UNCHANGED = "You didn't change anything."
UNREADABLE = "This form couldn't be read, so nothing was changed. Here it is as things are now."
DELETED = "This event has been deleted."
MOVED = (
    "This event has changed since you opened this form, so the boxes you didn't change now "
    "show what is stored."
)
# A form's times mean something only in the zone it was drawn in.
ZONE_CHANGED = (
    "The time zone has changed since you opened this form, so nothing was saved. Check the "
    "times, which are now in the new zone."
)
# The same, of a form to change an event, whose times can be filled in again.
TIMES_RELOADED = (
    "The time zone has changed since you opened this form, so nothing was saved. The times now "
    "show what is stored, in the new zone: check them."
)


class _Time(forms.DateTimeField):
    """A date and a time, in the campaign's time zone."""

    def to_python(self, value):
        try:
            time = super().to_python(value)
        except ValidationError as error:
            if error.code != "ambiguous_timezone":
                raise
            raise ValidationError(
                "the clocks change then, so that time is skipped or comes twice. Choose another."
            ) from None
        if time and time.year not in YEARS:
            raise ValidationError(WRONG_YEAR)
        return time


class _Text(forms.CharField):
    def to_python(self, value):
        # A browser sends each line ending as two characters, which are kept as one.
        return super().to_python(value).replace("\r\n", "\n")


def _text(label, longest, *, strip=False, needed=""):
    """Not trimmed unless asked, so that an untouched box is left as it was saved.

    `needed`, if given, says that the box may not be left empty.
    """
    messages = {"max_length": f"{longest:,} characters at most.", "required": needed}
    return _Text(
        label=label,
        required=bool(needed),
        max_length=longest,
        strip=strip,
        error_messages=messages,
    )


def _time(label):
    asked = "give a date and a time."
    return _Time(label=label, error_messages={"required": asked, "invalid": asked})


def _length(name):
    return Event._meta.get_field(name).max_length


_OUT_OF_RANGE = f"from 1 to {LARGEST_CAPACITY:,}, or empty for no limit."


class EventForm(forms.Form):
    """What the boxes may hold. What an event may be is events.rules's to say."""

    # A name can't be saved with a space at either end, so trimming one alters nothing stored.
    name = _text("Name", _length("name"), strip=True, needed=NEEDS_NAME)
    starts_at = _time("Start")
    ends_at = _time("End")
    place = _text("Place", _length("place"))
    description = _text("Description", _length("description"))
    capacity = forms.IntegerField(
        label="Capacity",
        required=False,
        min_value=1,
        max_value=LARGEST_CAPACITY,
        error_messages={
            "invalid": "give a whole number, or leave it empty.",
            "min_value": _OUT_OF_RANGE,
            "max_value": _OUT_OF_RANGE,
        },
    )

    def messages(self):
        return [
            told if told == NEEDS_NAME else f"{self.fields[box].label}: {told}"  # a sentence
            for box, errors in self.errors.items()
            for told in errors
        ]


PARTS = tuple(EventForm.base_fields)  # the parts the edit form shows
TIMES = ("starts_at", "ends_at")  # those whose boxes mean something only in one zone
OTHERS = tuple(name for name in PARTS if name not in TIMES)


@page("event.list")
def event_list(request):
    now = timezone.now()
    events = [
        event
        for event in Event.objects.order_by("starts_at", "pk")
        if may(request.viewer, "event.read", event).allowed
    ]
    context = {
        "coming": [event for event in events if event.ends_at > now],
        "past": [event for event in reversed(events) if event.ends_at <= now],
        "may_create": may(request.viewer, "event.create").allowed,
        "saved": saved_just_now(request),
    }
    return render(request, "event_list.html", context)


@page("event.list")
def show_event(request, event_id):
    event = Event.objects.filter(pk=event_id).first()
    # A Draft someone may not see is answered as one that never was.
    if event is None or not may(request.viewer, "event.read", event).allowed:
        raise Http404
    require(request, "event.read", event)
    draft = event.status == DRAFT
    context = _details(request, event) | {
        "saved": saved_just_now(request),
        "may_edit": may(request.viewer, "event.edit", event).allowed,
        "may_publish": draft and may(request.viewer, "event.publish", event).allowed,
        "may_delete": draft and may(request.viewer, "event.delete", event).allowed,
    }
    return render(request, "event.html", context)


def _details(request, event) -> dict:
    """What _event.html shows of an event to whoever is asking."""
    staff = may(request.viewer, "event.read_capacity", event).allowed
    return {"event": event, "staff": staff, "draft": event.status == DRAFT}


@page("event.create")
def new_event(request):
    if request.method != "POST":
        return _form(request, None, {})

    def again(errors):
        return _form(request, None, _typed(request), errors=errors)

    if request.POST.get("zone") != _zone():
        return again([ZONE_CHANGED])
    form = EventForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    event = Event(**form.cleaned_data)
    try:
        save(Create(event), by=request.viewer.actor())
    except Refusal as refusal:
        return again([str(refusal)])
    note_saved(request)
    return redirect("show_event", event.pk)


@page("event.edit")
def edit_event(request, event_id):
    event = _event(event_id)
    if request.method != "POST":
        if event.deleted:
            raise Http404
        return _loaded_form(request, event)
    return _edit_posted(request, event)


def _edit_posted(request, event):
    """An edit form has been sent.

    A deleted event's form is never shown again, as it would show what the event held. A real
    edit of one is still kept for whoever made it.
    """

    def gone():
        return nothing_changed(request, DELETED, reverse("event_list"))

    def afresh(message):
        return gone() if event.deleted else _loaded_form(request, event, errors=[message])

    state = request.POST.get("state", "")

    def again(errors):
        if event.deleted:
            return gone()
        return _form(request, event, _typed(request), state=state, errors=errors)

    def partly(new_state, kept, errors):
        """The form with the boxes `kept` as typed, and the rest as `event` is now."""
        if event.deleted:
            return gone()
        typed = _typed(request)
        boxes = _stored(event) | {name: typed[name] for name in kept}
        return _form(request, event, boxes, state=new_state, errors=errors)

    form = EventForm(request.POST)
    valid = form.is_valid()
    if request.POST.get("zone") != _zone():
        # The times can't be read. Keep what was typed in the other boxes.
        read = {name: value for name, value in form.cleaned_data.items() if name in OTHERS}
        try:
            update = changed(state, event, read)
            unread = set(OTHERS) - set(read)  # what can't be read was typed in
            kept = unread | set(update.values if update else ())
            _, moved = reloaded(state, event, OTHERS, ())  # of the times, it says already
            # Last, as the boxes are filled in from `event` as this call leaves it.
            new_state, _ = reloaded(state, event, PARTS, kept)
        except Unreadable:
            return afresh(UNREADABLE)
        return partly(new_state, kept, [TIMES_RELOADED, *([MOVED] if moved else ())])
    if not valid:
        return again(form.messages())
    try:
        update = changed(state, event, form.cleaned_data)
    except Unreadable:
        return afresh(UNREADABLE)
    if update is None:
        return afresh(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        # What it says may be about a box that now shows something other than is stored.
        new_state, moved = reloaded(state, event, PARTS, update.values)
        if moved:
            return partly(new_state, update.values, [str(refusal), MOVED])
        return again([str(refusal)])
    if isinstance(done, Refused):
        return _kept(request, event.pk, done)
    note_saved(request)
    return redirect("show_event", event.pk)


def _kept(request, event_id, refused):
    event = Event.objects.filter(pk=event_id).first()  # None if it was deleted meanwhile
    parts = [Event._meta.get_field(item.part).verbose_name for item in refused.awaiting]
    context = {"items": list(zip(refused.awaiting, parts))}
    if event:
        context |= _details(request, event)
    return render(request, "event_kept.html", context)


@page("event.publish")
def publish_event(request, event_id):
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("show_event", event_id)
    event = _event(event_id)
    back = reverse("show_event", args=[event.pk])
    if event.deleted:
        return nothing_changed(request, DELETED, reverse("event_list"))
    if event.status != DRAFT:
        return nothing_changed(request, "This event is already published.", back)
    if "confirm" not in request.POST:
        return render(request, "event_publish.html", _details(request, event))
    try:
        move(event, WORKING, request.viewer.actor(), allowed=STEPS)
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("show_event", event.pk)


@page("event.delete")
def delete_event(request, event_id):
    if request.method != "POST":
        return redirect("show_event", event_id)
    event = _event(event_id)
    back = reverse("show_event", args=[event.pk])
    if event.deleted:
        return nothing_changed(request, DELETED, reverse("event_list"))
    if event.status != DRAFT:
        return nothing_changed(request, "Only a Draft event can be deleted.", back)
    if "confirm" not in request.POST:
        return render(request, "event_delete.html", _details(request, event))
    try:
        save(Delete(event), by=request.viewer.actor())
    except Refusal as refusal:  # such as if it was published just now
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("event_list")


def _event(event_id) -> Event:
    """The event with this ID, deleted or not. Only after permission has been asked."""
    event = Event.all_objects.filter(pk=event_id).first()
    if event is None:
        raise Http404
    return event


def _zone() -> str:
    return timezone.get_current_timezone_name()


def _loaded_form(request, event, errors=()):
    """The edit form, with what is stored now."""
    state = loaded(event, PARTS)  # which brings `event` up to date, so fill in the boxes after
    return _form(request, event, _stored(event), state=state, errors=errors)


def _stored(event) -> dict:
    """What the boxes hold for `event` as it is."""
    boxes = {name: getattr(event, name) for name in PARTS}
    for name in TIMES:
        boxes[name] = timezone.localtime(boxes[name]).strftime("%Y-%m-%dT%H:%M")
    if boxes["capacity"] is None:
        boxes["capacity"] = ""
    return boxes


def _typed(request) -> dict:
    """What was in the boxes, to show them again."""
    return {name: request.POST.get(name, "") for name in PARTS}


def _form(request, event, boxes, *, state="", errors=()):
    """The form to add an event, or, given one, to change it."""
    context = {"event": event, "boxes": boxes, "state": state, "errors": errors, "zone": _zone()}
    return render(request, "event_form.html", context)
