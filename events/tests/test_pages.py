"""The event pages: who may do what, what is typed, and saving over each other."""

import datetime
import html
import re
import uuid
from zoneinfo import ZoneInfo

from django.test import Client
from django.utils import timezone

from core import ops
from core.editing import loaded
from core.grants import take_away
from core.models import AwaitingMerge, Change, Grant
from core.save import SYSTEM, Delete, Update, save, versions
from core.status import DRAFT, WORKING
from core.testing import BunnyTestCase
from events.models import Event
from events.tests.helpers import (
    HOUR,
    STARTS,
    event,
    published_event,
    signed_in,
    stored,
)

CREATOR = ("Staff", "EventCreator")
TYPED = {
    "name": "Midsummer Moot",
    "starts_at": "2035-06-23T10:00",
    "ends_at": "2035-06-23T22:00",
    "place": "The old mill",
    "description": "Bring a cup.\r\nBring a cloak.",
    "capacity": "60",
}


def boxes(response):
    """What each box of the page's form holds, as a browser would send it."""
    page = response.content.decode()
    found = {
        name: html.unescape(value)
        for name, value in re.findall(r'<input[^>]* name="(\w+)"[^>]* value="([^"]*)"', page)
        if name != "csrfmiddlewaretoken"
    }
    for name, text in re.findall(r'<textarea[^>]* name="(\w+)"[^>]*>(.*?)</textarea>', page, re.S):
        found[name] = html.unescape(text.removeprefix("\n"))
    return found


class PageTestCase(BunnyTestCase):
    def creator(self, email="ada@example.org"):
        client = Client()
        client.person = signed_in(client, email, *CREATOR)
        return client

    def player(self, email="cat@example.org"):
        client = Client()
        client.person = signed_in(client, email)
        return client

    def address(self, record, then=""):
        return f"/events/{record.pk}/{then}"

    def open_form(self, client, record):
        response = client.get(self.address(record, "edit/"))
        self.assertEqual(response.status_code, 200)
        return boxes(response)

    def send(self, client, record, form, **typed):
        return client.post(self.address(record, "edit/"), form | typed)


