"""Changes that arrive after newer ones. For statuses, signals and deleted marks, the change
made last wins, however late it arrives (§12)."""

import datetime
import json
import uuid
from unittest import mock

from core import save as saving
from core.models import Change, PartVersion
from core.save import (
    SYSTEM,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    save,
    versions,
)
from core.tests.models import Folder, Note, Page
from core.tests.test_delete import BY_PARENT, DELETED, LIVE, FamilyTestCase
from core.tests.test_save import SaveTestCase, ada, bea

ten_oclock = datetime.datetime(2025, 1, 2, 10, 0, tzinfo=datetime.UTC)
five_past = ten_oclock + datetime.timedelta(minutes=5)
ten_past = ten_oclock + datetime.timedelta(minutes=10)
twenty_past = ten_oclock + datetime.timedelta(minutes=20)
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
        self.assertEqual(self.marks(self.parent), LIVE)
        self.assertEqual(self.marks(self.child_b), LIVE)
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

    def ends_deleted(self, *arrivals):
        """Do (operation, when it was made), in the order they arrive, to a new folder."""
        folder = Folder()
        save(Create(folder), by=ada, made_at=eight_oclock)
        for op, made_at in arrivals:
            save(op(folder), by=ada, made_at=made_at)
        return self.stored(folder).deleted

    def test_a_repeated_delete_counts_however_the_restore_between_arrives(self):
        first, between, again = (Delete, ten_oclock), (Restore, ten_past), (Delete, twenty_past)
        self.assertTrue(self.ends_deleted(first, between, again))  # in the order made
        self.assertTrue(self.ends_deleted(first, again, between))  # the restore is late
        self.assertTrue(self.ends_deleted(again, first, between))

    def test_a_repeated_restore_counts_however_the_delete_between_arrives(self):
        deleted = (Delete, nine_oclock)
        first, between, again = (Restore, ten_oclock), (Delete, ten_past), (Restore, twenty_past)
        self.assertFalse(self.ends_deleted(deleted, first, between, again))
        self.assertFalse(self.ends_deleted(deleted, first, again, between))

    def test_restoring_a_record_never_deleted_outlasts_an_older_delete(self):
        self.assertFalse(self.ends_deleted((Restore, ten_past), (Delete, ten_oclock)))

    def test_an_older_repeat_is_logged_as_late_and_moves_nothing(self):
        save(Delete(self.parent), by=ada, made_at=ten_past)
        version = PartVersion.objects.get(record_id=self.parent.pk, part="")
        done = save(Delete(self.parent), by=bea, made_at=ten_oclock)
        self.assertEqual((len(done.changes), len(done.superseded)), (1, 1))
        self.assertEqual(
            PartVersion.objects.get(record_id=self.parent.pk, part="").change_id, version.change_id
        )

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


class FutureDateTests(LateTestCase):
    """A change dated ahead would beat everything after it, so it is refused."""

    NOW = datetime.datetime(2025, 6, 1, 12, 0, tzinfo=datetime.UTC)
    LIMIT = datetime.timedelta(seconds=30)  # as a laptop's clock is checked at hand-over

    def setUp(self):
        self.enterContext(mock.patch.object(saving.timezone, "now", return_value=self.NOW))

    def everything(self):
        return [
            list(model._base_manager.order_by("pk").values())
            for model in (Note, Change, PartVersion)
        ]

    def operations(self):
        """A create, a state change, a credential change and a delete, each on its own note."""
        yield "create", Create(Note(title="s3cret title"))
        yield "state", Update(self.note(), {"status": "s3cret status"})
        yield "credential", Update(self.note(), {"secret": "s3cret"})
        yield "delete", Delete(self.note())

    def test_just_inside_the_limit_is_accepted(self):
        for name, op in self.operations():
            with self.subTest(name):
                done = save(op, by=ada, made_at=self.NOW + self.LIMIT)
                self.assertTrue(done.changes)
                self.assertEqual(done.superseded, ())

    def test_just_outside_the_limit_is_refused_and_writes_nothing(self):
        too_far = self.NOW + self.LIMIT + datetime.timedelta(microseconds=1)
        for name, op in self.operations():
            with self.subTest(name):
                before = self.everything()
                with self.assertRaisesMessage(Refusal, "in the future") as e:
                    save(op, by=ada, made_at=too_far)
                self.assertNotIn("s3cret", str(e.exception))
                self.assertEqual(self.everything(), before)
                self.assertFalse(op.record.deleted)
                if name == "create":
                    self.assertTrue(op.record._state.adding)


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

    def test_a_version_never_moves_back_in_time(self):
        note = self.note()
        save(Update(note, {"status": "private"}), by=ada, made_at=ten_past)
        save(
            Purge(note, ("status",)), Update(note, {"status": "x"}), by=ada, made_at=ten_oclock
        )
        self.assertEqual(self.stored(note).status, "x")  # in the order given
        self.assertEqual(self.version_time(note, "status"), ten_past)
        done = save(Update(note, {"status": "between"}), by=bea, made_at=five_past)
        self.assertEqual((self.stored(note).status, len(done.superseded)), ("x", 1))

    def test_written_content_does_not_move_its_version_back_either(self):
        note = self.note()
        save(Update(note, {"title": "B"}, versions(note)), by=ada, made_at=ten_past)
        save(Update(note, {"title": "C"}, versions(note)), by=bea, made_at=ten_oclock)
        self.assertEqual(self.stored(note).title, "C")  # first in wins, whenever it was made
        self.assertEqual(self.version_time(note, "title"), ten_past)

    def version_time(self, note, part):
        return PartVersion.objects.get(record_id=note.pk, part=part).made_at
