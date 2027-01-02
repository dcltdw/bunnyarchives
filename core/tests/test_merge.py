"""Refused edits, kept as *Awaiting Merge* (§12)."""

import datetime
import itertools
import json
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import mock
from zoneinfo import ZoneInfo

from django.db import connection
from django.utils import timezone

from core import save as saving
from core.merge import DiffLine, Refused, current_record, diff, save_or_keep, settle
from core.models import AwaitingMerge, Change
from core.save import (
    SYSTEM,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Saved,
    Update,
    after_save,
    save,
    versions,
)
from core.testing import BunnyTransactionTestCase
from core.tests.models import Folder, Note, Sample
from core.tests.test_save import SaveTestCase, ada, bea

long_text = "\n".join(f"Line {number} of what Bea typed, é and all." for number in range(2000))


class MergeTestCase(SaveTestCase):
    """Ada has retitled a note since Bea started editing it."""

    def setUp(self):
        self.note = self.make(title="A", body="first")
        self.old = versions(self.note)
        save(Update(self.note, {"title": "B"}, self.old), by=ada)

    def refused(self, *ops, by=bea, **kwargs):
        result = save_or_keep(*ops, by=by, **kwargs)
        self.assertIsInstance(result, Refused)
        return result

    def stale_title(self, title="C"):
        return Update(self.note, {"title": title}, self.old)

    def of(self, result, record):
        """What was kept of `record`, by part."""
        return {a.part: a for a in result.awaiting if a.record_id == record.pk}

    def nothing_changes(self):
        """A check that no line was written to the change log, so nothing was saved."""
        before = list(Change.objects.values_list("id", flat=True))
        return lambda: self.assertEqual(list(Change.objects.values_list("id", flat=True)), before)