class WhoMayTests(PageTestCase):
    def setUp(self):
        self.draft = event("Secret Midwinter", capacity=80)
        self.live = published_event("Spring Gathering", capacity=75, place="The old mill")
        self.missing = Event(pk=uuid.uuid4())

    def assert_untouched(self):
        self.assertEqual(Event.all_objects.count(), 2)
        self.assertEqual((stored(self.draft).status, stored(self.draft).deleted), (DRAFT, False))

    def every_change(self, client, record):
        yield client.get("/events/new/")
        yield client.post("/events/new/", TYPED)
        yield client.get(self.address(record, "edit/"))
        yield client.post(self.address(record, "edit/"), TYPED)
        yield client.post(self.address(record, "publish/"), {"confirm": "1"})
        yield client.post(self.address(record, "delete/"), {"confirm": "1"})

    def test_signed_out_is_sent_to_sign_in(self):
        client = Client()
        for record in (self.draft, self.live, self.missing):
            for response in (
                client.get("/events/"),
                client.get(self.address(record)),
                *self.every_change(client, record),
            ):
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response["Location"].startswith("/sign-in/?next="))
        self.assert_untouched()

    def test_a_player_reads_published_events_and_learns_of_no_draft(self):
        client = self.player()
        listed = client.get("/events/")
        self.assertContains(listed, "Spring Gathering")
        self.assertNotContains(listed, "Secret Midwinter")
        self.assertNotContains(listed, "Draft")
        self.assertNotContains(listed, "/events/new/")
        shown = client.get(self.address(self.live))
        self.assertContains(shown, "The old mill")
        # Only what is shown: a random token in a form can hold any two digits.
        self.assertNotIn("75", re.sub(r"<[^>]*>", "", shown.content.decode()))
        self.assertNotContains(shown, "Capacity")
        for what in ("edit/", "publish/", "delete/"):
            self.assertNotContains(shown, self.address(self.live, what))
        for address in (self.address(self.draft), self.address(self.missing)):
            response = client.get(address)
            self.assertContains(response, "There is nothing at this address.", status_code=404)
            self.assertNotContains(response, "Secret", status_code=404)

    def test_a_player_may_change_nothing_and_is_told_the_same_of_any_address(self):
        client = self.player()
        answers = []
        for record in (self.draft, self.live, self.missing):
            statuses = []
            for response in self.every_change(client, record):
                self.assertNotContains(response, "Secret", status_code=403)
                statuses.append(response.status_code)
            answers.append(statuses)
        self.assertEqual(answers, [[403] * 6] * 3)
        self.assert_untouched()

    def test_staff_read_drafts_and_the_capacity_and_change_nothing(self):
        client = Client()
        signed_in(client, "bea@example.org", "Staff")
        listed = client.get("/events/")
        self.assertContains(listed, "Secret Midwinter")
        self.assertContains(listed, "Draft")
        shown = client.get(self.address(self.draft))
        self.assertContains(shown, "80 players")
        self.assertNotContains(shown, "Publish</button>")
        self.assertNotContains(shown, "Delete</button>")
        self.assertNotContains(shown, self.address(self.draft, "edit/"))
        for response in self.every_change(client, self.draft):
            self.assertEqual(response.status_code, 403)
        self.assert_untouched()

    def test_an_event_creator_does_all_of_it(self):
        client = self.creator()
        self.assertContains(client.get("/events/"), "/events/new/")
        response = client.post("/events/new/", boxes(client.get("/events/new/")) | TYPED)
        made = Event.objects.get(name="Midsummer Moot")
        self.assertRedirects(response, self.address(made), fetch_redirect_response=False)
        self.assertEqual(
            (made.place, made.capacity, made.description, made.status, made.created_by),
            ("The old mill", 60, "Bring a cup.\nBring a cloak.", DRAFT, client.person.pk),
        )
        shown = client.get(self.address(made))
        self.assertContains(shown, "The change was saved.")
        self.assertContains(shown, "60 players")
        self.assertContains(shown, self.address(made, "edit/"))
        response = self.send(client, made, self.open_form(client, made), place="The barn")
        self.assertRedirects(response, self.address(made))
        self.assertEqual(stored(made).place, "The barn")
        client.post(self.address(made, "publish/"), {"confirm": "1"})
        self.assertEqual(stored(made).status, WORKING)
        client.post(self.address(self.draft, "delete/"), {"confirm": "1"})
        self.assertTrue(stored(self.draft).deleted)

    def test_an_event_creator_who_is_not_staff_can_see_what_they_make(self):
        client = Client()
        signed_in(client, "dee@example.org", "EventCreator")
        self.assertContains(client.get(self.address(self.draft)), "80 players")

    def test_the_list_says_when_there_is_nothing(self):
        save(Delete(self.draft), by=SYSTEM)
        long_ago = STARTS.replace(year=2001)
        dates = {"starts_at": long_ago, "ends_at": long_ago + HOUR}
        save(Update(self.live, dates, versions(self.live)), by=SYSTEM)
        listed = self.player().get("/events/")
        self.assertContains(listed, "No events are coming up.")

    def test_the_list_has_those_coming_soonest_first_then_the_past_latest_first(self):
        published_event("Long Ago", starts=STARTS.replace(year=2001))
        published_event("Last Year", starts=STARTS.replace(year=2020))
        published_event("Far Off", starts=STARTS.replace(year=2040))
        published_event("On Now", starts=STARTS.replace(year=2020), lasts=200_000 * HOUR)
        page = self.player().get("/events/").content.decode()
        page = page[page.index("<h1>") :]
        order = ["On Now", "Spring Gathering", "Far Off", "Past events", "Last Year", "Long Ago"]
        places = [page.index(words) for words in order]
        self.assertEqual(places, sorted(places))


