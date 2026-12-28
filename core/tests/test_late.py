"""Changes that arrive after newer ones. For statuses, signals and deleted marks, the change
made last wins, however late it arrives (§12)."""

import datetime
import json
import uuid
from unittest import mock

from core import save as saving
from core.models import Change
from core.save import SYSTEM, Create, Delete, Purge, Restore, Update, save, versions
from core.tests.models import Folder, Note, Page
from core.tests.test_delete import BY_PARENT, DELETED, LIVE, FamilyTestCase
from core.tests.test_save import SaveTestCase, ada, bea

ten_oclock = datetime.datetime(2027, 1, 2, 10, 0, tzinfo=datetime.UTC)
ten_past = ten_oclock + datetime.timedelta(minutes=10)
nine_oclock = ten_oclock - datetime.timedelta(hours=1)
half_past_nine = ten_oclock - datetime.timedelta(minutes=30)
eight_oclock = ten_oclock - datetime.timedelta(hours=2)


def change_ids(*numbers):
    """Choose the IDs of the next change lines, which settle a tie between equal times."""
    ids = [uuid.UUID(int=number) for number in numbers]
    return mock.patch.object(saving, "_new_change_id", side_effect=ids)


class LateTestCase(SaveTestCase):
    def note(self, **values):
        note = Note(**{"title": "A", **values})
        save(Create(note), by=ada, made_at=eight_oclock)
        return note


class LateStateTests(LateTestCase):
    def test_late_status_does_not_replace_a_newer_one(self):
        note = self.note()
        save(Update(note, {"status": "started"}), by=ada, made_at=ten_past)
        current = versions(note)
        done = save(Update(note, {"status": "called"}), by=bea, made_at=ten_oclock)
        self.assertEqual(self.stored(note).status, "started")
        self.assertEqual(len(done.superseded), 1)
        self.assertEqual(done.changes, done.superseded)  # logged all the same
        self.assertEqual(versions(note), current)
        self.assertEqual(note.status, "started")  # the caller's object says what stands
        line = Change.objects.filter(id=done.superseded[0].id).get()
        self.assertEqual(
            (line.superseded, line.before, line.after, line.made_at, line.actor_id),
            (True, "started", "called", ten_oclock, bea.person_id),
        )

    def test_a_change_made_later_replaces_an_earlier_one(self):
        note = self.note()
        save(Update(note, {"status": "called"}), by=ada, made_at=ten_oclock)
        done = save(Update(note, {"status": "started"}), by=bea, made_at=ten_past)
        self.assertEqual((self.stored(note).status, done.superseded), ("started", ()))

    def test_same_moment_gives_the_same_winner_in_either_order(self):
        def arrive(changes):
            note = self.note()
            for status, number in changes:
                with change_ids(number):
                    save(Update(note, {"status": status}), by=ada, made_at=ten_oclock)
            return self.stored(note).status

        self.assertEqual(arrive([("called", 1), ("started", 2)]), "started")
        self.assertEqual(arrive([("started", 4), ("called", 3)]), "started")

    def test_changes_in_one_action_happen_in_the_order_given(self):
        note = self.note()
        with change_ids(2, 1):
            done = save(
                Update(note, {"status": "called"}),
                Update(note, {"status": "started"}),
                by=ada,
                made_at=ten_oclock,
            )
        self.assertEqual((self.stored(note).status, done.superseded), ("started", ()))

    def test_a_late_part_does_not_hold_back_the_others(self):
        note = self.note()
        save(Update(note, {"status": "started"}), by=ada, made_at=ten_past)
        done = save(
            Update(note, {"status": "called", "body": "x"}, versions(note)),
            by=bea,
            made_at=ten_oclock,
        )
        self.assertEqual([line.part for line in done.superseded], ["status"])
        self.assertEqual([line.part for line in done.changes], ["body", "status"])
        self.assertEqual(
            (self.stored(note).status, self.stored(note).body), ("started", "x")
        )

    def test_content_is_not_decided_by_when_it_was_made(self):
        note = self.note()
        save(Update(note, {"title": "B"}, versions(note)), by=ada, made_at=ten_past)
        done = save(Update(note, {"title": "C"}, versions(note)), by=bea, made_at=ten_oclock)
        self.assertEqual((self.stored(note).title, done.superseded), ("C", ()))

    def test_a_late_credential_does_not_replace_a_newer_one(self):
        note = self.note()
        save(Update(note, {"secret": "new-s3cret"}), by=ada, made_at=ten_past)
        done = save(Update(note, {"secret": "old-s3cret"}), by=ada, made_at=ten_oclock)
        self.assertEqual(self.stored(note).secret, "new-s3cret")
        self.assertEqual(len(done.superseded), 1)
        self.assertNotIn("s3cret", json.dumps(list(Change.objects.values()), default=str))

    def test_a_late_move_under_a_deleted_parent_is_only_logged(self):
        old, new, gone = Folder(), Folder(), Folder()
        page = Page(folder=old)
        save(Create(old), Create(new), Create(gone), Create(page), by=ada, made_at=eight_oclock)
        save(Delete(gone), by=ada, made_at=nine_oclock)
        save(Update(page, {"folder": new}), by=ada, made_at=ten_past)
        done = save(Update(page, {"folder": gone}), by=bea, made_at=ten_oclock)
        self.assertEqual(len(done.superseded), 1)
        self.assertEqual(self.stored(page).folder_id, new.id)


