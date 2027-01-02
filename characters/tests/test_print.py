"""The printed sheet (§6): what is on it, which event's date, and never the staff notes."""

import datetime
import re
import uuid

from characters.tests.helpers import character, holding
from characters.tests.test_sheet_pages import (
    NOTE,
    SheetPageTestCase,
    address,
    notes_of,
    page_of,
    set_,
    words,
)
from core.policies import change, get
from core.save import SYSTEM, Delete, Refusal, save
from events.tests.helpers import event, published_event

DAY = datetime.timedelta(days=1)


def at(year, month, day):
    return datetime.datetime(year, month, day, 15, tzinfo=datetime.UTC)


class PrintTestCase(SheetPageTestCase):
    def setUp(self):
        super().setUp()
        set_(
            self.mine,
            pronouns="they/them",
            long_term_goals="Own a boat.",
            short_term_goals="Mend the net.",
            notes="Afraid of dogs.",
        )
        set_(notes_of(self.mine), text=NOTE)
        self.pick(self.player, self.swimming)
        self.pick(self.giver, self.fire)

    def sheet(self, client=None, on=None, **asked):
        response = (client or self.player).get(address(on or self.mine, "print/"), asked)
        self.assertEqual(response.status_code, 200)
        return response

    def paper(self, response):
        """What is on the paper: what the page says outside what is only for the screen."""
        page = page_of(response)
        page = page[page.index('<article class="printed">') : page.index("</article>")]
        return " ".join(re.sub(r"<[^>]*>", " ", page).split())


class PrintTests(PrintTestCase):
    def test_the_printed_sheet(self):
        published_event("Autumn Moot", starts=at(2035, 10, 6))
        published_event("Spring Gathering", starts=at(2035, 3, 3))
        published_event("Long Ago", starts=at(2020, 6, 1))
        shown = self.sheet()
        paper = self.paper(shown)
        for each in ("Robin", "Player: Cat", "Event date: 3 March 2035", "Swimming", "Firewalking"):
            self.assertIn(each, paper)
        # Nothing else unless P7 asks for it.
        for each in ("they/them", "river", "boat", "net", "dogs", "heir", "Climbing", "Spring"):
            self.assertNotIn(each, paper)
        self.assertIn("<title>Robin – character sheet</title>", page_of(shown))

    def test_another_event_can_be_chosen(self):
        published_event("Spring Gathering", starts=at(2035, 3, 3))
        autumn = published_event("Autumn Moot", starts=at(2035, 10, 6), lasts=2 * DAY)
        past = published_event("Long Ago", starts=at(2020, 6, 1))
        shown = self.sheet(event=str(autumn.pk))
        self.assertIn("Event date: 6 October 2035 to 8 October 2035", self.paper(shown))
        self.assertContains(shown, f'<option value="{autumn.pk}" selected>')
        self.assertIn("1 June 2020", self.paper(self.sheet(event=str(past.pk))))

    def test_no_event_no_date_line(self):
        shown = self.sheet()
        self.assertNotIn("Event date", page_of(shown))
        event("Being planned")  # a Draft
        published_event("Long Ago", starts=at(2020, 6, 1))
        shown = self.sheet()
        self.assertNotIn("Event date", self.paper(shown))
        self.assertNotIn("Being planned", page_of(shown))

    def test_an_unpublished_event_is_not_learnt_by_its_id(self):
        draft = event("Secret Revel", starts=at(2036, 1, 1))
        gone = event("Cancelled", starts=at(2036, 2, 1))
        save(Delete(gone), by=SYSTEM)
        url = address(self.mine, "print/")
        creator = self.holding("Staff", "EventCreator", email="eli@example.org")
        for client in (self.player, self.staff, creator):
            nothing = client.get(url, {"event": str(uuid.uuid4())})
            self.assertEqual(nothing.status_code, 404)
            for asked in (str(draft.pk), str(gone.pk), "not an ID"):
                with self.subTest(who=client.person.name, asked=asked):
                    response = client.get(url, {"event": asked})
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(page_of(response), page_of(nothing))
        shown = self.sheet(creator)
        self.assertNotIn("Secret Revel", page_of(shown))
        self.assertNotIn("2036", page_of(shown))

    def test_the_fields_the_policy_adds(self):
        change("character-print-fields", ["pronouns", "short_term_goals", "notes"], by=SYSTEM)
        paper = self.paper(self.sheet())
        for each in ("they/them", "Mend the net.", "Afraid of dogs.", "Open notes"):
            self.assertIn(each, paper)
        for each in ("river", "boat", "Background", "Long-term", "heir"):
            self.assertNotIn(each, paper)
        change("character-print-fields", ["background", "long_term_goals"], by=SYSTEM)
        paper = self.paper(self.sheet())
        for each in ("Born by the river.", "Own a boat."):
            self.assertIn(each, paper)
        # An empty one gets no heading.
        set_(self.mine, background="")
        self.assertNotIn("Background", self.paper(self.sheet()))

    def test_never_the_staff_notes(self):
        every = ["pronouns", "background", "long_term_goals", "short_term_goals", "notes"]
        change("character-print-fields", every, by=SYSTEM)
        approver = self.approver
        for client in (self.player, self.staff, approver):
            shown = self.sheet(client)
            self.assertNotContains(shown, "heir")
            self.assertNotIn("Staff notes", page_of(shown))
        for field in ("staff_notes", "text", "changes_wanted", "approval"):
            with self.assertRaisesMessage(Refusal, "Choose from: Pronouns, Background"):
                change("character-print-fields", [field], by=SYSTEM)

    def test_no_web_address_on_the_paper_or_in_its_name(self):
        shown = self.sheet()
        self.assertNotIn("http", page_of(shown))
        self.assertNotIn("/characters/", self.paper(shown))
        self.assertIn("headers and footers", words(shown))

    def test_a_skill_deleted_from_the_list_is_left_out(self):
        save(Delete(holding(self.mine, self.swimming).skill), by=SYSTEM)
        self.assertNotIn("Swimming", self.paper(self.sheet()))

    def test_who_prints_what(self):
        self.assertEqual(self.other.get(address(self.mine, "print/")).status_code, 404)
        self.assertContains(self.player.get(address(self.mine)), address(self.mine, "print/"))
        mill = character(self.staff.person, "The Miller", npc=True)
        paper = self.paper(self.sheet(self.giver, on=mill))
        self.assertIn("Owner: Sam", paper)
        self.assertNotIn("Player", paper)
        self.assertIn("No skills yet.", paper)


