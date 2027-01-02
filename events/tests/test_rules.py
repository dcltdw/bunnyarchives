"""What an event may be, whoever saves it, and when the next one is."""

import datetime

from core.save import SYSTEM, Create, Delete, Refusal, Restore, Update, save, versions
from core.status import COMMITTED, DRAFT, ISSUED, WORKING, move
from core.testing import BunnyTestCase
from events.models import Event
from events.rules import STEPS, next_event, published, started_between
from events.tests.helpers import HOUR, STARTS, event, published_event, stored

MINUTE = datetime.timedelta(minutes=1)


class RuleTests(BunnyTestCase):
    def assert_refused(self, message, *ops):
        with self.assertRaises(Refusal) as refused:
            save(*ops, by=SYSTEM)
        self.assertEqual(str(refused.exception), message)

    def change(self, record, **values):
        return Update(record, values, versions(record))

    def test_what_an_event_may_be(self):
        good = {"name": "Spring Gathering", "starts_at": STARTS, "ends_at": STARTS + HOUR}
        control = "The place can't have tabs, line breaks or other control characters in it."
        for wrong, message in (
            ({"name": ""}, "The event needs a name."),
            ({"name": "   "}, "The event needs a name."),
            ({"name": " Spring"}, "The event's name can't start or end with a space."),
            (
                {"name": "Spring\nGathering"},
                "A name can't have tabs, line breaks or other control characters in it.",
            ),
            ({"place": "The\nmill"}, control),
            ({"place": "The\tmill"}, control),
            ({"place": "The\u2028mill"}, control),
            (
                {"place": "The \u202emill"},
                "The place can't have characters that turn the direction of writing round.",
            ),
            ({"ends_at": STARTS}, "The event has to end after it starts."),
            ({"ends_at": STARTS - HOUR}, "The event has to end after it starts."),
            ({"capacity": 0}, "The capacity is from 1 to 10,000, or empty for no limit."),
            ({"capacity": 10_001}, "The capacity is from 1 to 10,000, or empty for no limit."),
            ({"starts_at": STARTS.replace(second=30)}, "Give times to the minute."),
            (
                {"starts_at": STARTS.replace(year=1), "ends_at": STARTS},
                "Give a year from 2000 to 2999.",
            ),
            ({"ends_at": STARTS.replace(year=9999)}, "Give a year from 2000 to 2999."),
            ({"status": ISSUED}, "An event is never Issued."),
        ):
            with self.subTest(wrong):
                self.assert_refused(message, Create(Event(**good | wrong)))
        self.assertFalse(Event.all_objects.exists())
        for right in (
            {},
            {"place": ""},
            {"place": "The old mill, by the ford"},
            {"capacity": 1},
            {"capacity": 10_000},
            {"capacity": None},
        ):
            with self.subTest(right):
                save(Create(Event(**good | right)), by=SYSTEM)
        for name, value in (
            ("name", "n" * 201),
            ("place", "p" * 201),
            ("description", "d" * 2001),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                save(Create(Event(**good | {name: value})), by=SYSTEM)
        longest = {"name": "n" * 200, "place": "p" * 200, "description": "d" * 2000}
        save(Create(Event(**good | longest)), by=SYSTEM)

    def test_a_change_is_held_to_the_same_rules(self):
        made = event()
        self.assert_refused(
            "The event has to end after it starts.",
            self.change(made, starts_at=STARTS + 8 * HOUR),
        )
        self.assert_refused("The event needs a name.", self.change(made, name=""))
        self.assertEqual((stored(made).starts_at, stored(made).name), (STARTS, "Spring Gathering"))

    def test_only_a_draft_can_be_deleted(self):
        draft, live = event(), published_event()
        self.assert_refused("Only a Draft event can be deleted.", Delete(live))
        self.assertFalse(stored(live).deleted)
        save(Delete(draft), by=SYSTEM)
        self.assertTrue(stored(draft).deleted)
        save(Restore(draft), by=SYSTEM)
        self.assertFalse(stored(draft).deleted)

    def test_a_published_event_can_be_edited_but_not_made_a_draft_again(self):
        made = event()
        move(made, WORKING, SYSTEM, allowed=STEPS)
        save(self.change(made, starts_at=STARTS + HOUR, name="Late Spring"), by=SYSTEM)
        self.assertEqual(stored(made).name, "Late Spring")
        with self.assertRaises(Refusal):
            move(made, DRAFT, SYSTEM, allowed=STEPS)
        self.assert_refused(
            "A published event can't be made a Draft again.", Update(made, {"status": DRAFT})
        )
        self.assert_refused("An event is never Issued.", Update(made, {"status": ISSUED}))
        self.assertEqual(stored(made).status, WORKING)

    def test_a_draft_is_published_before_anything_else(self):
        made = event()
        self.assert_refused(
            "A Draft event can only be published.", Update(made, {"status": COMMITTED})
        )
        self.assertEqual(stored(made).status, DRAFT)

    def test_the_event_a_change_belongs_to_is_itself(self):
        made = event()
        self.assertEqual(made.event_id_for_log(), made.pk)


class NextEventTests(BunnyTestCase):
    def test_next_event_and_started_between(self):
        first = published_event("First", starts=STARTS)
        second = published_event("Second", starts=STARTS + 100 * HOUR)
        event("Draft", starts=STARTS - 100 * HOUR, lasts=1000 * HOUR)
        gone = event("Deleted", starts=STARTS - 100 * HOUR, lasts=1000 * HOUR)
        save(Delete(gone), by=SYSTEM)
        self.assertEqual(list(published()), [first, second])
        # Over at the moment it ends.
        self.assertEqual(next_event(STARTS - 1000 * HOUR), first)
        self.assertEqual(next_event(first.ends_at - MINUTE), first)
        self.assertEqual(next_event(first.ends_at), second)
        self.assertIsNone(next_event(second.ends_at))
        # After the first moment, up to and including the last.
        self.assertTrue(started_between(STARTS - MINUTE, STARTS))
        self.assertFalse(started_between(STARTS, STARTS + MINUTE))
        self.assertFalse(started_between(STARTS - HOUR, STARTS - MINUTE))
        self.assertTrue(started_between(STARTS - HOUR, STARTS + HOUR))
        # The Drafts began in here.
        self.assertFalse(started_between(STARTS - 200 * HOUR, STARTS - MINUTE))

    def test_a_closed_event_is_still_published(self):
        made = published_event()
        save(Update(made, {"status": COMMITTED}), by=SYSTEM)
        self.assertEqual(list(published()), [made])
        self.assertTrue(started_between(STARTS - MINUTE, STARTS))