class SaveOrKeepTests(MergeTestCase):
    def test_refused_edit_is_kept_in_full(self):
        edit = Update(self.note, {"title": "C", "body": long_text}, self.old)
        result = self.refused(edit)
        now = self.stored(self.note)
        self.assertEqual((now.title, now.body), ("B", "first"))  # none of it was applied
        kept = self.of(result, self.note)
        self.assertEqual(kept["title"].submitted, "C")
        self.assertEqual(kept["body"].submitted, long_text)
        self.assertEqual(kept["title"].based_on, self.old["title"])
        self.assertEqual(kept["body"].based_on, self.old["body"])
        self.assertEqual((kept["title"].was_stale, kept["body"].was_stale), (True, False))
        self.assertEqual({a.owner_id for a in result.awaiting}, {bea.person_id})
        self.assertEqual({a.record_kind for a in result.awaiting}, {"note"})
        self.assertEqual({a.refused_action_id for a in result.awaiting}, {result.action_id})
        self.assertEqual({a.settled for a in result.awaiting}, {False})

    def test_what_is_returned_is_what_is_stored(self):
        result = self.refused(self.stale_title())
        (returned,) = result.awaiting
        stored = AwaitingMerge.objects.get()
        for name in (*AwaitingMerge.parts, "id", "created_at", "created_by"):
            with self.subTest(name):
                self.assertEqual(getattr(returned, name), getattr(stored, name))
        self.assertEqual(stored.created_by, bea.person_id)
        # The refused action left no line of its own, only the kept record's.
        self.assertFalse(Change.objects.filter(action_id=result.action_id).exists())

    def test_the_callers_object_is_left_as_it_was(self):
        self.refused(Update(self.note, {"title": "C", "body": "second"}, self.old))
        self.assertEqual((self.note.title, self.note.body), ("B", "first"))

    def test_an_edit_that_is_not_stale_is_just_saved(self):
        result = save_or_keep(Update(self.note, {"body": "second"}, self.old), by=bea)
        self.assertIsInstance(result, Saved)
        self.assertEqual(self.stored(self.note).body, "second")
        self.assertEqual(AwaitingMerge.objects.count(), 0)

    def test_double_click_is_not_a_conflict(self):
        old = versions(self.note)
        for _ in range(2):
            result = save_or_keep(Update(self.note, {"title": "C"}, old), by=ada)
        self.assertIsInstance(result, Saved)
        self.assertEqual(AwaitingMerge.objects.count(), 0)

    def test_text_that_differs_only_in_line_endings_is_not_a_conflict(self):
        save(Update(self.note, {"body": "one\ntwo"}, versions(self.note)), by=ada)
        edit = Update(self.note, {"body": "one\r\ntwo"}, self.old)
        self.assertIsInstance(save_or_keep(edit, by=bea), Saved)
        self.assertEqual(AwaitingMerge.objects.count(), 0)

    def test_only_parts_that_really_differ_from_what_is_stored_are_kept(self):
        save(Update(self.note, {"body": "one\ntwo"}, versions(self.note)), by=ada)
        edit = Update(self.note, {"title": "C", "body": "one\rtwo", "status": "new"}, self.old)
        self.assertEqual(list(self.of(self.refused(edit), self.note)), ["title"])

    def test_text_is_kept_as_it_would_have_been_stored(self):
        edit = Update(self.note, {"title": "C", "body": "one\r\ntwo\r\n"}, self.old)
        self.assertEqual(self.of(self.refused(edit), self.note)["body"].submitted, "one\ntwo\n")

    def test_one_is_kept_for_each_part_of_each_record(self):
        other = self.make(title="other")
        result = self.refused(
            self.stale_title("C"),
            Update(other, {"title": "D"}, versions(other)),
            self.stale_title("E"),  # the last one typed is what would have been stored
        )
        self.assertEqual(
            [(a.record_id, a.part, a.submitted, a.was_stale) for a in result.awaiting],
            [(self.note.pk, "title", "E", True), (other.pk, "title", "D", False)],
        )
        self.assertEqual(AwaitingMerge.objects.count(), 2)
        self.assertEqual(self.stored(other).title, "other")

    def test_an_edit_to_a_record_deleted_meanwhile_is_kept(self):
        save(Delete(self.note), by=ada)
        edit = Update(self.note, {"body": "second"}, versions(self.note))
        kept = self.of(self.refused(edit), self.note)["body"]
        self.assertEqual((kept.submitted, kept.was_stale), ("second", True))

    def test_a_record_that_was_to_be_created_is_kept(self):
        new = Note(title="Bea's new note", secret="hunter2")
        result = self.refused(Create(new), self.stale_title())
        kept = self.of(result, new)
        self.assertEqual(
            {part: a.submitted for part, a in kept.items()},
            {"title": "Bea's new note", "status": "new"},  # not the empty ones, or the secret
        )
        self.assertEqual({(a.based_on, a.was_stale) for a in kept.values()}, {(None, False)})
        self.assertFalse(Note.all_objects.filter(pk=new.pk).exists())
        self.assertTrue(new._state.adding)

    def test_a_record_created_and_then_edited_in_one_action(self):
        new = Note(title="draft", body="typed first")
        result = self.refused(
            Create(new),
            Update(new, {"title": "final", "body": ""}),
            self.stale_title(),
        )
        self.assertEqual(
            {part: a.submitted for part, a in self.of(result, new).items()},
            {"title": "final", "status": "new"},
        )

    def test_values_that_are_not_text_are_kept_as_the_log_keeps_them(self):
        sample = Sample()
        save(Create(sample), by=ada)
        moment = datetime.datetime(2027, 1, 2, 23, 4, tzinfo=datetime.UTC)
        values = {
            "note": self.note,
            "count": 7,
            "flag": True,
            "day": datetime.date(2027, 1, 2),
            "moment": moment,
            "data": {"a": [1, None]},
        }
        kept = self.of(self.refused(Update(sample, values), self.stale_title()), sample)
        self.assertEqual(
            {part: a.submitted for part, a in kept.items()},
            {
                "note": str(self.note.pk),
                "count": 7,
                "flag": True,
                "day": "2027-01-02",
                "moment": "2027-01-02T23:04:00+00:00",
                "data": {"a": [1, None]},
            },
        )
        self.assertEqual({a.was_stale for a in kept.values()}, {False})

    def test_delete_restore_and_purge_are_simply_undone(self):
        doomed, gone = Folder(name="doomed"), Folder(name="gone")
        save(Create(doomed), Create(gone), by=ada)
        save(Delete(gone), by=ada)
        other = self.make(title="other", allergy="nuts")
        result = self.refused(
            Delete(doomed), Restore(gone), Purge(other, ("allergy",)), self.stale_title()
        )
        self.assertEqual([a.record_id for a in result.awaiting], [self.note.pk])
        self.assertFalse(self.stored(doomed).deleted)
        self.assertTrue(self.stored(gone).deleted)
        self.assertEqual(self.stored(other).allergy, "nuts")

    def test_a_password_is_never_kept(self):
        secret = "correct horse battery staple"
        new = Note(title="new", secret=f"{secret} 2")
        result = self.refused(
            Update(self.note, {"title": "C", "secret": secret}, self.old), Create(new)
        )
        self.assertNotIn("secret", [a.part for a in result.awaiting])
        for line in Change.objects.all():
            self.assertNotIn(secret, json.dumps([line.before, line.after]))

    def test_what_is_kept_is_marked_medical_in_the_log(self):
        self.refused(Update(self.note, {"title": "C", "allergy": "nuts"}, self.old))
        lines = Change.objects.filter(record_kind="awaiting_merge", part="submitted")
        self.assertEqual({(line.after, line.medical) for line in lines}, {("C", True), ("nuts", True)})
        self.assertTrue(AwaitingMerge.parts["submitted"].contact)

    def test_what_was_typed_can_be_purged(self):
        (kept,) = self.refused(self.stale_title()).awaiting
        save(Purge(kept, ("submitted",)), by=SYSTEM)
        self.assertIsNone(AwaitingMerge.objects.get().submitted)

    def test_it_keeps_the_time_the_edit_was_made(self):
        earlier = timezone.now() - datetime.timedelta(hours=1)
        (kept,) = self.refused(self.stale_title(), made_at=earlier).awaiting
        self.assertEqual(kept.created_at, earlier)

    def test_it_needs_a_person(self):
        check = self.nothing_changes()
        for edit in (self.stale_title(), Create(Note(title="not stale"))):
            with self.assertRaisesMessage(ValueError, "person"):
                save_or_keep(edit, by=SYSTEM)
        check()

    def test_a_value_that_cannot_be_saved_is_not_kept(self):
        check = self.nothing_changes()
        with self.assertRaises(ValueError):
            save_or_keep(self.stale_title(), Create(Note(title="x" * 201)), by=bea)
        check()

    def test_a_rule_that_says_no_is_passed_on(self):
        check = self.nothing_changes()
        tomorrow = timezone.now() + datetime.timedelta(days=1)
        with self.assertRaises(Refusal):
            save_or_keep(self.stale_title(), by=bea, made_at=tomorrow)
        check()

    def test_if_keeping_fails_nothing_at_all_is_written(self):
        check = self.nothing_changes()
        with mock.patch.object(saving, "_checks", []):

            @after_save("awaiting_merge")
            def refuse(ops, by):
                raise Refusal("No.")

            with self.assertRaisesMessage(Refusal, "No."):
                save_or_keep(self.stale_title(), by=bea)
        check()
        self.assertEqual(AwaitingMerge.objects.count(), 0)


