"""Deleting, restoring and purging."""

import datetime
import uuid
from unittest import mock

from django.db import models
from django.test.utils import isolate_apps

from core import save as saving
from core.models import Change, PartVersion
from core.records import Part, PartKind, Record
from core.save import (
    SYSTEM,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    StaleEdit,
    Update,
    after_save,
    save,
    versions,
)
from core.tests.models import Folder, Line, Note, Page, Sample
from core.tests.test_save import SaveTestCase, ada, bea

LIVE = (False, False)
DELETED = (True, False)  # by its own delete
BY_PARENT = (True, True)


class FamilyTestCase(SaveTestCase):
    """A folder with two pages, each with a line."""

    def setUp(self):
        self.parent = Folder(name="parent")
        self.child_a = Page(folder=self.parent, title="a")
        self.child_b = Page(folder=self.parent, title="b")
        self.line_a = Line(page=self.child_a)
        self.line_b = Line(page=self.child_b)
        self.family = (self.parent, self.child_a, self.child_b, self.line_a, self.line_b)
        save(*(Create(record) for record in self.family), by=ada)

    def marks(self, record):
        stored = self.stored(record)
        return stored.deleted, stored.deleted_by_parent

    def all_marks(self):
        return [self.marks(record) for record in self.family]

    def deleted_ids(self):
        return {record.id for record in self.family if self.marks(record)[0]}


