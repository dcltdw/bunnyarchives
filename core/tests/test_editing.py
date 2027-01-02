"""core.editing: a form that saves only what was changed on it, and notices a conflict."""

import datetime
import uuid

from django.core import signing
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.editing import (
    Unreadable,
    asked_about,
    changed,
    changed_since_asked,
    loaded,
    reloaded,
    same_as_asked,
)
from core.merge import Refused, save_or_keep
from core.models import AwaitingMerge
from core.save import SYSTEM, Actor, Create, Delete, Update, save, versions
from core.testing import BunnyTestCase
from core.tests.models import Note, Sample

PARTS = ("title", "body", "status")
ada, bea = Actor(uuid.uuid4()), Actor(uuid.uuid4())


class EditingTests(BunnyTestCase):
    def setUp(self):
        self.note = Note(title="Supper", body="Soup", allergy="made-up nuts")
        save(Create(self.note), by=SYSTEM)

    def stored(self):
        return Note.all_objects.get(pk=self.note.pk)

    def form(self):
        """What a form was loaded with, and what is then in its boxes."""
        record = self.stored()
        state = loaded(record, PARTS)
        return state, {name: getattr(record, name) for name in PARTS}

    def send(self, form, by, **typed):
        """Send it, with some boxes typed in."""
        state, boxes = form
        update = changed(state, self.stored(), boxes | typed)
        return None if update is None else save_or_keep(update, by=by)

    def test_two_people_editing_different_boxes_both_save(self):
        one, two = self.form(), self.form()
        self.send(one, ada, title="Dinner")
        self.assertNotIsInstance(self.send(two, bea, body="Stew"), Refused)
        self.assertEqual((self.stored().title, self.stored().body), ("Dinner", "Stew"))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_two_people_editing_one_box_keeps_the_second_as_awaiting_merge(self):
        one, two = self.form(), self.form()
        self.send(one, ada, title="Dinner")
        self.assertIsInstance(self.send(two, bea, title="Lunch"), Refused)
        self.assertEqual(self.stored().title, "Dinner")
        kept = AwaitingMerge.objects.get()
        self.assertEqual(
            (kept.owner_id, kept.part, kept.submitted), (bea.person_id, "title", "Lunch")
        )

    def test_an_untouched_box_changes_nothing_though_someone_else_changed_it(self):
        one, two = self.form(), self.form()
        self.send(one, ada, title="Dinner", status="old")
        update = changed(two[0], self.stored(), two[1] | {"body": "Stew"})
        self.assertEqual(update.values, {"body": "Stew"})
        self.assertEqual(set(update.based_on), {"body"})
        save_or_keep(update, by=bea)
        self.assertEqual((self.stored().title, self.stored().status), ("Dinner", "old"))

    def test_nothing_typed_is_no_change(self):
        form = self.form()
        self.assertIsNone(self.send(form, ada))
        # Line endings as a browser sends them are not an edit.
        self.note_has_lines()
        form = self.form()
        self.assertIsNone(self.send(form, ada, body="one\r\ntwo"))

    def note_has_lines(self):
        note = self.stored()
        save(Update(note, {"body": "one\ntwo"}, versions(note)), by=SYSTEM)

    def test_a_form_sent_twice_is_no_conflict(self):
        form = self.form()
        self.send(form, ada, title="Dinner", body="Stew")
        again = self.send(form, ada, title="Dinner", body="Stew")
        self.assertEqual(again.changes, ())
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_the_change_is_based_on_the_versions_that_were_shown(self):
        shown = versions(self.note)
        state, boxes = self.form()
        self.send(self.form(), ada, title="Dinner")
        update = changed(state, self.stored(), boxes | {"title": "Lunch"})
        self.assertEqual(update.based_on, {"title": shown["title"]})

    def test_a_box_the_state_lacks_makes_the_form_unreadable(self):
        """Dropping it would lose what was typed, and say nothing. It happens honestly: an update
        adds a box, or a tag is gained, while the form is open.
        """
        state, boxes = self.form()
        with self.assertRaises(Unreadable) as refused:
            changed(state, self.stored(), boxes | {"allergy": "made-up secret"})
        self.assertIn("allergy", str(refused.exception))
        self.assertNotIn("made-up secret", str(refused.exception))
        self.assertEqual(self.stored().allergy, "made-up nuts")

    def test_loading_takes_no_write_lock(self):
        """Opening a form mustn't make everyone who is saving wait."""
        record = self.stored()
        with CaptureQueriesContext(connection) as queries:
            loaded(record, PARTS)
        # One query, which sees the values and their versions at one moment.
        self.assertEqual([q["sql"].split()[0] for q in queries], ["SELECT"])

    def test_times_and_dates_are_compared_as_such(self):
        moment = datetime.datetime(2027, 1, 2, 23, 4, tzinfo=datetime.UTC)
        sample = Sample(moment=moment, day=datetime.date(2027, 1, 2), count=3)
        save(Create(sample), by=SYSTEM)
        parts = ("moment", "day", "count", "ref")
        state = loaded(sample, parts)
        elsewhere = moment.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
        typed = {"moment": elsewhere, "day": datetime.date(2027, 1, 2), "count": 3, "ref": None}
        self.assertIsNone(changed(state, sample, typed))
        later = moment + datetime.timedelta(minutes=1)
        update = changed(state, sample, typed | {"moment": later})
        self.assertEqual(update.values, {"moment": later})

    def test_a_link_to_another_record_is_compared_by_what_it_links_to(self):
        other = Note(title="Other")
        save(Create(other), by=SYSTEM)
        sample = Sample(note=self.note)
        save(Create(sample), by=SYSTEM)
        state = loaded(sample, ("note",))
        self.assertIsNone(changed(state, sample, {"note": self.note}))
        self.assertEqual(changed(state, sample, {"note": other}).values, {"note": other.pk})

    def test_loading_brings_the_record_up_to_date(self):
        """So that what the form shows is what the state says it showed."""
        stale = self.stored()
        save(Update(self.note, {"title": "Dinner"}, versions(self.note)), by=SYSTEM)
        loaded(stale, PARTS)
        self.assertEqual(stale.title, "Dinner")

    def test_reloading_says_whether_anything_shown_has_changed(self):
        state, _ = self.form()
        self.assertFalse(reloaded(state, self.stored(), PARTS, ("body",))[1])
        self.send(self.form(), ada, title="Dinner")
        self.assertTrue(reloaded(state, self.stored(), PARTS, ("body",))[1])

    def test_a_form_shown_again_takes_what_was_not_typed_in_as_it_is_now(self):
        state, boxes = self.form()
        stale = self.stored()
        self.send(self.form(), ada, title="Dinner", status="old")
        state, _ = reloaded(state, stale, PARTS, ("body",))
        self.assertEqual((stale.title, stale.status), ("Dinner", "old"))  # to fill the boxes from
        now = {name: getattr(stale, name) for name in PARTS}
        update = changed(state, self.stored(), now | {"body": "Stew"})
        self.assertEqual(update.values, {"body": "Stew"})
        self.assertNotIsInstance(save_or_keep(update, by=bea), Refused)

    def test_a_box_typed_in_is_still_a_change_after_the_form_is_shown_again(self):
        """And still one made to what was shown when it was typed in."""
        state, boxes = self.form()
        self.send(self.form(), ada, title="Dinner")
        state, _ = reloaded(state, self.stored(), PARTS, ("title",))
        update = changed(state, self.stored(), boxes | {"title": "Lunch"})
        self.assertIsInstance(save_or_keep(update, by=bea), Refused)
        self.assertEqual(self.stored().title, "Dinner")

    def test_only_a_state_of_this_record_is_reloaded(self):
        state, _ = self.form()
        other = Note(title="Other")
        save(Create(other), by=SYSTEM)
        for sent, record in (("", self.note), (state, other)):
            with self.assertRaises(Unreadable):
                reloaded(sent, record, PARTS, ())

    def holds(self, state):
        """What anyone can read in a state: it is signed, not hidden."""
        return signing.loads(state, salt="core.editing")["parts"]

    def test_a_form_shown_again_holds_nothing_the_viewer_may_no_longer_see(self):
        state = loaded(self.stored(), ("title", "allergy"))
        note = self.stored()
        save(Update(note, {"allergy": "made-up shellfish"}, versions(note)), by=SYSTEM)
        self.assertIsNone(changed(state, self.stored(), {"title": "Supper"}))
        new, moved = reloaded(state, self.stored(), ("title",), ())
        self.assertEqual(list(self.holds(new)), ["title"])
        self.assertNotIn("made-up", str(self.holds(new)))
        self.assertFalse(moved)  # which would say that it had changed

    def test_a_part_the_form_newly_shows_is_taken_as_it_is_now(self):
        state = loaded(self.stored(), ("title",))
        new, moved = reloaded(state, self.stored(), ("title", "body"), ("title",))
        self.assertFalse(moved)  # nothing was shown of it before
        self.assertEqual(self.holds(new)["body"], self.holds(loaded(self.stored(), PARTS))["body"])
        self.assertEqual(changed(new, self.stored(), {"body": "Stew"}).values, {"body": "Stew"})

    def test_a_box_the_state_lacks_cannot_be_kept(self):
        # Whoever typed in it was never shown what is stored, and would overwrite it unseen.
        state = loaded(self.stored(), ("title",))
        with self.assertRaises(Unreadable):
            reloaded(state, self.stored(), ("title", "body"), ("body",))

    def test_only_a_box_the_form_shows_can_be_kept(self):
        state, _ = self.form()
        with self.assertRaises(ValueError) as refused:
            reloaded(state, self.stored(), ("title",), ("body",))
        self.assertIn("body", str(refused.exception))

    def test_an_altered_state_or_another_records_is_unreadable(self):
        state, boxes = self.form()
        other = Note(title="Supper", body="Soup")
        save(Create(other), by=SYSTEM)
        sample = Sample()
        save(Create(sample), by=SYSTEM)
        forged = signing.dumps(signing.loads(state, salt="core.editing"), salt="core.role-form")
        for what, sent, record in (
            ("altered", state[:-1] + ("a" if state[-1] != "a" else "b"), self.note),
            ("nothing", "", self.note),
            ("another salt", forged, self.note),
            ("another record", state, other),
            ("another kind", loaded(sample, ("count",)), self.note),
        ):
            with self.subTest(what), self.assertRaises(Unreadable):
                changed(sent, record, boxes | {"title": "Dinner"})

    def test_the_state_holds_only_what_the_form_shows(self):
        state, _ = self.form()
        self.assertNotIn("made-up nuts", str(signing.loads(state, salt="core.editing")))

    def test_an_edit_of_a_record_deleted_meanwhile_is_kept(self):
        form = self.form()
        save(Delete(self.note), by=SYSTEM)
        self.assertIsInstance(self.send(form, ada, title="Dinner"), Refused)
        self.assertEqual(AwaitingMerge.objects.get().submitted, "Dinner")