class PrintPolicyTests(PrintTestCase):
    url = "/policies/character-print-fields/"

    def setUp(self):
        super().setUp()
        self.admin = self.holding("Staff", "PolicyAdmin", email="pat@example.org")

    def send(self, *chosen):
        state = re.search(r'name="state" value="([^"]*)"', page_of(self.admin.get(self.url)))[1]
        return self.admin.post(self.url, {"state": state, "value": list(chosen)})

    def test_the_policy_is_chosen_on_its_page(self):
        listed = self.admin.get("/policies/")
        self.assertIn("Character-print extra fields None", words(listed))
        shown = self.admin.get(self.url)
        labels = ("Pronouns", "Background", "Long-term goals", "Short-term goals", "Open notes")
        for label in labels:
            self.assertIn(label, words(shown))
        self.assertNotIn(" checked", page_of(shown))
        self.assertContains(self.send(), "You didn&#x27;t change anything.")
        self.assertRedirects(self.send("notes", "pronouns"), "/policies/")
        self.assertEqual(get("character-print-fields"), ["pronouns", "notes"])
        self.assertIn(
            "Character-print extra fields Pronouns, Open notes",
            words(self.admin.get("/policies/")),
        )
        shown = page_of(self.admin.get(self.url))
        self.assertEqual(shown.count(" checked"), 2)
        self.assertRedirects(self.send(), "/policies/")
        self.assertEqual(get("character-print-fields"), [])

    def test_an_unknown_name_is_refused(self):
        response = self.send("pronouns", "staff_notes")
        self.assertContains(response, "Choose from: Pronouns, Background")
        self.assertEqual(get("character-print-fields"), [])
        # What was ticked is still ticked.
        self.assertEqual(page_of(response).count(" checked"), 1)
        for value in ("pronouns", ["pronouns", "pronouns"], [1], None):
            with self.subTest(value), self.assertRaises(Refusal):
                change("character-print-fields", value, by=SYSTEM)