class FormTests(PageTestCase):
    def setUp(self):
        self.client = self.creator()

    def send_new(self, **typed):
        form = boxes(self.client.get("/events/new/"))
        return self.client.post("/events/new/", form | TYPED | typed)

    def test_what_an_event_may_be_is_said_and_what_was_typed_is_kept(self):
        for typed, message in (
            ({"name": ""}, "The event needs a name."),
            ({"name": "n" * 201}, "Name: 200 characters at most."),
            ({"place": "p" * 201}, "Place: 200 characters at most."),
            ({"description": "d" * 2001}, "Description: 2,000 characters at most."),
            ({"starts_at": ""}, "Start: give a date and a time."),
            ({"ends_at": "soon"}, "End: give a date and a time."),
            ({"ends_at": "2035-06-23T09:00"}, "The event has to end after it starts."),
            ({"ends_at": "9999-06-23T09:00"}, "End: Give a year from 2000 to 2999."),
            ({"starts_at": "0001-01-01T00:00"}, "Start: Give a year from 2000 to 2999."),
            ({"capacity": "0"}, "Capacity: from 1 to 10,000, or empty for no limit."),
            ({"capacity": "10001"}, "Capacity: from 1 to 10,000, or empty for no limit."),
            ({"capacity": "9" * 30}, "Capacity: from 1 to 10,000, or empty for no limit."),
            ({"capacity": "many"}, "Capacity: give a whole number, or leave it empty."),
        ):
            with self.subTest(typed):
                response = self.send_new(**typed)
                self.assertContains(response, html.escape(message))
                for name, value in (TYPED | typed).items():
                    self.assertEqual(
                        boxes(response)[name].replace("\r\n", "\n"), value.replace("\r\n", "\n")
                    )
        self.assertFalse(Event.all_objects.exists())

    def test_a_missing_name_is_said_along_with_everything_else(self):
        for name in ("", "   "):
            response = self.send_new(name=name, starts_at="", capacity="many")
            for message in (
                "The event needs a name.",
                "Start: give a date and a time.",
                "Capacity: give a whole number, or leave it empty.",
            ):
                self.assertContains(response, f"<li>{message}</li>")
            self.assertEqual(boxes(response)["name"], name)
        self.assertFalse(Event.all_objects.exists())

    def test_the_place_the_description_and_the_capacity_may_be_left_empty(self):
        self.send_new(place="", description="", capacity="")
        made = Event.objects.get()
        self.assertEqual((made.place, made.description, made.capacity), ("", "", None))
        self.assertContains(self.client.get(self.address(made)), "No limit")

    def test_a_long_description_is_counted_as_it_is_kept(self):
        # A browser sends each line ending as two characters.
        self.send_new(description="d\r\n" * 999 + "dd")
        self.assertEqual(len(Event.objects.get().description), 2000)

    def test_times_are_typed_and_shown_in_the_campaigns_zone(self):
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        form = boxes(self.client.get("/events/new/"))
        self.assertContains(self.client.get("/events/new/"), "America/New_York")
        self.client.post(
            "/events/new/",
            form | TYPED | {"starts_at": "2035-03-03T10:00", "ends_at": "2035-03-03T18:30"},
        )
        made = Event.objects.get()
        self.assertEqual(made.starts_at, datetime.datetime(2035, 3, 3, 15, tzinfo=datetime.UTC))
        self.assertEqual(made.ends_at, datetime.datetime(2035, 3, 3, 23, 30, tzinfo=datetime.UTC))
        form = self.open_form(self.client, made)
        self.assertEqual(
            (form["starts_at"], form["ends_at"]), ("2035-03-03T10:00", "2035-03-03T18:30")
        )
        before = versions(made)
        self.assertContains(self.send(self.client, made, form), "You didn&#x27;t change anything.")
        self.assertEqual(versions(made), before)

    def test_the_date_and_the_zone_are_said_once_when_both_ends_share_them(self):
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        for starts, ends, shown in (
            ("2035-03-03T10:00", "2035-03-03T18:30", "Saturday 3 March 2035, 10:00 to 18:30 EST"),
            (
                "2035-03-02T18:00",
                "2035-03-04T14:00",
                "Friday 2 March 2035, 18:00 EST to Sunday 4 March 2035, 14:00 EST",
            ),
            (  # the clocks go forward between them
                "2035-03-11T01:00",
                "2035-03-11T05:00",
                "Sunday 11 March 2035, 01:00 EST to Sunday 11 March 2035, 05:00 EDT",
            ),
        ):
            with self.subTest(shown):
                name = f"Moot of {starts}"
                self.send_new(name=name, starts_at=starts, ends_at=ends)
                made = Event.objects.get(name=name)
                for address in (self.address(made), "/events/"):
                    page = self.client.get(address).content.decode()
                    words = " ".join(re.sub(r"<[^>]*>", "", page).split())
                    self.assertIn(shown, words)
                    for at, typed in ((made.starts_at, starts), (made.ends_at, ends)):
                        machine = timezone.localtime(at, ZoneInfo("America/New_York"))
                        self.assertTrue(machine.isoformat().startswith(typed))
                        self.assertIn(f'<time datetime="{machine.isoformat()}">', page)

    def test_a_time_a_clock_change_skips_or_repeats_is_refused(self):
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        message = "the clocks change then, so that time is skipped or comes twice. Choose another."
        for box, label in (("starts_at", "Start"), ("ends_at", "End")):
            for when in ("2035-03-11T02:30", "2035-11-04T01:30"):
                with self.subTest(box=box, when=when):
                    self.assertContains(self.send_new(**{box: when}), f"{label}: {message}")
        self.assertFalse(Event.all_objects.exists())

    def test_a_form_drawn_in_another_zone_saves_nothing(self):
        """Its times would be read as other times."""
        made = event()
        new, edit = boxes(self.client.get("/events/new/")), self.open_form(self.client, made)
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        response = self.client.post("/events/new/", new | TYPED)
        self.assertContains(response, "The time zone has changed")
        self.assertEqual(boxes(response)["zone"], "America/New_York")
        response = self.send(self.client, made, edit, place="The barn")
        self.assertContains(response, "The time zone has changed")
        self.assertNotContains(response, "This event has changed")
        self.assertEqual(boxes(response)["starts_at"], "2035-03-03T10:00")  # 15:00 UTC
        self.assertEqual(Event.objects.count(), 1)
        self.assertEqual((stored(made).place, stored(made).starts_at), ("", STARTS))

    def test_a_zone_change_keeps_what_was_typed_except_the_times(self):
        made = event(place="The mill", capacity=40)
        edit = self.open_form(self.client, made)
        save(Update(made, {"place": "The ford"}, versions(made)), by=SYSTEM)  # someone else
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        typed = {"description": "Bring a cup.", "capacity": "many", "name": ""}
        response = self.send(self.client, made, edit, starts_at="2035-03-03T16:00", **typed)
        self.assertContains(response, "The time zone has changed")
        self.assertContains(response, "This event has changed since you opened this form")
        shown = boxes(response)
        for name, value in typed.items():
            self.assertEqual(shown[name], value)
        self.assertEqual(shown["place"], "The ford")  # not typed in, so as it is now
        self.assertEqual(shown["starts_at"], "2035-03-03T10:00")  # what is stored, in the new zone
        self.assertEqual(shown["ends_at"], "2035-03-03T18:00")
        self.assertEqual(shown["zone"], "America/New_York")
        response = self.send(self.client, made, shown, name="Early Spring", capacity="50")
        self.assertRedirects(response, self.address(made), fetch_redirect_response=False)
        now = stored(made)
        self.assertEqual(
            (now.name, now.place, now.description, now.capacity, now.starts_at),
            ("Early Spring", "The ford", "Bring a cup.", 50, STARTS),
        )
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_a_zone_change_says_nothing_more_if_only_the_times_have_changed(self):
        """Of those, it has already said what they show."""
        made = event()
        edit = self.open_form(self.client, made)
        save(Update(made, {"starts_at": STARTS + HOUR}, versions(made)), by=SYSTEM)
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        response = self.send(self.client, made, edit)
        self.assertContains(response, "The time zone has changed")
        self.assertNotContains(response, "This event has changed")
        self.assertEqual(boxes(response)["starts_at"], "2035-03-03T11:00")

    def test_a_form_whose_state_lacks_a_box_is_answered_politely(self):
        """As one opened before an update that added the box."""
        made = event()
        form = self.open_form(self.client, made)
        form["state"] = loaded(stored(made), ("name", "starts_at", "ends_at"))
        response = self.send(self.client, made, form, place="The barn")
        self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertEqual(stored(made).place, "")

    def test_a_zone_change_and_a_form_that_cannot_be_read_shows_what_is_stored(self):
        made = event()
        edit = self.open_form(self.client, made)
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        response = self.send(self.client, made, edit, state="altered", place="The barn")
        self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertEqual(boxes(response)["place"], "")


