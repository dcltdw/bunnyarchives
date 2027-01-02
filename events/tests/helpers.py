"""What the tests of events share."""

import datetime

from core.grants import give
from core.save import SYSTEM, Create, save
from core.status import DRAFT, WORKING
from events.models import Event
from people.tests.helpers import RIGHT, make_person

STARTS = datetime.datetime(2035, 3, 3, 15, tzinfo=datetime.UTC)
HOUR = datetime.timedelta(hours=1)


def event(name="Spring Gathering", starts=STARTS, lasts=8 * HOUR, **values):
    """A saved event: a Draft unless told otherwise."""
    made = Event(name=name, starts_at=starts, ends_at=starts + lasts, **values)
    save(Create(made), by=SYSTEM)
    return made


def published_event(name="Spring Gathering", **values):
    return event(name, status=WORKING, **values)


def stored(record):
    return Event.all_objects.get(pk=record.pk)


def signed_in(client, email="ada@example.org", *tags):
    """`client`, signed in as a new person holding `tags`."""
    person = make_person(email, name=email.split("@")[0].title())
    for tag in tags:
        give(person.pk, tag=tag, by=SYSTEM)
    response = client.post("/sign-in/", {"email": email, "password": RIGHT})
    assert response.status_code == 302, response.status_code
    return person
