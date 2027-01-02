"""What the tests of skills and of character sheets share."""

import html
import re

from django.test import Client

from characters import sheets, standing
from characters.models import Character, HeldSkill, Skill
from core.grants import give
from core.policies import change
from core.save import SYSTEM, Actor, Create, save
from core.status import COMMITTED, WORKING
from core.testing import BunnyTestCase
from events.tests.helpers import signed_in
from people.tests.helpers import make_person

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


def person(email, *tags, **values):
    """A saved account, holding `tags`."""
    made = make_person(email, **{"name": email.split("@")[0].title()} | values)
    for tag in tags:
        give(made.pk, tag=tag, by=SYSTEM)
    return made


def acting(person):
    return Actor(person.pk)


def character(owner, name="Robin", **values):
    """A saved character: a PC, not submitted, unless told otherwise."""
    made = Character(owner=owner, name=name, **values)
    sheets.create(made, by=SYSTEM)
    return made


def submitted(made):
    sheets.submit(made, sheets.submission(made), by=acting(made.owner))
    return made


def approved(made, approver):
    submitted(made)
    sheets.approve(made, sheets.fingerprint(made), by=acting(approver))
    return made


def activated(made, approver):
    """Approved, and made active by its player."""
    approved(made, approver)
    standing.activate(made, by=acting(made.owner))
    return made


def skill_cap(number):
    change("skill-cap", number, by=SYSTEM)


def holding(made, skill) -> HeldSkill:
    """The live HeldSkill of this skill on this character."""
    return HeldSkill.objects.get(character=made, skill=skill)


def names(made):
    """The names of the skills on the sheet, as it lists them."""
    return [each.skill.name for each in sheets.held(made)]