def lines(found):
    return [(line.kind, line.text) for line in found]


def full_diff(kept):
    """The diff for someone who may read the record the edit was to."""
    return diff(kept, current=current_record(kept))


class DiffTests(MergeTestCase):
    def kept_body(self, current, yours):
        """A refused edit of the body to `yours`, where `current` is now stored."""
        save(Update(self.note, {"body": current}, versions(self.note)), by=ada)
        return self.of(self.refused(Update(self.note, {"body": yours}, self.old)), self.note)["body"]

    def test_diff_goes_line_by_line(self):
        kept = self.kept_body("one\ntwo\nthree\nfour", "one\n2\nthree\nfour\nfive")
        self.assertEqual(
            full_diff(kept),
            [
                DiffLine("same", "one"),
                DiffLine("current", "two"),
                DiffLine("yours", "2"),
                DiffLine("same", "three"),
                DiffLine("same", "four"),
                DiffLine("yours", "five"),
            ],
        )

    def test_diff_is_worked_out_against_the_current_text(self):
        kept = self.kept_body("theirs", "mine")
        self.assertEqual(lines(full_diff(kept)), [("current", "theirs"), ("yours", "mine")])
        save(Update(self.note, {"body": "mine\nand more"}, versions(self.note)), by=ada)
        self.assertEqual(lines(full_diff(kept)), [("same", "mine"), ("current", "and more")])

    def test_a_long_text_that_repeats_itself_is_still_matched(self):
        current = "\n".join(["*", "a"] * 200)
        kept = self.kept_body(current, f"{current}\nb")
        self.assertEqual([line.kind for line in full_diff(kept)], ["same"] * 400 + ["yours"])

    def diff_of_lines(self, current, entered):
        found = full_diff(self.kept_body("\n".join(current), "\n".join(entered)))
        # Every line of both, in order, however they were matched.
        self.assertTrue([line.text for line in found if line.kind != "yours"] == current)
        self.assertTrue([line.text for line in found if line.kind != "current"] == entered)
        return Counter(line.kind for line in found), found

    def test_a_line_that_was_moved(self):
        count, _ = self.diff_of_lines(["a", "b", "c", "d"], ["c", "a", "b", "d"])
        self.assertEqual(count, {"same": 3, "current": 1, "yours": 1})

    def test_text_too_repetitive_to_match_is_shown_as_two_blocks(self):
        # Each "*" could pair with hundreds of others. Matched to the end, some are "same".
        current = ["head", *["*", "a"] * 500, "foot"]
        entered = ["head", *["b", "*"] * 500, "foot"]
        count, found = self.diff_of_lines(current, entered)
        self.assertEqual(count, {"same": 2, "current": 1000, "yours": 1000})
        self.assertEqual(
            [kind for kind, _ in itertools.groupby(line.kind for line in found)],
            ["same", "current", "yours", "same"],
        )

    def test_a_long_text_in_paragraphs_is_still_compared_line_by_line(self):
        current = [line for n in range(2000) for line in (f"Paragraph {n}.", "")]
        entered = [f"{line} Edited." if i % 40 == 0 else line for i, line in enumerate(current)]
        count, _ = self.diff_of_lines(current, entered)
        self.assertEqual(count, {"same": 3900, "current": 100, "yours": 100})

    def test_one_edit_in_a_huge_repetitive_text_is_found(self):
        current = ["x", ""] * 20000
        entered = [*current[:20000], "y", *current[20001:]]
        count, _ = self.diff_of_lines(current, entered)
        self.assertEqual(count, {"same": 39999, "current": 1, "yours": 1})

    def test_a_line_of_a_diff_keeps_its_text_out_of_its_repr(self):
        self.assertNotIn("nuts", repr(DiffLine("yours", "nuts")))  # it may be medical

    def test_diff_when_one_side_is_empty(self):
        self.assertEqual(lines(full_diff(self.kept_body("theirs", ""))), [("current", "theirs")])

    def test_diff_when_the_record_was_deleted(self):
        kept = self.kept_body("theirs", "mine\nand more")
        save(Delete(self.note), by=ada)
        # What it says now is for those who may read deleted content, so it isn't shown.
        self.assertEqual(lines(full_diff(kept)), [("yours", "mine"), ("yours", "and more")])

    def test_diff_when_the_record_was_never_created(self):
        new = Note(title="Bea's new note")
        kept = self.of(self.refused(Create(new), self.stale_title()), new)["title"]
        self.assertEqual(lines(full_diff(kept)), [("yours", "Bea's new note")])

    def test_diff_of_values_that_are_not_text(self):
        sample = Sample(count=1, data="5")
        save(Create(sample), by=ada)
        values = {"count": 7, "flag": True, "day": datetime.date(2027, 1, 2), "data": 5}
        kept = self.of(self.refused(Update(sample, values), self.stale_title()), sample)
        expected = {
            "count": [("current", "1"), ("yours", "7")],
            "flag": [("current", "false"), ("yours", "true")],
            "day": [("yours", "2027-01-02")],
            "data": [("current", '"5"'), ("yours", "5")],
        }
        for part, found in expected.items():
            with self.subTest(part):
                self.assertEqual(lines(full_diff(kept[part])), found)

    def test_diff_of_a_time_is_in_the_zone_pages_show_times_in(self):
        stored = datetime.datetime(2027, 3, 6, 15, 30, tzinfo=datetime.UTC)
        sample = Sample(moment=stored)
        save(Create(sample), by=ada)
        # As save_or_keep would keep it. A time is a state here, which is never stale, so by hand.
        kept = AwaitingMerge(
            owner_id=bea.person_id,
            record_kind="sample",
            record_id=sample.pk,
            part="moment",
            submitted="2027-03-06T17:00:00+00:00",
            refused_action_id=uuid.uuid4(),
        )
        with timezone.override(ZoneInfo("America/New_York")):
            self.assertEqual(
                lines(diff(kept, current=sample)),
                [("current", "6 March 2027, 10:30 EST"), ("yours", "6 March 2027, 12:00 EST")],
            )

    def test_diff_once_purged(self):
        kept = self.kept_body("theirs", "mine")
        save(Purge(kept, ("submitted",)), by=SYSTEM)
        self.assertEqual(lines(full_diff(kept)), [("current", "theirs")])

    def test_diff_of_something_that_no_longer_exists_in_the_program(self):
        kept = self.kept_body("theirs", "mine")
        for name, value in {"record_kind": "gone", "part": "gone"}.items():
            with self.subTest(name), mock.patch.object(kept, name, value):
                self.assertEqual(lines(full_diff(kept)), [("yours", "mine")])

    def test_diff_never_shows_a_password(self):
        kept = self.kept_body("theirs", "mine")
        save(Update(self.note, {"secret": "hunter2"}), by=ada)
        kept.part = "secret"  # not one save_or_keep would make
        self.assertEqual(lines(full_diff(kept)), [("yours", "mine")])

    def test_diff_without_the_record_says_nothing_of_what_is_stored(self):
        kept = self.kept_body("shared\ntheirs", "shared\nmine")
        for body in ("shared\ntheirs", "mine", "shared\nmine"):
            with self.subTest(body):
                save(Update(self.note, {"body": body}, versions(self.note)), by=ada)
                self.assertEqual(
                    lines(diff(kept, current=None)), [("yours", "shared"), ("yours", "mine")]
                )

    def test_diff_compares_only_the_record_the_edit_was_to(self):
        kept = self.kept_body("theirs", "mine")
        other = self.make(title="other", body="someone else's")
        with self.assertRaisesMessage(ValueError, "not the record"):
            diff(kept, current=other)

    def test_diff_takes_a_deleted_record_to_hold_nothing(self):
        kept = self.kept_body("theirs", "mine")
        save(Delete(self.note), by=ada)
        deleted = Note.all_objects.get(pk=self.note.pk)
        self.assertEqual(lines(diff(kept, current=deleted)), [("yours", "mine")])

    def test_diff_stores_nothing(self):
        kept = self.kept_body("theirs", "mine")
        check = self.nothing_changes()
        full_diff(kept)
        check()