class AskedTests(BunnyTestCase):
    """A question before a step carries what it showed, so that a yes is to what was read."""

    def setUp(self):
        self.note = Note(title="Supper", body="Soup")
        self.sample = Sample(count=3)
        save(Create(self.note), Create(self.sample), by=SYSTEM)

    def shown(self):
        return [
            (Note.all_objects.get(pk=self.note.pk), ("title", "body")),
            (Sample.all_objects.get(pk=self.sample.pk), ("count",)),
        ]

    def change(self, record, **values):
        save(Update(record, values, versions(record)), by=SYSTEM)

    def test_what_has_not_changed_since_it_was_read(self):
        state = asked_about(self.shown())
        self.change(self.note, status="old")  # which the question didn't show
        self.assertEqual(changed_since_asked(state, self.shown()), [])

    def test_the_records_that_have_changed_are_said(self):
        state = asked_about(self.shown())
        self.change(self.sample, count=4)
        self.assertEqual(changed_since_asked(state, self.shown()), [self.sample])
        self.change(self.note, body="Stew")
        self.assertEqual(changed_since_asked(state, self.shown()), [self.note, self.sample])

    def test_changed_and_changed_back_is_what_was_read(self):
        state = asked_about(self.shown())
        self.change(self.note, title="Dinner")
        self.change(self.note, title="Supper")
        self.assertEqual(changed_since_asked(state, self.shown()), [])

    def test_what_was_not_shown_counts_as_changed(self):
        state = asked_about(self.shown()[:1])
        self.assertEqual(changed_since_asked(state, self.shown()), [self.sample])
        more = [(self.note, ("title", "body", "status"))]
        self.assertEqual(changed_since_asked(state, more), [self.note])

    def test_both_bring_the_records_up_to_date(self):
        stale = [(self.note, ("title",))]
        self.change(Note.all_objects.get(pk=self.note.pk), title="Dinner")
        state = asked_about(stale)
        self.assertEqual(self.note.title, "Dinner")
        self.change(Note.all_objects.get(pk=self.note.pk), title="Lunch")
        changed_since_asked(state, stale)
        self.assertEqual(self.note.title, "Lunch")

    def test_only_what_a_question_carried_is_read(self):
        state = asked_about(self.shown())
        for sent in ("", state + "x", loaded(self.note, ("title", "body"))):
            with self.subTest(sent[:10]), self.assertRaises(Unreadable):
                changed_since_asked(sent, self.shown())
        with self.assertRaises(Unreadable):  # nor is it a form's state
            changed(state, self.note, {"title": "Dinner"})

    def test_a_question_about_a_whole_set_is_met_only_by_that_set(self):
        """Approval, say: one record added or taken out since is a change, not only an edit."""
        state = asked_about(self.shown())
        self.assertIs(same_as_asked(state, self.shown()), True)
        self.assertIs(same_as_asked(state, self.shown()[::-1]), True)  # the order is nothing
        third = Note(title="Breakfast", body="Eggs")
        save(Create(third), by=SYSTEM)
        added = [*self.shown(), (third, ("title", "body"))]
        for given in (self.shown()[:1], self.shown()[1:], added, [added[2], added[1]], []):
            with self.subTest(len(given)):
                self.assertIs(same_as_asked(state, given), False)

    def test_a_whole_set_with_one_value_or_part_different_is_not_the_same(self):
        state = asked_about(self.shown())
        self.change(self.note, status="old")  # which the question didn't show
        self.assertIs(same_as_asked(state, self.shown()), True)
        more = [(self.note, ("title", "body", "status")), self.shown()[1]]
        self.assertIs(same_as_asked(state, more), False)
        self.assertIs(same_as_asked(state, [(self.note, ("title",)), self.shown()[1]]), False)
        self.change(self.sample, count=4)
        self.assertIs(same_as_asked(state, self.shown()), False)

    def test_a_whole_set_is_read_only_from_a_question(self):
        state = asked_about(self.shown())
        for sent in ("", state + "x", loaded(self.note, ("title", "body"))):
            with self.subTest(sent[:10]), self.assertRaises(Unreadable):
                same_as_asked(sent, self.shown())

    def test_the_whole_set_check_brings_the_records_up_to_date(self):
        stale = [(self.note, ("title",))]
        state = asked_about(stale)
        self.change(Note.all_objects.get(pk=self.note.pk), title="Dinner")
        self.assertIs(same_as_asked(state, stale), False)
        self.assertEqual(self.note.title, "Dinner")

    def test_a_record_given_twice_is_a_mistake(self):
        """It would be kept once, with whichever parts came last."""
        twice = [(self.note, ("title",)), (Note.all_objects.get(pk=self.note.pk), ("body",))]
        state = asked_about(self.shown())
        for asking in (
            lambda: asked_about(twice),
            lambda: changed_since_asked(state, twice),
            lambda: same_as_asked(state, iter(twice)),
        ):
            with self.assertRaisesMessage(ValueError, "given twice"):
                asking()
