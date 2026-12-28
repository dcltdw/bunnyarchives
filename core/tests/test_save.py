import datetime
import json
import uuid
from unittest import mock

from django.db import IntegrityError
from django.db.models import F

from core import save as saving
from core.models import Change, PartVersion
from core.save import (
    SYSTEM,
    Actor,
    Create,
    Refusal,
    StaleEdit,
    Update,
    after_save,
    from_log,
    save,
    to_log,
    versions,
)
from core.testing import BunnyTestCase
from core.tests.models import Note, Sample

ada = Actor(uuid.uuid4())
bea = Actor(uuid.uuid4())

PARTS = ["title", "body", "status", "allergy", "secret"]
MOMENT = datetime.datetime(2027, 1, 2, 23, 4, 5, 6, tzinfo=datetime.UTC)
EVERY_TYPE = {
    "count": 1234567,
    "flag": True,
    "ref": uuid.UUID("12345678-1234-5678-1234-567812345678"),
    "day": datetime.date(2027, 1, 2),
    "moment": MOMENT,
    "data": {"list": [1, None, True], "name": "é"},
}


class SaveTestCase(BunnyTestCase):
    def make(self, **values):
        note = Note(**{"title": "A", **values})
        save(Create(note), by=ada)
        return note

    def stored(self, record):
        return type(record).all_objects.get(pk=record.pk)

    def state(self, note):
        """Everything saving `note` could have touched."""
        return (
            Note.all_objects.filter(pk=note.pk).values().get(),
            versions(note),
            list(Change.objects.values_list("id", flat=True)),
            list(PartVersion.objects.order_by("record_id", "part").values_list("change_id")),
        )

    def remember(self, note):
        self.remembered = self.state(note)

    def assert_unchanged(self, note):
        self.assertEqual(self.state(note), self.remembered)


class CreateTests(SaveTestCase):
    def test_create_logs_one_line_for_the_record_and_one_per_part(self):
        done = save(Create(Note(title="A")), by=ada)
        self.assertEqual(
            [c.part for c in done.changes], ["", "title", "body", "status", "allergy", "secret"]
        )
        self.assertEqual({c.action_id for c in done.changes}, {done.action_id})
        self.assertEqual(done.superseded, ())

    def test_each_line_says_who_when_where_and_what(self):
        note = Note(title="A")
        done = save(Create(note), by=ada)
        lines = list(Change.objects.all())
        self.assertEqual([line.id for line in lines], [c.id for c in done.changes])
        self.assertEqual([line.seq for line in lines], sorted(line.seq for line in lines))
        self.assertEqual([line.seq for line in lines], [c.seq for c in done.changes])
        for line in lines:
            self.assertEqual(
                (line.op, line.record_kind, line.record_id, line.actor_id, line.root_mode),
                ("create", "note", note.pk, ada.person_id, False),
            )
            self.assertEqual((line.made_where, line.based_on, line.event_id), ("site", None, None))
            self.assertEqual(line.made_at, line.received_at)
            self.assertEqual(line.made_at.utcoffset(), datetime.timedelta(0))
            self.assertEqual((line.medical, line.superseded), (line.part == "allergy", False))
        self.assertEqual(len({line.id for line in lines}), 6)
        self.assertEqual([line.before for line in lines], [None] * 6)
        self.assertEqual([line.after for line in lines], [None, "A", "", "new", "", None])

    def test_record_says_when_it_was_made_and_by_whom(self):
        note = Note(title="A", created_by=uuid.uuid4(), created_at=MOMENT)
        done = save(Create(note), by=ada)
        for record in (note, self.stored(note)):
            self.assertEqual(record.created_by, ada.person_id)  # not what the caller claimed
            self.assertEqual(record.created_at, done.changes[0].made_at)
        self.assertFalse(note._state.adding)

    def test_a_record_cannot_be_created_already_deleted(self):
        for mark in ("deleted", "deleted_by_parent"):
            with self.subTest(mark):
                self.assertRaises(ValueError, save, Create(Note(**{mark: True})), by=ada)
        self.assertEqual(Note.all_objects.count(), 0)

    def test_the_time_it_was_made_can_be_given(self):
        earlier = datetime.datetime(
            2025, 1, 1, 7, tzinfo=datetime.timezone(datetime.timedelta(hours=-5))
        )
        done = save(Create(Note()), by=ada, made_at=earlier)
        line = Change.objects.filter(id=done.changes[0].id).get()
        self.assertEqual(line.made_at, earlier)
        self.assertEqual(done.changes[0].made_at.utcoffset(), datetime.timedelta(0))
        self.assertGreater(line.received_at, line.made_at)

    def test_a_time_with_no_time_zone_is_refused(self):
        with self.assertRaises(ValueError):
            save(Create(Note()), by=ada, made_at=datetime.datetime(2025, 1, 1, 7))
        self.assertEqual(Change.objects.count(), 0)