class DeleteTests(FamilyTestCase):
    def test_deleting_a_parent_marks_its_children(self):
        save(Delete(self.parent), by=ada)
        for child in (self.child_a, self.child_b):
            stored = self.stored(child)
            self.assertTrue(stored.deleted)
            self.assertTrue(stored.deleted_by_parent)
        self.assertEqual(self.marks(self.parent), DELETED)

    def test_restoring_a_parent_brings_its_children_back(self):
        save(Delete(self.parent), by=ada)
        save(Restore(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [LIVE] * 5)

    def test_restoring_leaves_a_child_deleted_separately(self):
        save(Delete(self.child_a), by=ada)
        save(Delete(self.parent), by=ada)
        save(Restore(self.parent), by=ada)
        self.assertEqual(self.deleted_ids() - {self.line_a.id}, {self.child_a.id})
        self.assertEqual(self.marks(self.child_a), DELETED)
        self.assertEqual(self.marks(self.line_a), BY_PARENT)  # still under a deleted page

    def test_grandchildren_follow_too(self):
        save(Delete(self.parent), by=ada)
        self.assertEqual((self.marks(self.line_a), self.marks(self.line_b)), (BY_PARENT,) * 2)
        save(Restore(self.parent), by=ada)
        self.assertEqual((self.marks(self.line_a), self.marks(self.line_b)), (LIVE,) * 2)

    def test_deleting_is_one_action(self):
        done = save(Delete(self.parent), by=ada)
        self.assertEqual({line.record_id for line in done.changes}, {r.id for r in self.family})
        self.assertEqual({line.action_id for line in done.changes}, {done.action_id})

    def test_each_deletion_and_restore_is_a_line_of_its_own(self):
        deleted = save(Delete(self.child_a), by=bea)
        restored = save(Restore(self.child_a), by=bea)
        lines = [*deleted.changes, *restored.changes]
        self.assertEqual(
            [(line.op, line.record_kind, line.record_id) for line in lines],
            [
                ("delete", "page", self.child_a.id),
                ("delete", "line", self.line_a.id),
                ("restore", "page", self.child_a.id),
                ("restore", "line", self.line_a.id),
            ],
        )
        self.assertEqual(len({line.id for line in lines}), 4)
        for line in lines:
            self.assertEqual((line.part, line.actor_id, line.medical), ("", bea.person_id, False))
        live = {"deleted": False, "deleted_by_parent": False}
        own = {"deleted": True, "deleted_by_parent": False}
        by_parent = {"deleted": True, "deleted_by_parent": True}
        stored = list(Change.objects.filter(id__in=[line.id for line in lines]))
        self.assertEqual(
            [(line.before, line.after) for line in stored],
            [(live, own), (live, by_parent), (own, live), (by_parent, live)],
        )

    def test_the_callers_object_is_brought_up_to_date(self):
        save(Delete(self.parent), by=ada)
        self.assertEqual((self.parent.deleted, self.parent.deleted_by_parent), DELETED)
        save(Restore(self.parent), by=ada)
        self.assertEqual((self.parent.deleted, self.parent.deleted_by_parent), LIVE)

    def test_ordinary_lists_leave_deleted_out(self):
        save(Delete(self.child_a), by=ada)
        self.assertEqual(list(Page.objects.all()), [self.child_b])
        self.assertEqual(set(Page.all_objects.all()), {self.child_a, self.child_b})

    def test_versions_of_parts_are_left_as_they_were(self):
        before = versions(self.parent)
        save(Delete(self.parent), by=ada)
        self.assertEqual(versions(self.parent), before)

    def assert_only_logged(self, done, op, marks):
        """One line, saying the marks stayed as they were, and now the mark's version."""
        (line,) = done.changes  # nothing under the record was touched
        held = dict(zip(("deleted", "deleted_by_parent"), marks))
        stored = Change.objects.filter(id=line.id).get()
        self.assertEqual(
            (stored.op, stored.record_id, stored.before, stored.after, stored.superseded),
            (op, self.parent.id, held, held, False),
        )
        version = PartVersion.objects.get(record_id=self.parent.pk, part="")
        self.assertEqual(version.change_id, line.id)

    def test_deleting_again_or_restoring_a_live_record_is_only_logged(self):
        stale = self.stored(self.parent)
        self.assert_only_logged(save(Restore(self.parent), by=ada), "restore", LIVE)
        self.assertEqual(self.all_marks(), [LIVE] * 5)
        save(Delete(self.parent), by=ada)
        self.assert_only_logged(save(Delete(stale), by=ada), "delete", DELETED)
        self.assertEqual((stale.deleted, stale.deleted_by_parent), DELETED)  # and now says so
        self.assertEqual(self.all_marks(), [DELETED] + [BY_PARENT] * 4)
        save(Restore(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [LIVE] * 5)

    def test_deleting_a_record_marked_by_its_parent_makes_it_a_separate_delete(self):
        save(Delete(self.parent), by=ada)
        done = save(Delete(self.child_a), by=ada)
        self.assertEqual([line.record_id for line in done.changes], [self.child_a.id])
        self.assertEqual(self.marks(self.child_a), DELETED)
        self.assertEqual(self.marks(self.line_a), BY_PARENT)
        save(Restore(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [LIVE, DELETED, LIVE, BY_PARENT, LIVE])

    def test_a_record_that_was_never_saved_cannot_be_deleted_or_restored(self):
        for op in (Delete(Folder()), Restore(Folder())):
            with self.subTest(type(op).__name__):
                self.assertRaises(Folder.DoesNotExist, save, op, by=ada)

    def test_only_records_can_be_deleted_or_restored(self):
        line = Change.objects.first()
        for op in (Delete(line), Restore(line)):
            with self.assertRaisesMessage(TypeError, "record"):
                save(op, by=ada)


class SeveralAtOnceTests(FamilyTestCase):
    def test_a_child_and_its_parent_deleted_together_in_either_order(self):
        save(Delete(self.child_a), Delete(self.parent), by=ada)
        save(Delete(self.parent), by=ada)  # already so
        self.assertEqual(self.marks(self.child_a), DELETED)
        save(Restore(self.parent), Restore(self.child_a), by=ada)
        self.assertEqual(self.all_marks(), [LIVE] * 5)

        save(Delete(self.parent), Delete(self.child_a), by=ada)
        self.assertEqual(self.marks(self.child_a), DELETED)
        self.assertEqual((self.child_a.deleted, self.child_a.deleted_by_parent), DELETED)

    def test_objects_say_what_a_later_operation_in_the_same_action_did_to_them(self):
        new = Page(folder=self.parent, title="c")
        save(
            Create(new),
            Update(self.child_b, {"title": "B"}, versions(self.child_b)),
            Delete(self.parent),
            by=ada,
        )
        for record in (new, self.child_b):
            self.assertEqual((record.deleted, record.deleted_by_parent), BY_PARENT)
            self.assertEqual(self.marks(record), BY_PARENT)

    def test_a_delete_and_a_restore_in_one_action_happen_in_that_order(self):
        save(Delete(self.parent), Restore(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [LIVE] * 5)
        self.assertEqual((self.parent.deleted, self.parent.deleted_by_parent), LIVE)

    def test_a_refused_operation_undoes_the_whole_action(self):
        save(Delete(self.child_a), by=ada)
        before = self.all_marks(), list(Change.objects.values_list("id", flat=True))
        with self.assertRaises(Refusal):
            save(Delete(self.child_b), Restore(self.line_a), by=ada)
        self.assertEqual(
            (self.all_marks(), list(Change.objects.values_list("id", flat=True))), before
        )
        self.assertFalse(self.child_b.deleted)


class UnderADeletedParentTests(FamilyTestCase):
    def test_a_child_cannot_be_restored_while_its_parent_is_deleted(self):
        save(Delete(self.child_a), by=ada)
        save(Delete(self.parent), by=ada)
        for child in (self.child_a, self.child_b, self.line_b):  # own delete, by parent, deeper
            with self.subTest(child.kind, child=child.pk):
                with self.assertRaisesMessage(Refusal, "Restore that one first"):
                    save(Restore(child), by=ada)
        self.assertEqual(self.marks(self.child_b), BY_PARENT)

    def test_a_child_cannot_be_added_under_a_deleted_parent(self):
        save(Delete(self.parent), by=ada)
        for record in (Page(folder=self.parent), Line(page=self.child_a)):
            with self.subTest(record.kind):
                with self.assertRaisesMessage(Refusal, "has been deleted"):
                    save(Create(record), by=ada)
                self.assertTrue(record._state.adding)
        self.assertEqual((Page.all_objects.count(), Line.all_objects.count()), (2, 2))

    def test_a_record_cannot_be_moved_under_a_deleted_parent(self):
        other = Folder(name="other")
        save(Create(other), Delete(other), by=ada)
        with self.assertRaisesMessage(Refusal, "has been deleted"):
            save(Update(self.child_a, {"folder": other}), by=ada)
        self.assertEqual(self.stored(self.child_a).folder_id, self.parent.id)

    def test_a_record_deleted_with_its_parent_cannot_be_moved(self):
        other = Folder(name="other")
        save(Create(other), Delete(self.parent), by=ada)
        for target in (other, None):
            with self.subTest(target=target):
                with self.assertRaisesMessage(Refusal, "deleted"):
                    save(Update(self.child_a, {"folder": target}), by=ada)
        self.assertEqual(self.stored(self.child_a).folder_id, self.parent.id)

    def test_a_live_record_can_be_moved_to_a_live_parent(self):
        other = Folder(name="other")
        save(Create(other), Update(self.child_a, {"folder": other}), by=ada)
        save(Delete(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [DELETED, LIVE, BY_PARENT, LIVE, BY_PARENT])


class ChangingDeletedRecordsTests(SaveTestCase):
    def test_a_content_change_to_a_deleted_record_is_stale(self):
        note = self.make()
        current = versions(note)
        save(Delete(note), by=ada)
        self.remember(note)
        with self.assertRaises(StaleEdit) as e:
            save(Update(note, {"title": "B", "status": "done"}, current), by=bea)
        self.assertEqual(e.exception.stale, (("note", note.pk, "title"),))
        self.assert_unchanged(note)

    def test_an_unchanged_value_on_a_deleted_record_is_not_an_edit(self):
        note = self.make()
        current = versions(note)
        save(Delete(note), by=ada)
        self.assertEqual(save(Update(note, {"title": "A"}, current), by=bea).changes, ())

    def test_state_and_credential_changes_still_apply_to_a_deleted_record(self):
        note = self.make(secret="s3cret")
        save(Delete(note), by=ada)
        done = save(Update(note, {"status": "done", "secret": ""}), by=ada)
        self.assertEqual([line.part for line in done.changes], ["status", "secret"])
        stored = self.stored(note)
        self.assertEqual((stored.status, stored.secret, stored.deleted), ("done", "", True))


class CascadeCheckTests(FamilyTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(saving, "_checks", [])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_checks_run_for_the_children_a_delete_or_restore_marks(self):
        seen = []

        @after_save("line")
        def look(ops, by):
            seen.append(Line.objects.count())

        delete, restore = Delete(self.parent), Restore(self.parent)
        save(delete, by=ada)
        save(restore, by=ada)
        self.assertEqual(seen, [0, 2])

    def test_a_check_on_a_child_can_refuse_the_parents_delete(self):
        @after_save("line")
        def never(ops, by):
            raise Refusal("Not that.")

        with self.assertRaisesMessage(Refusal, "Not that."):
            save(Delete(self.parent), by=ada)
        self.assertEqual(self.all_marks(), [LIVE] * 5)
        self.assertFalse(self.parent.deleted)


class ParentFieldTests(SaveTestCase):
    @isolate_apps("core")
    def test_a_parent_field_must_be_a_link_to_a_record(self):
        class Lost(Record):
            name = models.CharField(max_length=10, blank=True)

            kind = "lost"
            parts = {"name": Part(PartKind.STATE)}
            parent_field = "name"

        class Missing(Record):
            kind = "missing"
            parts = {}
            parent_field = "nothing"

        for record_type in (Lost, Missing):
            with self.subTest(record_type.__name__):
                with self.assertRaisesMessage(ValueError, "parent_field"):
                    save(Create(record_type(id=uuid.uuid4())), by=ada)
        self.assertEqual(Change.objects.count(), 0)


class PurgeTests(SaveTestCase):
    def test_purge_logs_names_only(self):
        note = self.make(allergy="nuts")
        line = save(Purge(note, ("allergy",)), by=SYSTEM).changes[0]
        self.assertEqual((line.op, line.part, line.before, line.after), ("purge", "allergy", None, None))
        stored = Change.objects.filter(id=line.id).get()
        self.assertEqual((stored.before, stored.after, stored.medical), (None, None, True))
        self.assertEqual(versions(note)["allergy"], line.id)

    def test_purge_empties_the_field(self):
        note = self.make(body="b", status="done", allergy="nuts", secret="s3cret")
        sample = Sample(
            note=note, count=5, flag=True, day=datetime.date(2027, 1, 2), data={"a": 1}
        )
        save(Create(sample), by=ada)
        done = save(
            Purge(note, ("body", "status", "allergy", "secret")),
            Purge(sample, ("note", "count", "flag", "day", "data")),
            by=SYSTEM,
        )
        self.assertEqual(len(done.changes), 9)
        self.assertEqual({(line.before, line.after) for line in done.changes}, {(None, None)})
        for record in (note, self.stored(note)):
            self.assertEqual(
                (record.title, record.body, record.status, record.allergy, record.secret),
                ("A", "", "new", "", ""),  # status goes back to its default
            )
        for record in (sample, self.stored(sample)):
            self.assertEqual(
                (record.note_id, record.count, record.flag, record.day, record.data),
                (None, 0, False, None, None),
            )

    def test_an_edit_based_on_the_version_from_before_a_purge_is_refused(self):
        for held in ("nuts", ""):  # even if there was nothing there to remove
            with self.subTest(held=held):
                note = self.make(allergy=held)
                old = versions(note)
                save(Purge(note, ("allergy",)), by=SYSTEM)
                with self.assertRaises(StaleEdit):
                    save(Update(note, {"allergy": "nuts"}, old), by=ada)
                self.assertEqual(self.stored(note).allergy, "")

    def test_an_edit_made_after_a_purge_is_accepted(self):
        note = self.make(allergy="nuts")
        save(Purge(note, ("allergy",)), by=SYSTEM)
        save(Update(note, {"allergy": "eggs"}, versions(note)), by=ada)
        self.assertEqual(self.stored(note).allergy, "eggs")

    def test_purge_applies_to_a_deleted_record(self):
        note = self.make(allergy="nuts")
        save(Delete(note), by=ada)
        save(Purge(note, ("allergy",)), by=SYSTEM)
        stored = self.stored(note)
        self.assertEqual((stored.allergy, stored.deleted), ("", True))

    def test_a_part_with_no_empty_value_is_not_purged(self):
        note = self.make(allergy="nuts")
        link = Sample(note=note)
        save(Create(link), by=ada)
        self.remember(note)
        with self.assertRaisesMessage(ValueError, "title") as e:
            save(Purge(note, ("allergy", "title")), by=SYSTEM)
        self.assertIn("no empty value", str(e.exception))
        self.assert_unchanged(note)
        self.assertEqual(note.allergy, "nuts")

    def test_a_default_the_field_would_not_hold_is_not_an_empty_value(self):
        note = self.make(allergy="nuts")
        self.remember(note)
        field = Note._meta.get_field("status")
        with mock.patch.object(field, "_get_default", lambda: None):
            with self.assertRaisesMessage(ValueError, "no empty value"):
                save(Purge(note, ("status",)), by=SYSTEM)
        self.assert_unchanged(note)

    def test_only_parts_can_be_purged(self):
        note = self.make()
        self.remember(note)
        for parts in (("nope",), ("id",), ("deleted",), ("allergy", "created_by")):
            with self.subTest(parts=parts):
                with self.assertRaisesMessage(ValueError, "no part called"):
                    save(Purge(note, parts), by=SYSTEM)
        with self.assertRaises(TypeError):
            save(Purge(note, "allergy"), by=SYSTEM)  # a name where a tuple of names goes
        self.assert_unchanged(note)

    def test_a_part_named_twice_is_purged_once(self):
        note = self.make(allergy="nuts")
        done = save(Purge(note, ("allergy", "allergy")), by=SYSTEM)
        self.assertEqual(len(done.changes), 1)

    def test_the_link_to_a_parent_cannot_be_purged(self):
        page = Page(folder=Folder())
        save(Create(page.folder), Create(page), by=ada)
        with self.assertRaisesMessage(ValueError, "belongs to"):
            save(Purge(page, ("folder",)), by=SYSTEM)
        self.assertEqual(self.stored(page).folder_id, page.folder.id)

    def test_checks_run_after_a_purge(self):
        note = self.make(allergy="nuts")
        with mock.patch.object(saving, "_checks", []):

            @after_save("note")
            def never(ops, by):
                raise Refusal("Not that.")

            with self.assertRaises(Refusal):
                save(Purge(note, ("allergy",)), by=SYSTEM)
        self.assertEqual((note.allergy, self.stored(note).allergy), ("nuts", "nuts"))
