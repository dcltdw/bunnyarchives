"""core.editing: a form that saves only what was changed on it, and notices a conflict."""

import datetime
import uuid

from django.core import signing

from core.editing import Unreadable, changed, loaded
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

    def test_a_part_the_form_did_not_show_is_left_alone(self):
        state, boxes = self.form()
        update = changed(state, self.stored(), boxes | {"allergy": "none", "title": "Dinner"})
        self.assertEqual(update.values, {"title": "Dinner"})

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
