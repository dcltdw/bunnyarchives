"""`manage.py tidy`: what it clears from the change log, and what still works afterwards."""

import datetime
import io
import uuid
from unittest import mock

from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.utils import timezone

from core import policies, tidy
from core.access_change import fingerprint, preview, records_stand
from core.grants import give, root_standing, tags_at, tags_of, take_away
from core.merge import diff, save_or_keep, settle
from core.models import AwaitingMerge, Change, PartVersion, Role, RootLogEntry
from core.records import UseSave, is_writing, writing
from core.save import (
    SYSTEM,
    Create,
    Delete,
    Restore,
    StaleEdit,
    Update,
    save,
    versions,
)
from core.testing import BunnyTestCase
from core.tests.helpers import ada, clock, make_person, root_mode
from core.tests.models import Note

# Well after bunnyarchives was begun, so that a line years older than this can be a real one.
NOW = datetime.datetime(2036, 8, 1, 12, tzinfo=datetime.UTC)
DAY = datetime.timedelta(days=1)


def before(moment, years=0, days=0):
    return moment.replace(year=moment.year - years) - days * DAY


def ids(*actions):
    """The change lines of these actions that are still in the log."""
    wanted = [action.action_id for action in actions]
    return set(Change.objects.filter(action_id__in=wanted).values_list("id", flat=True))


def written(*actions):
    return {line.id for action in actions for line in action.changes}


def root_log():
    return list(RootLogEntry.objects.values())


def all_versions():
    return list(PartVersion.objects.order_by("record_kind", "record_id", "part").values())


def note(**values):
    made = Note(**{"title": "A", **values})
    return made, save(Create(made), by=ada)


def logging_off():
    policies.change("audit-logging", False, by=ada)


def line_from(moment):
    """A bare line in the log, as if written when the clock read `moment`."""
    with writing():
        Change.objects.create(
            action_id=uuid.uuid4(),
            root_mode=False,
            made_at=moment,
            received_at=moment,
            op="update",
            record_kind="later",
            record_id=uuid.uuid4(),
            medical=False,
            always_logged=False,
        )


class LoggingOffTests(BunnyTestCase):
    def test_tidy_with_logging_off(self):
        logging_off()
        record, ordinary = note()
        always = save(Create(Role(name="Door", tags=["CheckIn"])), by=ada)
        as_root = save(Update(record, {"status": "done"}), by=root_mode)
        log = root_log()
        tidy.run()
        self.assertEqual(ids(ordinary), set())  # ordinary lines go
        self.assertEqual(ids(always), written(always))  # always-logged ones stay
        self.assertEqual(ids(as_root), written(as_root))
        self.assertEqual(root_log(), log)

    def test_what_was_written_while_logging_was_on_is_kept(self):
        _, kept = note()
        logging_off()
        _, ordinary = note()
        tidy.run()
        self.assertEqual(ids(kept, ordinary), written(kept))

    def test_what_was_written_while_it_was_off_goes_even_once_it_is_on_again(self):
        logging_off()
        _, ordinary = note()
        policies.change("audit-logging", True, by=ada)
        _, kept = note()
        tidy.run()
        self.assertEqual(ids(kept, ordinary), written(kept))

    def test_save_still_writes_every_line_while_logging_is_off(self):
        logging_off()
        _, done = note()
        self.assertEqual(ids(done), written(done))
        self.assertTrue(done.changes)

    def test_may_clear_is_any_line_not_always_logged(self):
        _, ordinary = note()
        always = save(Create(Role(name="Door", tags=[])), by=ada)
        self.assertTrue(all(tidy.may_clear(line) for line in ordinary.changes))
        self.assertFalse(any(tidy.may_clear(line) for line in always.changes))
        self.assertIn("synced", tidy.may_clear.__doc__)

    def test_tidy_asks_may_clear_about_each_line(self):
        logging_off()
        _, done = note()
        with mock.patch.object(tidy, "may_clear", return_value=False):
            tidy.run()
        self.assertEqual(ids(done), written(done))

    def test_accounts_deleted_and_restored_are_always_logged(self):
        logging_off()
        person = make_person()
        deleted = save(Delete(person), by=ada)
        restored = save(Restore(person), by=ada)
        tidy.run()
        self.assertEqual(ids(deleted, restored), written(deleted, restored))