class PublishAndDeleteTests(PageTestCase):
    def setUp(self):
        self.client = self.creator()
        self.made = event()

    def test_publishing_asks_first(self):
        player = self.player()
        shown = self.client.get(self.address(self.made))
        self.assertContains(shown, self.address(self.made, "publish/"))
        asked = self.client.post(self.address(self.made, "publish/"))
        self.assertContains(asked, "Players see it at once")
        self.assertContains(asked, 'name="confirm"')
        self.assertEqual(stored(self.made).status, DRAFT)
        self.assertEqual(player.get(self.address(self.made)).status_code, 404)
        response = self.client.post(self.address(self.made, "publish/"), {"confirm": "1"})
        self.assertRedirects(response, self.address(self.made), fetch_redirect_response=False)
        self.assertEqual(stored(self.made).status, WORKING)
        self.assertEqual(player.get(self.address(self.made)).status_code, 200)
        shown = self.client.get(self.address(self.made))
        self.assertContains(shown, "The change was saved.")
        self.assertNotContains(shown, self.address(self.made, "publish/"))
        self.assertNotContains(shown, self.address(self.made, "delete/"))
        changes = Change.objects.count()
        for data in ({}, {"confirm": "1"}):
            again = self.client.post(self.address(self.made, "publish/"), data)
            self.assertContains(again, "This event is already published.")
        self.assertEqual(Change.objects.count(), changes)

    def test_deleting_asks_first(self):
        asked = self.client.post(self.address(self.made, "delete/"))
        self.assertContains(asked, 'name="confirm"')
        self.assertContains(asked, "Spring Gathering")
        self.assertFalse(stored(self.made).deleted)
        response = self.client.post(self.address(self.made, "delete/"), {"confirm": "1"})
        self.assertRedirects(response, "/events/", fetch_redirect_response=False)
        listed = self.client.get("/events/")
        self.assertContains(listed, "The change was saved.")
        self.assertNotContains(listed, "Spring Gathering")
        self.assertEqual(self.client.get(self.address(self.made)).status_code, 404)
        self.assertEqual(self.client.get(self.address(self.made, "edit/")).status_code, 404)
        for what, data in (("delete/", {}), ("delete/", {"confirm": "1"}), ("publish/", {})):
            with self.subTest(what, data=data):
                again = self.client.post(self.address(self.made, what), data)
                self.assertContains(again, "This event has been deleted.")
                self.assertNotContains(again, "Spring Gathering")
        self.assertEqual(stored(self.made).status, DRAFT)

    def test_only_a_draft_can_be_deleted(self):
        live = published_event()
        for data in ({}, {"confirm": "1"}):
            response = self.client.post(self.address(live, "delete/"), data)
            self.assertContains(response, "Only a Draft event can be deleted.")
        self.assertFalse(stored(live).deleted)

    def test_a_link_to_publish_or_delete_changes_nothing(self):
        for what in ("publish/", "delete/"):
            response = self.client.get(self.address(self.made, what))
            self.assertRedirects(response, self.address(self.made))
        self.assertEqual((stored(self.made).status, stored(self.made).deleted), (DRAFT, False))

    def test_an_event_there_never_was(self):
        missing = Event(pk=uuid.uuid4())
        for response in (
            self.client.get(self.address(missing)),
            self.client.get(self.address(missing, "edit/")),
            self.client.post(self.address(missing, "edit/"), {}),
            self.client.post(self.address(missing, "publish/"), {"confirm": "1"}),
            self.client.post(self.address(missing, "delete/"), {"confirm": "1"}),
        ):
            self.assertEqual(response.status_code, 404)


