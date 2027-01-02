"""What the tests of documents share."""

import html
import re

from characters.tests.helpers import SkillTestCase, character, person
from core.grants import take_away
from core.models import Grant
from core.save import SYSTEM, Create, save
from core.status import COMMITTED, WORKING
from writing import documents
from writing.models import Document, Issuance

STAFF = ("Staff",)
COMMITTER = ("Staff", "Committer")
ISSUER = ("Staff", "DocumentIssuer")
DELETER = ("Staff", "DocumentDeleter")
EVERYTHING = ("Staff", "Committer", "DocumentIssuer", "DocumentDeleter")

BODY = "Meet me at the mill."


def document(title="A letter", text=BODY, **values) -> Document:
    """A saved document: Working unless told otherwise."""
    made = Document(title=title, text=text, **{"status": WORKING} | values)
    save(Create(made), by=SYSTEM)
    return made


def committed(title="A letter", text=BODY, **values) -> Document:
    return document(title, text, status=COMMITTED, **values)


def issued(title="A letter", to=(), text=BODY) -> Document:
    made = committed(title, text)
    documents.issue(made, list(to), by=SYSTEM)
    return stored(made)


def replaced(old, title="A newer letter", text="Meet me at the ford.") -> Document:
    """A new document that has taken the place of `old`."""
    new = committed(title, text)
    documents.replace(old, new, by=SYSTEM)
    return stored(new)


def stored(record) -> Document:
    return Document.all_objects.get(pk=record.pk)


def holds(character) -> list[str]:
    """The titles of what the character holds, in order."""
    return sorted(each.document.title for each in documents.for_character(character))


def issuance(made, character) -> Issuance:
    return Issuance.objects.get(document=made, character=character)


def address(record, then="") -> str:
    return f"/documents/{record.pk}/{then}"


class DocumentTestCase(SkillTestCase):
    def players(self, *names):
        """A PC each, of a player of their own."""
        return [
            character(person(f"{name.lower()}@example.org"), name)
            for name in names
        ]


def former_staff(owner):
    """Take Staff from `owner`, who keeps what they own."""
    for grant in Grant.objects.filter(person_id=owner.pk, tag="Staff"):
        take_away(grant, by=SYSTEM)


def sent_by(response) -> dict:
    """The hidden fields of the page's forms, {name: [values]}."""
    found = {}
    for tag in re.findall(r'<input type="hidden"[^>]*>', response.content.decode()):
        name = re.search(r' name="(\w+)"', tag)[1]
        value = html.unescape(re.search(r' value="([^"]*)"', tag)[1])
        if name != "csrfmiddlewaretoken":
            found.setdefault(name, []).append(value)
    return found


def answered(client, url, sent=None):
    """Ask for what `url` does, then say yes to the question it puts, as a browser would."""
    asked = client.post(url, sent or {})
    return client.post(url, sent_by(asked) | (sent or {}))


def words(response) -> str:
    """What the page says between its header and footer, without the tags."""
    page = response.content.decode()
    main = page[page.index("<main>") : page.index("</main>")]
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", main)).split())