class RetentionTests(BunnyTestCase):
    def note_at(self, moment, by=ada):
        with clock(moment):
            made = Note(title="A")
            return save(Create(made), by=by)

    def test_tidy_after_the_retention_period(self):
        old = before(NOW, years=3, days=1)
        ordinary = self.note_at(old)
        as_root = self.note_at(old, by=root_mode)
        with clock(old):
            always = save(Create(Role(name="Door", tags=[])), by=ada)
        recent = self.note_at(before(NOW, years=3) + DAY)
        self.note_at(NOW)
        log = root_log()
        tidy.run(NOW)
        self.assertEqual(ids(ordinary, as_root, always), set())
        self.assertEqual(ids(recent), written(recent))
        self.assertTrue(log)
        self.assertEqual(root_log(), log)  # the root log stays

    def test_the_period_is_the_policys(self):
        two_years = self.note_at(before(NOW, years=2))
        six_months = self.note_at(NOW - 180 * DAY)
        with clock(NOW):
            policies.change("audit-retention", "forever", by=ada)
        tidy.run(before(NOW, years=-30))
        self.assertEqual(ids(two_years, six_months), written(two_years, six_months))
        with clock(NOW):
            policies.change("audit-retention", 1, by=ada)
        tidy.run(NOW)
        self.assertEqual(ids(two_years, six_months), written(six_months))

    def test_a_line_that_arrived_lately_is_kept_however_old_it_says_it_is(self):
        with clock(NOW - DAY):
            late = save(Create(Note(title="A")), by=ada, made_at=before(NOW, years=10))
        tidy.run(NOW)
        self.assertEqual(ids(late), written(late))

    def test_a_line_that_says_it_was_made_lately_is_kept_however_early_it_arrived(self):
        cutoff = before(NOW, years=3)
        moment = datetime.timedelta(seconds=10)
        with clock(cutoff - moment):  # made on a machine whose clock is a little ahead
            ahead = save(Create(Note(title="A")), by=ada, made_at=cutoff + moment)
        self.note_at(NOW)
        tidy.run(NOW)
        self.assertEqual(ids(ahead), written(ahead))

    def test_the_twenty_ninth_of_february(self):
        leap = datetime.datetime(2032, 2, 29, 12, tzinfo=datetime.UTC)
        gone = self.note_at(datetime.datetime(2029, 2, 28, 11, tzinfo=datetime.UTC))
        kept = self.note_at(datetime.datetime(2029, 2, 28, 13, tzinfo=datetime.UTC))
        self.note_at(leap)
        tidy.run(leap)
        self.assertEqual(ids(kept, gone), written(kept))

    def test_more_years_than_there_have_been_keeps_everything(self):
        done = self.note_at(before(NOW, years=5))
        with clock(NOW):
            policies.change("audit-retention", 10**12, by=ada)
        tidy.run(NOW)
        self.assertEqual(ids(done), written(done))