class LateDeleteTests(FamilyTestCase):
    def test_a_late_delete_does_not_undo_a_newer_restore(self):
        save(Delete(self.parent), by=ada, made_at=nine_oclock)
        save(Restore(self.parent), by=ada, made_at=ten_past)
        done = save(Delete(self.parent), by=bea, made_at=ten_oclock)
        self.assertEqual(self.all_marks(), [LIVE] * 5)
        self.assertEqual((self.parent.deleted, self.parent.deleted_by_parent), LIVE)
        # One line, for what was asked. Nothing under it was touched.
        self.assertEqual(done.changes, done.superseded)
        self.assertEqual(
            [(line.op, line.record_id) for line in done.changes], [("delete", self.parent.id)]
        )

    def test_a_late_restore_does_not_undo_a_newer_delete(self):
        save(Delete(self.parent), by=ada, made_at=nine_oclock)
        save(Restore(self.parent), by=ada, made_at=half_past_nine)
        save(Delete(self.parent), by=ada, made_at=ten_past)
        done = save(Restore(self.parent), by=bea, made_at=ten_oclock)
        self.assertEqual(self.all_marks(), [DELETED] + [BY_PARENT] * 4)
        self.assertEqual((len(done.changes), len(done.superseded)), (1, 1))

    def test_a_late_delete_of_a_parent_takes_a_child_restored_since(self):
        save(Delete(self.child_a), by=ada, made_at=nine_oclock)
        save(Restore(self.child_a), by=ada, made_at=ten_past)
        done = save(Delete(self.parent), by=bea, made_at=ten_oclock)
        self.assertEqual(done.superseded, ())
        self.assertEqual(self.all_marks(), [DELETED] + [BY_PARENT] * 4)

    def test_a_separate_delete_that_arrives_after_the_parents_still_counts(self):
        save(Delete(self.parent), by=ada, made_at=ten_past)
        done = save(Delete(self.child_a), by=bea, made_at=ten_oclock)
        self.assertEqual(done.superseded, ())
        save(Restore(self.parent), by=ada)
        self.assertEqual(self.marks(self.child_a), DELETED)

    def test_a_late_separate_delete_loses_to_a_newer_restore_of_that_child(self):
        save(Delete(self.child_a), by=ada, made_at=eight_oclock)
        save(Restore(self.child_a), by=ada, made_at=half_past_nine)
        save(Delete(self.parent), by=ada, made_at=ten_past)
        done = save(Delete(self.child_a), by=bea, made_at=nine_oclock)
        self.assertEqual(len(done.superseded), 1)
        self.assertEqual(self.marks(self.child_a), BY_PARENT)
        save(Restore(self.parent), by=ada, made_at=ten_past + datetime.timedelta(minutes=1))
        self.assertEqual(self.marks(self.child_a), LIVE)

    def test_a_late_restore_under_a_deleted_parent_is_only_logged(self):
        save(Delete(self.child_a), by=ada, made_at=eight_oclock)
        save(Restore(self.child_a), by=ada, made_at=half_past_nine)
        save(Delete(self.parent), by=ada, made_at=ten_past)
        done = save(Restore(self.child_a), by=bea, made_at=nine_oclock)  # not refused
        self.assertEqual((len(done.changes), len(done.superseded)), (1, 1))
        self.assertEqual(self.marks(self.child_a), BY_PARENT)

    def test_delete_and_restore_at_the_same_moment_end_the_same_either_way(self):
        def arrive(first, second, numbers):
            folder = Folder()
            save(Create(folder), by=ada)
            save(Delete(folder), by=ada, made_at=nine_oclock)
            if first is Delete:
                save(Restore(folder), by=ada, made_at=half_past_nine)
            for op, number in zip((first, second), numbers):
                with change_ids(number):
                    save(op(folder), by=ada, made_at=ten_oclock)
            return self.stored(folder).deleted

        # The restore has the higher ID both times, so it wins both times.
        self.assertFalse(arrive(Delete, Restore, (101, 102)))
        self.assertFalse(arrive(Restore, Delete, (104, 103)))

    def test_delete_and_restore_in_one_action_happen_in_the_order_given(self):
        with change_ids(*range(20, 10, -1)):
            done = save(Delete(self.parent), Restore(self.parent), by=ada, made_at=ten_oclock)
        self.assertEqual((self.all_marks(), done.superseded), ([LIVE] * 5, ()))


class LatePurgeTests(LateTestCase):
    def test_a_purge_made_before_a_newer_change_still_empties_the_field(self):
        note = self.note()
        save(Update(note, {"status": "private"}), by=ada, made_at=ten_past)
        done = save(Purge(note, ("status",)), by=SYSTEM, made_at=ten_oclock)
        self.assertEqual((self.stored(note).status, done.superseded), ("new", ()))
        self.assertEqual(versions(note)["status"], done.changes[0].id)

    def test_a_change_made_before_a_purge_cannot_put_the_data_back(self):
        note = self.note(secret="s3cret")
        save(Purge(note, ("secret", "status")), by=SYSTEM, made_at=ten_oclock)
        done = save(
            Update(note, {"status": "private", "secret": "s3cret"}), by=ada, made_at=nine_oclock
        )
        self.assertEqual(len(done.superseded), 2)
        self.assertEqual((self.stored(note).status, self.stored(note).secret), ("new", ""))

    def test_a_late_purge_does_not_let_older_changes_back_in(self):
        note = self.note()
        save(Update(note, {"status": "private"}), by=ada, made_at=ten_past)
        save(Purge(note, ("status",)), by=SYSTEM, made_at=ten_oclock)
        done = save(
            Update(note, {"status": "older"}),
            by=ada,
            made_at=ten_oclock + datetime.timedelta(minutes=5),
        )
        self.assertEqual((self.stored(note).status, len(done.superseded)), ("new", 1))
