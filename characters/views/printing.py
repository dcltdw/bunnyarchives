"""The sheet to print (§6): the player's name, the character's, an event's date and the skills,
and whatever else P7 adds. Never the staff notes, which this page doesn't read.

The event is the next one unless another is chosen, from those published. Any other ID is
answered as an address with nothing at it, so that one still being planned isn't learnt of.
The paper's own styles are in static/site.css.
"""

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from characters import sheets
from characters.models import Character
from characters.views.common import as_id, seen
from core import policies
from core.pages import page
from events.rules import next_event, published


@page("character.list")
def print_character(request, character_id):
    character = seen(request, character_id)
    now = timezone.now()
    events = list(published())
    # Those to come, soonest first, then those over, latest first.
    events = [each for each in events if each.ends_at > now] + [
        each for each in reversed(events) if each.ends_at <= now
    ]
    if asked := request.GET.get("event"):
        chosen = as_id(asked)
        event = next((each for each in events if each.pk == chosen), None)
        if event is None:
            raise Http404
    else:
        event = next_event(now)
    wanted = policies.get("character-print-fields")
    context = {
        "character": character,
        "event": event,
        "events": events,
        "skills": sheets.held(character),
        "pronouns": character.pronouns if "pronouns" in wanted else "",
        # Only those with something in them: paper needs no "Nothing written".
        "texts": [
            (Character._meta.get_field(name).verbose_name, getattr(character, name))
            for name in sheets.SHEET
            if name in wanted and name != "pronouns" and getattr(character, name)
        ],
    }
    return render(request, "character_print.html", context)