class UpdateTests(SaveTestCase):
    def test_version_is_the_id_of_the_last_change(self):
        note = self.make()
        done = save(Update(note, {"title": "B"}, versions(note)), by=ada)
        self.assertEqual(versions(note)["title"], done.changes[0].id)

    def test_versions_names_every_part(self):
        done = save(Create(Note()), by=ada)
        note = Note.objects.get()
        self.assertEqual(versions(note), {c.part: c.id for c in done.changes[1:]})
        self.assertEqual(versions(Note()), dict.fromkeys(PARTS))

    def test_the_line_holds_before_after_and_the_version_it_was_based_on(self):
        note = self.make()
        old = versions(note)
        stale_copy = self.stored(note)
        stale_copy.title = "what the caller happens to be holding"
        done = save(Update(stale_copy, {"title": "B"}, old), by=bea)
        (line,) = done.changes
        self.assertEqual((line.op, line.part, line.before, line.after), ("update", "title", "A", "B"))
        self.assertEqual((line.based_on, line.actor_id), (old["title"], bea.person_id))
        self.assertEqual(self.stored(note).title, "B")
        self.assertEqual(stale_copy.title, "B")

    def test_stale_edit_writes_nothing(self):
        note = self.make()
        old = versions(note)
        save(Update(note, {"title": "B"}, old), by=ada)
        self.remember(note)
        with self.assertRaises(StaleEdit) as e:
            save(Update(note, {"title": "C", "status": "done"}, old), by=bea)
        self.assertEqual(e.exception.parts, ("title",))
        self.assert_unchanged(note)
        self.assertEqual(e.exception.stale, (("note", note.pk, "title"),))
        self.assertEqual(note.title, "B")  # the caller's copy is left alone too

    def test_every_stale_part_of_every_record_is_named(self):
        first, second = self.make(), self.make()
        old_first, old_second = versions(first), versions(second)
        save(Update(first, {"title": "B"}, old_first), by=ada)
        save(Update(second, {"body": "B", "allergy": "B"}, old_second), by=ada)
        with self.assertRaises(StaleEdit) as e:
            save(
                Update(first, {"title": "C", "body": "C"}, old_first),
                Update(second, {"allergy": "secret-C", "body": "C"}, old_second),
                by=bea,
            )
        self.assertEqual(e.exception.parts, ("title", "body", "allergy"))
        self.assertEqual(
            e.exception.stale,
            (("note", first.pk, "title"), ("note", second.pk, "body"), ("note", second.pk, "allergy")),
        )
        self.assertNotIn("secret-C", str(e.exception) + repr(e.exception))
        self.assertEqual(self.stored(first).body, "")

    def test_edits_to_different_parts_do_not_conflict(self):
        note = self.make()
        old = versions(note)
        save(Update(note, {"title": "B"}, old), by=ada)
        save(Update(note, {"body": "x"}, old), by=bea)
        self.assertEqual((self.stored(note).title, self.stored(note).body), ("B", "x"))

    def test_content_needs_the_version_it_was_based_on(self):
        note = self.make()
        self.remember(note)
        self.assertRaises(ValueError, save, Update(note, {"title": "B"}), by=ada)
        self.assert_unchanged(note)

    def test_a_version_given_as_text_is_refused_rather_than_called_stale(self):
        note = self.make()
        old = versions(note)
        self.remember(note)
        as_a_form_sends_it = {"title": str(old["title"])}
        with self.assertRaisesMessage(ValueError, "title"):
            save(Update(note, {"title": "B"}, as_a_form_sends_it), by=ada)
        self.assert_unchanged(note)

    def test_state_needs_no_version_and_ignores_an_old_one(self):
        note = self.make()
        old = versions(note)
        save(Update(note, {"status": "called"}), by=ada)
        done = save(Update(note, {"status": "started"}, old), by=bea)
        self.assertEqual((done.changes[0].after, done.changes[0].based_on), ("started", None))
        self.assertEqual(versions(note)["status"], done.changes[0].id)

    def test_an_unchanged_value_is_not_an_edit_even_from_an_old_version(self):
        note = self.make()
        old = versions(note)
        save(Update(note, {"title": "B"}, old), by=ada)
        self.remember(note)
        done = save(Update(note, {"title": "B"}, old), by=ada)
        self.assertEqual(done.changes, ())
        self.assert_unchanged(note)

    def test_only_what_changes_is_logged(self):
        note = self.make()
        done = save(Update(note, {"status": "new", "body": "x", "title": "A"}, versions(note)), by=ada)
        self.assertEqual([c.part for c in done.changes], ["body"])

    def test_unchanged_text_with_browser_line_endings_is_not_an_edit(self):  # Review Focus 2
        note = self.make(body="one\ntwo")
        done = save(Update(note, {"body": "one\r\ntwo"}, versions(note)), by=ada)
        self.assertEqual(done.changes, ())
        self.assertEqual(note.body, "one\ntwo")

    def test_text_is_stored_with_one_kind_of_line_ending(self):
        note = self.make(body="one\r\ntwo\rthree")
        self.assertEqual((note.body, self.stored(note).body), ("one\ntwo\nthree",) * 2)
        done = save(Update(note, {"body": "four\r\nfive"}, versions(note)), by=ada)
        self.assertEqual((done.changes[0].after, self.stored(note).body), ("four\nfive",) * 2)

    def test_a_record_can_be_made_and_edited_in_one_action(self):
        note = Note(title="A")
        done = save(Create(note), Update(note, {"title": "B"}), by=ada)
        self.assertEqual((note.title, self.stored(note).title), ("B", "B"))
        self.assertEqual(versions(note)["title"], done.changes[-1].id)

    def test_a_record_that_was_never_saved_cannot_be_updated(self):
        with self.assertRaises(Note.DoesNotExist):
            save(Update(Note(), {"status": "done"}), by=ada)