class SettleTests(MergeTestCase):
    def test_settled_ones_leave_the_list_but_are_kept(self):
        edit = Update(self.note, {"title": "C", "body": "second"}, self.old)
        done_with, other = self.refused(edit).awaiting
        done = settle(done_with, by=bea)
        self.assertEqual([(c.part, c.after) for c in done.changes], [("settled", True)])
        self.assertTrue(done_with.settled)
        self.assertEqual(list(AwaitingMerge.objects.filter(settled=False)), [other])
        kept = AwaitingMerge.objects.get(pk=done_with.pk)
        self.assertEqual((kept.settled, kept.submitted), (True, done_with.submitted))


    def test_an_edit_dated_ahead_of_this_clock_can_be_settled_at_once(self):
        ahead = timezone.now() + datetime.timedelta(seconds=20)
        (kept,) = self.refused(self.stale_title(), made_at=ahead).awaiting
        self.assertEqual(settle(kept, by=bea).superseded, ())
        self.assertTrue(AwaitingMerge.objects.get().settled)

    def test_it_can_be_settled_in_the_instant_it_was_made(self):
        (kept,) = self.refused(self.stale_title()).awaiting
        same_instant = mock.patch.object(timezone, "now", return_value=kept.created_at)
        loses_a_tie = mock.patch.object(saving, "_new_change_id", return_value=uuid.UUID(int=0))
        with same_instant, loses_a_tie:
            settle(kept, by=bea)
        self.assertTrue(AwaitingMerge.objects.get().settled)


