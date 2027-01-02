"""What the tests of skills share."""

import html
import re

from django.test import Client

from characters.models import Skill
from core.save import SYSTEM, Create, save
from core.status import COMMITTED, WORKING
from core.testing import BunnyTestCase
from events.tests.helpers import signed_in

EDITOR = ("Staff", "CatalogEditor")
CREATOR = ("Staff", "CustomSkillCreator")
COMMITTER = ("Staff", "Committer")


def skill(name="Swimming", **values):
    """A saved skill: Working unless told otherwise."""
    made = Skill(name=name, **{"status": WORKING} | values)
    save(Create(made), by=SYSTEM)
    return made


def committed(name="Swimming", **values):
    return skill(name, status=COMMITTED, **values)


def stored(record):
    return Skill.all_objects.get(pk=record.pk)


def address(record, then=""):
    return f"/skills/{record.pk}/{then}"


def boxes(response):
    """What each box of the page's form holds, as a browser would send it."""
    page = response.content.decode()
    found = {}
    for tag in re.findall(r"<input\b[^>]*>", page):
        name = re.search(r' name="(\w+)"', tag)
        value = re.search(r' value="([^"]*)"', tag)
        if not name or name[1] == "csrfmiddlewaretoken":
            continue
        if 'type="checkbox"' in tag and " checked" not in tag:
            continue
        found[name[1]] = html.unescape(value[1]) if value else ""
    for name, text in re.findall(r'<textarea[^>]* name="(\w+)"[^>]*>(.*?)</textarea>', page, re.S):
        found[name] = html.unescape(text.removeprefix("\n"))
    return found


def confirmed(client, url, sent=None):
    """Ask for what `url` does, then say yes to the question it puts, as a browser would."""
    sent = sent or {}
    return client.post(url, boxes(client.post(url, sent)) | sent)


class SkillTestCase(BunnyTestCase):
    def holding(self, *tags, email="ada@example.org"):
        client = Client()
        client.person = signed_in(client, email, *tags)
        return client