class SensitiveValueTests(SaveTestCase):
    def test_credentials_are_logged_without_values(self):
        note = self.make()
        line = save(Update(note, {"secret": "s3cret"}), by=ada).changes[0]
        self.assertEqual((line.part, line.before, line.after), ("secret", None, None))
        self.assertEqual(self.stored(note).secret, "s3cret")

    def test_no_credential_value_is_anywhere_in_the_log(self):
        note = self.make(secret="first-s3cret")
        save(Update(note, {"secret": "second-s3cret"}), by=ada)
        self.assertNotIn("s3cret", json.dumps(list(Change.objects.values()), default=str))

    def test_an_unchanged_credential_is_not_logged(self):
        note = self.make(secret="s3cret")
        self.assertEqual(save(Update(note, {"secret": "s3cret"}), by=ada).changes, ())

    def test_medical_lines_are_marked(self):
        note = self.make()
        done = save(Update(note, {"allergy": "nuts", "status": "done"}, versions(note)), by=ada)
        marked = {line.part: line.medical for line in done.changes}
        self.assertEqual(marked, {"status": False, "allergy": True})
        self.assertTrue(Change.objects.filter(id=done.changes[-1].id).get().medical)

    def test_values_are_left_out_of_what_an_update_looks_like(self):
        self.assertNotIn("s3cret", repr(Update(Note(), {"secret": "s3cret"})))


class MarkTests(SaveTestCase):
    def test_ordinary_lines_are_not_marked_always_logged(self):
        done = save(Create(Note()), by=ada)
        self.assertEqual({c.always_logged for c in done.changes}, {False})

    def test_root_lines_are_always_logged(self):
        root = Actor(ada.person_id, root_mode=True)
        done = save(Create(Note()), by=root)
        self.assertEqual({(c.root_mode, c.always_logged) for c in done.changes}, {(True, True)})

    def test_kinds_can_be_always_logged(self):
        with mock.patch.object(Note, "always_logged", True):
            done = save(Create(Note()), by=ada)
        self.assertEqual({(c.root_mode, c.always_logged) for c in done.changes}, {(False, True)})

    def test_lines_say_which_event_the_record_belongs_to(self):
        event = uuid.uuid4()
        with mock.patch.object(Note, "event_id_for_log", lambda self: event):
            done = save(Create(Note()), by=ada)
        self.assertEqual({c.event_id for c in done.changes}, {event})

    def test_the_system_has_no_person(self):
        done = save(Create(Note()), by=SYSTEM)
        self.assertEqual({c.actor_id for c in done.changes}, {None})


class AllOrNothingTests(SaveTestCase):
    def test_a_failing_op_undoes_the_whole_action(self):
        note = self.make()
        self.remember(note)
        new = Note(title="new")
        edit = Update(note, {"title": "B"}, versions(note))
        for failing, error in (
            (Update(note, {"nope": 1}), ValueError),
            (Create(Note(id=note.id)), IntegrityError),
        ):
            with self.subTest(error.__name__):
                self.assertRaises(error, save, edit, Create(new), failing, by=ada)
                self.assert_unchanged(note)
                self.assertEqual(Note.all_objects.count(), 1)
                # The caller's objects don't claim to have been saved.
                self.assertEqual(note.title, "A")
                self.assertTrue(new._state.adding)
                self.assertIsNone(new.created_at)

    def test_something_that_is_not_an_operation_is_refused(self):
        self.assertRaises(TypeError, save, Note(), by=ada)