class EditTogetherTests(PageTestCase):
    def setUp(self):
        self.ada, self.bea = self.creator(), self.creator("bea@example.org")
        self.made = published_event(capacity=40)

    def test_two_people_editing_different_boxes_both_save(self):
        one, two = self.open_form(self.ada, self.made), self.open_form(self.bea, self.made)
        self.send(self.ada, self.made, one, name="Early Spring")
        self.send(self.bea, self.made, two, capacity="50")
        self.assertEqual((stored(self.made).name, stored(self.made).capacity), ("Early Spring", 50))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_the_second_to_change_one_box_has_it_kept(self):
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        one, two = self.open_form(self.ada, self.made), self.open_form(self.bea, self.made)
        self.send(self.ada, self.made, one, starts_at="2035-03-03T11:00")
        response = self.send(self.bea, self.made, two, starts_at="2035-03-03T12:00")
        self.assertContains(response, "Nothing was changed")
        kept = AwaitingMerge.objects.get()
        self.assertEqual((kept.owner_id, kept.part), (self.bea.person.pk, "starts_at"))
        self.assertContains(response, f"/awaiting-merge/{kept.pk}/")
        self.assertContains(response, "Event: start")
        self.assertEqual(
            stored(self.made).starts_at, datetime.datetime(2035, 3, 3, 16, tzinfo=datetime.UTC)
        )
        shown = self.bea.get(f"/awaiting-merge/{kept.pk}/")
        self.assertContains(shown, "3 March 2035, 12:00 EST")  # theirs
        self.assertContains(shown, "3 March 2035, 11:00 EST")  # stored
        self.assertContains(self.bea.get("/awaiting-merge/"), "Event: start")

    def test_an_error_about_what_someone_else_changed_shows_it_as_it_is_now(self):
        one, two = self.open_form(self.ada, self.made), self.open_form(self.bea, self.made)
        self.send(self.ada, self.made, one, starts_at="2035-03-03T22:00")
        response = self.send(self.bea, self.made, two, ends_at="2035-03-03T21:00")
        self.assertContains(response, "The event has to end after it starts.")
        self.assertContains(response, "This event has changed since you opened this form")
        shown = boxes(response)
        self.assertEqual(
            (shown["starts_at"], shown["ends_at"], shown["capacity"]),
            ("2035-03-03T22:00", "2035-03-03T21:00", "40"),
        )
        response = self.send(self.bea, self.made, shown, starts_at="2035-03-03T20:00")
        self.assertRedirects(response, self.address(self.made), fetch_redirect_response=False)
        now = stored(self.made)
        self.assertEqual((now.starts_at.hour, now.ends_at.hour), (20, 21))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_what_was_typed_is_still_a_change_after_such_an_error(self):
        one, two = self.open_form(self.ada, self.made), self.open_form(self.bea, self.made)
        self.send(self.ada, self.made, one, starts_at="2035-03-03T22:00")
        shown = boxes(self.send(self.bea, self.made, two, ends_at="2035-03-03T21:00"))
        again = self.send(self.bea, self.made, shown)
        self.assertContains(again, "The event has to end after it starts.")
        self.assertNotContains(again, "This event has changed")  # it hasn't, since this form
        three = self.open_form(self.ada, self.made)
        self.send(self.ada, self.made, three, starts_at="2035-03-03T15:00")
        response = self.send(self.bea, self.made, boxes(again))
        self.assertRedirects(response, self.address(self.made), fetch_redirect_response=False)
        now = stored(self.made)
        self.assertEqual((now.starts_at.hour, now.ends_at.hour), (15, 21))

    def test_an_untouched_box_is_left_as_it_is_however_it_was_saved(self):
        """Nothing is trimmed on the way through the form."""
        values = {"place": " The mill ", "description": "\nBring a cup.\n\n"}
        save(Update(self.made, values, versions(self.made)), by=SYSTEM)
        form = self.open_form(self.ada, self.made)
        self.send(self.ada, self.made, form, name="Early Spring")
        made = stored(self.made)
        self.assertEqual(
            (made.name, made.place, made.description),
            ("Early Spring", values["place"], values["description"]),
        )

    def test_a_form_sent_twice_is_no_conflict(self):
        form = self.open_form(self.ada, self.made)
        for _ in range(2):
            response = self.send(self.ada, self.made, form, name="Early Spring")
            self.assertRedirects(response, self.address(self.made), fetch_redirect_response=False)
        self.assertFalse(AwaitingMerge.objects.exists())
        self.assertEqual(Change.objects.filter(record_id=self.made.pk, part="name").count(), 2)

    def test_an_altered_or_borrowed_state_changes_nothing(self):
        form = self.open_form(self.ada, self.made)
        other = self.open_form(self.ada, published_event("Other"))
        for state in ("", "made up", other["state"]):
            with self.subTest(state[:10]):
                response = self.send(self.ada, self.made, form, state=state, name="Early Spring")
                self.assertContains(response, "This form couldn&#x27;t be read")
                self.assertEqual(boxes(response)["name"], "Spring Gathering")
        self.assertEqual(stored(self.made).name, "Spring Gathering")

    def test_a_change_the_rules_refuse_is_said_and_what_was_typed_is_kept(self):
        form = self.open_form(self.ada, self.made)
        response = self.send(self.ada, self.made, form, ends_at="2035-03-03T09:00", name="Early")
        self.assertContains(response, "The event has to end after it starts.")
        self.assertEqual(
            (boxes(response)["name"], boxes(response)["ends_at"]), ("Early", "2035-03-03T09:00")
        )
        self.assertEqual(boxes(response)["state"], form["state"])
        self.assertEqual(stored(self.made).name, "Spring Gathering")
        response = self.send(self.ada, self.made, form, name="")
        self.assertContains(response, "The event needs a name.")

    def test_an_edit_of_an_event_deleted_meanwhile_is_kept_and_the_event_not_shown(self):
        draft = event("Secret Midwinter", capacity=80, place="The cellar")
        form = self.open_form(self.ada, draft)
        untouched = self.open_form(self.ada, draft)
        save(Delete(draft), by=SYSTEM)
        response = self.send(self.ada, draft, form, name="Midwinter")
        self.assertContains(response, "Nothing was changed")
        self.assertNotContains(response, "cellar")
        self.assertEqual(AwaitingMerge.objects.get().submitted, "Midwinter")
        for sent in (untouched, untouched | {"state": "made up"}, untouched | {"capacity": "x"}):
            response = self.send(self.ada, draft, sent)
            self.assertContains(response, "This event has been deleted.")
            self.assertNotContains(response, "cellar")

    def test_what_is_kept_shows_no_capacity_to_someone_who_may_no_longer_see_it(self):
        one, two = self.open_form(self.ada, self.made), self.open_form(self.bea, self.made)
        self.send(self.ada, self.made, one, capacity="4321", name="Early Spring")
        self.send(self.bea, self.made, two, capacity="50", name="Late Spring")
        capacity = AwaitingMerge.objects.get(part="capacity")
        name = AwaitingMerge.objects.get(part="name")
        self.assertContains(self.bea.get(f"/awaiting-merge/{capacity.pk}/"), "4321")
        for grant in Grant.objects.filter(person_id=self.bea.person.pk):
            take_away(grant, by=SYSTEM)
        shown = self.bea.get(f"/awaiting-merge/{capacity.pk}/")
        self.assertNotContains(shown, "4321")
        self.assertContains(shown, "What is stored now isn't shown.")
        # The name is published, so they may still compare it.
        self.assertContains(self.bea.get(f"/awaiting-merge/{name.pk}/"), "Early Spring")

    def test_what_is_kept_of_a_draft_shows_nothing_of_it_to_a_player(self):
        draft = event("Secret Midwinter")
        one, two = self.open_form(self.ada, draft), self.open_form(self.bea, draft)
        self.send(self.ada, draft, one, place="The cellar")
        self.send(self.bea, draft, two, place="The attic")
        kept = AwaitingMerge.objects.get()
        for grant in Grant.objects.filter(person_id=self.bea.person.pk):
            take_away(grant, by=SYSTEM)
        shown = self.bea.get(f"/awaiting-merge/{kept.pk}/")
        self.assertContains(shown, "The attic")  # their own words
        self.assertNotContains(shown, "cellar")
        self.assertNotContains(shown, "Secret")