class StillWorksTests(BunnyTestCase):
    """Everything that reads the change log, or what is worked out from it, after tidy."""

    logging = False  # P12

    def set_logging(self):
        if not self.logging:
            logging_off()

    def clear_all(self):
        """What tidy leaves once every line is older than the retention period: nothing but
        one written since, without which tidy would take its clock to be wrong.
        """
        later = before(timezone.now(), years=-10)
        line_from(later)
        tidy.run(later)
        self.assertEqual(list(Change.objects.values_list("record_kind", flat=True)), ["later"])

    def both_ways(self):
        """Run a subtest after tidy now, then one after the retention period."""
        yield "tidy now", tidy.run
        yield "retention", self.clear_all

    def test_versions_survive_tidy(self):
        self.set_logging()
        record, _ = note()
        seen = versions(record)
        save(Update(record, {"title": "B"}, seen), by=ada)
        found, stored = versions(record), all_versions()
        for label, run in self.both_ways():
            with self.subTest(label):
                run()
                self.assertEqual((versions(record), all_versions()), (found, stored))
                with self.assertRaises(StaleEdit):
                    save(Update(record, {"title": "C"}, seen), by=ada)

    def test_late_changes_are_still_late(self):
        self.set_logging()
        earlier = timezone.now() - datetime.timedelta(hours=1)
        record, _ = note()
        save(Update(record, {"status": "started"}), by=ada)
        save(Delete(record), by=ada)
        save(Restore(record), by=ada)
        for label, run in self.both_ways():
            with self.subTest(label):
                run()
                done = save(
                    Update(record, {"status": "called"}), Delete(record), by=ada, made_at=earlier
                )
                self.assertEqual(len(done.superseded), 2)
                stored = Note.all_objects.get(pk=record.pk)
                self.assertEqual((stored.status, stored.deleted), ("started", False))

    def history(self):
        """Someone who was given a Role, which was edited, and was deleted for a while."""
        start = timezone.now() - datetime.timedelta(days=100)

        def day(number):
            return start + number * DAY

        with clock(day(0)):
            person = make_person()
            role = Role(name="Door", tags=["CheckIn"])
            save(Create(role), by=ada)
            give(person.pk, role=role, by=ada)
        with clock(day(10)):
            save(Update(role, {"tags": ["LetterReader"]}, versions(role)), by=ada)
        with clock(day(20)):
            save(Delete(person), by=ada)
        with clock(day(30)):
            save(Restore(person), by=ada)
        moments = [day(number) for number in (5, 15, 25, 35)]
        expected = [{"CheckIn"}, {"LetterReader"}, set(), {"LetterReader"}]
        return person, moments, expected

    def test_tags_at_a_past_moment(self):
        self.set_logging()
        person, moments, expected = self.history()
        tidy.run()
        self.assertEqual([tags_at(person.pk, moment) for moment in moments], expected)

    def test_tags_at_after_the_retention_period_within_it(self):
        person, moments, expected = self.history()
        cutoffs = [moment + 2 * DAY for moment in moments]
        for number, cutoff in enumerate(cutoffs):
            with self.subTest(number):
                # A year and `cutoff` from now, so lines made before it are cleared.
                policies.change("audit-retention", 1, by=ada)
                later = cutoff.replace(year=cutoff.year + 1)
                line_from(later)
                tidy.run(later)
                self.assertFalse(Change.objects.filter(made_at__lt=cutoff))
                for moment, tags in zip(moments, expected):
                    if moment > cutoff:
                        self.assertEqual(tags_at(person.pk, moment), tags, moment)

    def test_refused_edits_can_still_be_seen_and_settled(self):
        self.set_logging()
        record, _ = note()
        seen = versions(record)
        save(Update(record, {"title": "B"}, seen), by=ada)
        save_or_keep(Update(record, {"title": "C"}, seen), by=ada)
        item = AwaitingMerge.objects.get()
        stored = Note.objects.get(pk=record.pk)
        shown = diff(item, current=stored)
        self.clear_all()
        self.assertEqual(AwaitingMerge.objects.get(), item)
        self.assertEqual(diff(item, current=stored), shown)
        settle(item, by=ada)
        self.assertTrue(AwaitingMerge.objects.get().settled)

    def test_the_access_warning_goes_by_the_same_things(self):
        self.set_logging()
        person = make_person()
        give(person.pk, tag="Staff", by=ada)

        def giving():
            give(person.pk, tag="TagAdmin", by=ada)

        changes = preview(giving)
        then = fingerprint(changes)
        for label, run in self.both_ways():
            with self.subTest(label):
                run()
                self.assertEqual(fingerprint(preview(giving)), then)
                self.assertTrue(records_stand(then))

    def test_root_mode_still_knows_whether_root_was_taken_away(self):
        self.set_logging()
        people = [make_person() for _ in range(3)]
        grants = [give(each.pk, tag="root", by=SYSTEM) for each in people]
        save(Delete(grants[0]), by=SYSTEM)
        save(Restore(grants[0]), by=SYSTEM)
        standing = root_standing(people[0].pk)
        self.clear_all()
        self.assertEqual(root_standing(people[0].pk), standing)
        take_away(grants[0], SYSTEM)
        self.assertEqual(root_standing(people[0].pk), frozenset())
        self.assertEqual(tags_of(people[0].pk), frozenset())

    def test_the_root_log_is_never_touched(self):
        self.set_logging()
        record, _ = note()
        save(Update(record, {"status": "done"}), by=root_mode)
        log = root_log()
        self.clear_all()
        self.assertEqual(root_log(), log)


class StillWorksWithLoggingOnTests(StillWorksTests):
    """The same, with P12 on: only the retention period takes lines away."""

    logging = True