class CheckTests(SaveTestCase):
    def setUp(self):
        patcher = mock.patch.object(saving, "_checks", [])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_after_save_check_can_refuse(self):
        note = self.make()
        self.remember(note)

        @after_save("note")
        def never(ops, by):
            raise Refusal("Not that.")

        with self.assertRaisesMessage(Refusal, "Not that."):
            save(Update(note, {"title": "B"}, versions(note)), by=ada)
        self.assert_unchanged(note)
        self.assertEqual(note.title, "A")

    def test_checks_see_what_was_written_and_run_once_for_their_kinds(self):
        seen = []

        @after_save("note", "sample")
        def look(ops, by):
            seen.append((ops, by, Note.objects.count(), Change.objects.count()))

        @after_save("role")
        def never(ops, by):
            self.fail("this action has no role in it")

        ops = (Create(Note()), Create(Sample()))
        save(*ops, by=ada)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], (ops, ada, 1, Change.objects.count()))


class TypeTests(SaveTestCase):
    def test_saving_a_field_that_is_not_listed_is_refused(self):
        note = self.make()
        for name in ("id", "created_at", "created_by", "deleted", "deleted_by_parent", "nope"):
            with self.subTest(name), self.assertRaisesMessage(ValueError, name):
                save(Update(note, {name: None}), by=ada)

    def test_every_field_of_a_record_type_must_be_listed(self):
        listed = {name: part for name, part in Note.parts.items() if name != "body"}
        with mock.patch.object(Note, "parts", listed):
            with self.assertRaisesMessage(ValueError, "body"):
                save(Create(Note()), by=ada)
        self.assertEqual(Note.all_objects.count(), 0)

    def test_every_field_type_survives_the_log(self):
        values = {Note._meta.get_field("title"): "é \n two", Note._meta.get_field("body"): ""}
        values.update({Sample._meta.get_field(name): value for name, value in EVERY_TYPE.items()})
        values[Sample._meta.get_field("note")] = uuid.uuid4()
        for field, value in values.items():
            with self.subTest(field.name):
                logged = json.loads(json.dumps(to_log(field, value)))
                self.assertEqual(from_log(field, logged), value)
                self.assertIs(type(from_log(field, logged)), type(value))
                self.assertIsNone(from_log(field, to_log(field, None)))

    def test_every_field_type_is_saved_and_read_back_from_the_log(self):
        note = self.make()
        sample = Sample(note=note, **EVERY_TYPE)
        save(Create(sample), by=ada)
        stored = self.stored(sample)
        lines = {c.part: c for c in Change.objects.filter(record_id=sample.pk)}
        for name, value in {**EVERY_TYPE, "note": note.pk}.items():
            with self.subTest(name):
                field = Sample._meta.get_field(name)
                self.assertEqual(getattr(stored, field.attname), value)
                self.assertEqual(from_log(field, lines[name].after), value)
        # Saving the same values again changes nothing.
        again = {**EVERY_TYPE, "note": note}
        self.assertEqual(save(Update(sample, again, versions(sample)), by=ada).changes, ())

    def test_values_in_other_forms_are_stored_in_the_usual_one(self):
        sample = Sample()
        save(Create(sample), by=ada)
        save(
            Update(sample, {"count": "5", "day": "2027-01-02"}, versions(sample)),
            by=ada,
        )
        self.assertEqual((sample.count, sample.day), (5, datetime.date(2027, 1, 2)))

    def test_values_that_would_have_to_be_altered_are_refused_without_quoting_them(self):
        sample = Sample()
        save(Create(sample), by=ada)
        note = self.make()
        lines = Change.objects.count()
        for record, name, value in (
            (sample, "count", "penicillin"),
            (sample, "count", 98765.5),
            (sample, "count", None),
            (sample, "count", F("count") + 1),
            (sample, "data", F("count")),
            (sample, "day", datetime.datetime(2027, 1, 2, 3, 4, tzinfo=datetime.UTC)),
            (sample, "day", "penicillin"),
            (sample, "moment", datetime.datetime(2027, 1, 2, 3, 4)),
            (sample, "data", {"penicillin"}),
            (sample, "data", (98765, 4)),
            (sample, "data", {98765: "penicillin"}),
            (sample, "data", float("nan")),
            (sample, "note", sample),
            (note, "title", 98765),
            (note, "secret", b"penicillin"),
        ):
            with self.subTest(name, value=value):
                with self.assertRaisesMessage(ValueError, name) as e:
                    save(Update(record, {name: value}, versions(record)), by=ada)
                self.assertNotIn("penicillin", str(e.exception))
                self.assertNotIn("98765", str(e.exception))
                self.assertTrue(e.exception.__suppress_context__ or not e.exception.__context__)
        self.assertEqual(Change.objects.count(), lines)
