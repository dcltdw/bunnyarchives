"""What the tests of tags, Roles and grants share."""

import datetime
import re
import uuid
from contextlib import contextmanager
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from core.save import SYSTEM, Actor, Create, save

ada = Actor(uuid.uuid4())
root_mode = Actor(uuid.uuid4(), root_mode=True)


def make_person():
    """An account, with no email or name. core's tests can't import people."""
    person = get_user_model()()
    save(Create(person), by=SYSTEM)
    return person


def logo_address(response):
    """Where a page gets its logo from."""
    return re.search(r'<a class="logo"[^>]*><img src="([^"]*)"', response.content.decode())[1]


def moment(day):
    """Noon on the given day of January 2027."""
    return datetime.datetime(2027, 1, day, 12, tzinfo=datetime.UTC)


@contextmanager
def clock(moment):
    """The clock reads `moment`."""
    with mock.patch.object(timezone, "now", return_value=moment):
        yield


def on(day):
    """The clock reads `moment(day)`."""
    return clock(moment(day))


def requirements_table(heading):
    """The rows of the table under `heading` in the requirements, as lists of cells."""
    path = settings.BASE_DIR / "docs" / "requirements" / "incoming-requirements.md"
    section = path.read_text().split(f"\n### {heading}\n")[1].split("\n### ")[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in row.strip("|").split("|")] for row in rows[2:]], section


def names_in(text):
    """The tag names written like `This` in a piece of Markdown."""
    return re.findall(r"`(\w+)`", text)