class WrongClockTests(BunnyTestCase):
    """One wrong clock mustn't cost any history (§15): what is cleared can't be got back."""

    def written_at(self, moment):
        """An ordinary line and an always-logged one, written with the clock at `moment`."""
        with clock(moment):
            ordinary = save(Create(Note(title="A")), by=ada)
            always = save(Create(Role(name=f"Door {uuid.uuid4()}", tags=[])), by=ada)
        return ordinary, always

    def said(self, now):
        said = []
        tidy.run(now, say=said.append)
        return " ".join(said)

    def test_lines_written_while_the_clock_was_behind_are_kept(self):
        old = self.written_at(before(NOW, years=4))
        recent = self.written_at(NOW - DAY)
        behind = self.written_at(before(NOW, years=5))  # minutes ago, truly
        tidy.run(NOW)
        self.assertEqual(ids(*old), set())  # what was truly old still goes
        self.assertEqual(ids(*recent, *behind), written(*recent, *behind))

    def test_lines_dated_before_bunnyarchives_was_begun_are_not_old_by_that_date(self):
        # A new site whose machine started at 1970, and was put right afterwards.
        setup = self.written_at(datetime.datetime(1970, 1, 1, 0, 5, tzinfo=datetime.UTC))
        later = self.written_at(NOW - DAY)
        tidy.run(NOW)
        self.assertEqual(ids(*setup, *later), written(*setup, *later))

    def test_they_go_along_with_a_later_line_that_is_due(self):
        setup = self.written_at(datetime.datetime(1970, 1, 1, 0, 5, tzinfo=datetime.UTC))
        old = self.written_at(before(NOW, years=4))
        recent = self.written_at(NOW - DAY)
        tidy.run(NOW)
        self.assertEqual(ids(*setup, *old, *recent), written(*recent))

    def test_the_past_stays_right_when_a_role_was_made_under_a_wrong_clock(self):
        def on(year, month):
            return datetime.datetime(year, month, 1, 12, tzinfo=datetime.UTC)

        person = make_person()
        role = Role(name="Door", tags=["TagAdmin"])
        with clock(on(1970, 1)):
            save(Create(role), by=ada)
        with clock(on(2027, 3)):
            give(person.pk, role=role, by=ada)
            save(Update(role, {"tags": ["CheckIn"]}, versions(role)), by=ada)
        self.written_at(on(2032, 5))
        tidy.run(on(2032, 6))
        self.assertFalse(Change.objects.filter(received_at=on(2027, 3)))  # cleared, as due
        self.assertEqual(tags_at(person.pk, on(2032, 1)), {"CheckIn"})

    def ahead_by_less_than_the_period(self, years, days):
        with clock(before(NOW, years=years + 2)):
            policies.change("audit-retention", years, by=ada)
        old = self.written_at(before(NOW, years=years + 1))
        not_due = self.written_at(before(NOW, years=years) + 100 * DAY)
        recent = self.written_at(NOW - DAY)
        tidy.run(NOW + days * DAY)
        self.assertEqual(ids(*old), set())
        self.assertEqual(ids(*not_due, *recent), written(*not_due, *recent))

    def test_a_clock_ahead_by_less_than_three_years_takes_nothing_not_yet_due(self):
        self.ahead_by_less_than_the_period(years=3, days=700)

    def test_a_clock_ahead_by_less_than_one_year_takes_nothing_not_yet_due(self):
        self.ahead_by_less_than_the_period(years=1, days=330)

    def test_a_clock_far_ahead_clears_nothing_by_age(self):
        lines = self.written_at(NOW - DAY)
        tidy.run(before(NOW, years=-10))
        self.assertEqual(ids(*lines), written(*lines))

    def test_and_it_says_so(self):
        self.written_at(NOW - DAY)
        said = self.said(before(NOW, years=-10))
        self.assertIn("counted from the newest change log line, dated 2036-07-31", said)
        self.assertIn("clock is ahead", said)

    def test_a_clock_behind_the_last_line_clears_nothing_by_age_and_says_so(self):
        old = self.written_at(before(NOW, years=4))
        recent = self.written_at(NOW)
        said = self.said(NOW - 30 * DAY)
        self.assertEqual(ids(*old, *recent), written(*old, *recent))
        self.assertIn("Nothing was cleared for age", said)
        self.assertIn("after the time on this machine's clock", said)

    def test_nothing_is_said_when_nothing_is_wrong(self):
        self.assertEqual(self.said(NOW), "")  # an empty log
        self.written_at(before(NOW, years=4))
        self.written_at(NOW - DAY)
        self.assertEqual(self.said(NOW), "")

    def test_the_command_says_so(self):
        self.written_at(timezone.now())
        out = io.StringIO()
        with clock(before(timezone.now(), years=-10)):
            call_command("tidy", stdout=out)
        self.assertIn("counted from the newest change log line", out.getvalue())

    def test_what_was_written_while_logging_was_off_still_goes(self):
        with clock(NOW - DAY):
            logging_off()
            _, ordinary = note()
        tidy.run(before(NOW, years=-10))
        self.assertEqual(ids(ordinary), set())