class RealTransactionTests(BunnyTransactionTestCase):
    """With real commits, on the database file."""

    def setUp(self):
        self.note = Note(title="A")
        save(Create(self.note), by=ada)
        self.old = versions(self.note)

    def test_the_refusal_and_the_keeping_are_one_transaction(self):
        save(Update(self.note, {"title": "B"}, self.old), by=ada)
        statements = []

        def note_down(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(note_down):
            save_or_keep(Update(self.note, {"title": "C"}, self.old), by=bea)
        self.assertEqual([s for s in statements if s.startswith("BEGIN")], ["BEGIN IMMEDIATE"])
        self.assertEqual(AwaitingMerge.objects.get().submitted, "C")

    def test_two_people_at_the_same_moment(self):
        ready = Barrier(2, timeout=10)
        read_versions = saving.versions

        def slow_versions(record):
            found = read_versions(record)
            time.sleep(0.2)  # long enough for the other one to arrive
            return found

        def edit(actor, title):
            try:
                ready.wait()
                copy = Note(id=self.note.pk)
                return save_or_keep(Update(copy, {"title": title}, self.old), by=actor)
            finally:
                connection.close()  # each thread opens its own

        with mock.patch.object(saving, "versions", slow_versions), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(edit, [ada, bea], ["Ada's", "Bea's"]))
        self.assertEqual(sorted(type(r).__name__ for r in results), ["Refused", "Saved"])
        winner, loser = ("Ada's", "Bea's") if isinstance(results[0], Saved) else ("Bea's", "Ada's")
        self.assertEqual(Note.objects.get().title, winner)
        self.assertEqual(AwaitingMerge.objects.get().submitted, loser)