class BatchTests(BunnyTestCase):
    """Deleting is done a batch at a time, so others can write in between."""

    def setUp(self):
        with clock(before(NOW, years=5)):
            for _ in range(5):
                save(Create(Note(title="A")), by=ada)
        with clock(NOW - DAY):
            save(Create(Note(title="A")), by=ada)
        self.lines = Change.objects.count()
        small = mock.patch.object(tidy, "_BATCH", 2)
        small.start()
        self.addCleanup(small.stop)

    def old_lines(self):
        return Change.objects.filter(received_at__lt=before(NOW, years=3)).count()

    def test_every_batch_is_cleared(self):
        old = self.old_lines()
        self.assertGreater(old, 4)  # several batches
        self.assertEqual(tidy.run(NOW)[0], ("Change log lines", old))
        self.assertEqual(Change.objects.count(), self.lines - old)

    def test_the_policies_are_read_again_for_each_batch(self):
        old = self.old_lines()
        answers = iter([3])  # then someone turns it to forever
        read = mock.patch.object(policies, "get", lambda key: next(answers, "forever"))
        with read:
            tidy.run(NOW)
        self.assertEqual(self.old_lines(), old - 2)

    def test_each_batch_is_its_own_transaction(self):
        old = self.old_lines()
        opened = []

        def fails_the_second_time():
            opened.append(None)
            if len(opened) == 2:
                raise RuntimeError("stopped part way")
            return writing()

        with mock.patch.object(tidy, "writing", fails_the_second_time):
            with self.assertRaises(RuntimeError):
                tidy.run(NOW)
        self.assertEqual(self.old_lines(), old - 2)  # the first batch stayed done


class DoorTests(BunnyTestCase):
    """tidy opens the way to write the change log, and nothing else gets through it."""

    def test_it_is_shut_again_afterwards(self):
        logging_off()
        record, _ = note()
        tidy.run()
        self.assertFalse(is_writing())
        self.assertRaises(UseSave, record.save)
        self.assertRaises(UseSave, Change.objects.all().delete)

    def test_a_job_from_another_app_cannot_write_records(self):
        seen = []

        def sneaky(now):
            seen.append(is_writing())
            Change.objects.all().delete()
            return 0

        note()
        with mock.patch.object(tidy, "_jobs", {"sneaky": sneaky}), self.assertRaises(UseSave):
            tidy.run()
        self.assertEqual(seen, [False])

    def test_two_jobs_cant_have_one_name(self):
        with mock.patch.object(tidy, "_jobs", {}):
            job = lambda now: 0
            tidy.add_job("things", job)
            tidy.add_job("things", job)  # the same one again, as when an app is made ready twice
            with self.assertRaises(ValueError):
                tidy.add_job("things", lambda now: 0)


class CommandTests(BunnyTestCase):
    def test_it_says_how_much_it_cleared(self):
        logging_off()
        _, done = note()
        Session.objects.create(
            session_key="x" * 32, session_data="", expire_date=timezone.now() - DAY
        )
        out = io.StringIO()
        call_command("tidy", stdout=out)
        self.assertIn(f"Change log lines cleared: {len(done.changes)}", out.getvalue())
        self.assertIn("Expired sign-ins cleared: 1", out.getvalue())
        out = io.StringIO()
        call_command("tidy", stdout=out)
        self.assertIn("Change log lines cleared: 0", out.getvalue())

    def test_tidy_clears_expired_sessions_only(self):
        for key, expires in (("a" * 32, -DAY), ("b" * 32, DAY)):
            Session.objects.create(
                session_key=key, session_data="", expire_date=timezone.now() + expires
            )
        tidy.run()
        self.assertEqual(list(Session.objects.values_list("pk", flat=True)), ["b" * 32])
