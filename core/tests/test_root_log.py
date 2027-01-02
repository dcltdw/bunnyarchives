"""The root log: what is done in root mode, which the database keeps for good."""

import contextvars
import datetime
import threading
import uuid
from importlib import import_module
from unittest import mock

import pyotp
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, migrations, transaction
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from core import models as core_models
from core import ops
from core import root_log
from core import save as saving
from core.access import HoldsRoot, NeedsTags, Viewer, declare, may
from core.grants import give, root_standing, take_away
from core.merge import save_or_keep
from core.middleware import Permissions
from core.models import Change, RootLogEntry
from core.records import all_kinds, writing
from core.root_log import note_root
from core.save import (
    SYSTEM,
    Actor,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    after_save,
    save,
    versions,
)
from core.testing import BunnyTestCase, unwatched
from core.tests.helpers import clock
from core.tests.models import Note, Sample
from core.tests.test_pages import PASSWORD, PageTestCase, make_user

ada = Actor(uuid.uuid4(), root_mode=True)
bea = Actor(uuid.uuid4())
# What protects the log, word for word. A trigger with the right name could let anything by.
TRIGGERS = {
    "core_rootlog_no_change": (
        "CREATE TRIGGER core_rootlog_no_change BEFORE UPDATE ON core_rootlogentry "
        "BEGIN SELECT RAISE(ABORT, 'A line of the root log is never changed.'); END"
    ),
    "core_rootlog_no_delete": (
        "CREATE TRIGGER core_rootlog_no_delete BEFORE DELETE ON core_rootlogentry "
        "BEGIN SELECT RAISE(ABORT, 'A line of the root log is never deleted.'); END"
    ),
    "core_rootlog_no_overwrite": (
        "CREATE TRIGGER core_rootlog_no_overwrite BEFORE INSERT ON core_rootlogentry "
        "WHEN EXISTS (SELECT 1 FROM core_rootlogentry WHERE id = NEW.id OR seq = NEW.seq) "
        "BEGIN SELECT RAISE(ABORT, 'A line of the root log is never written over.'); END"
    ),
}

# Every column the root log has had: its type, and whether it must be filled in. Old lines
# can't be filled in again, so a column is never taken away or changed. Add new ones here.
COLUMNS = {
    "seq": ("integer", True),
    "id": ("char(32)", True),
    "at": ("datetime", True),
    "made_at": ("datetime", True),
    "made_where": ("varchar(36)", True),
    "actor_id": ("char(32)", True),
    "change_actor_id": ("char(32)", False),
    "what": ("varchar(10)", True),
    "change_id": ("char(32)", False),
    "action_id": ("char(32)", False),
    "op": ("varchar(10)", True),
    "record_kind": ("varchar(40)", True),
    "record_id": ("char(32)", False),
    "part": ("varchar(100)", True),
    "before": ("text", False),
    "after": ("text", False),
    "superseded": ("bool", True),
}


def lines(**only):
    return list(RootLogEntry.objects.filter(**only).order_by("seq"))


class ProtectionTests(BunnyTestCase):
    """What the database itself refuses, whatever the program or anyone at a prompt asks."""

    def setUp(self):
        note_root(ada, "entered")
        note_root(ada, "left")

    def run_sql(self, sql, params=()):
        with unwatched(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def stored(self):
        return list(RootLogEntry.objects.order_by("seq").values())

    def assert_refused(self, *statements):
        before = self.stored()
        for sql in statements:
            with self.subTest(sql), self.assertRaises(DatabaseError), transaction.atomic():
                self.run_sql(sql)
        self.assertEqual(self.stored(), before)

    def test_the_database_refuses_to_change_the_log(self):
        self.assert_refused(
            "UPDATE core_rootlogentry SET what = 'x'",
            "DELETE FROM core_rootlogentry",
            "INSERT OR REPLACE INTO core_rootlogentry SELECT * FROM core_rootlogentry",
        )

    def test_nor_by_other_ways_of_saying_it(self):
        # Each column but the two that must be unique, to copy a row over another.
        rest = ", ".join(name for name in COLUMNS if name not in ("seq", "id"))
        new_id = uuid.uuid4().hex
        self.assert_refused(
            "UPDATE OR REPLACE core_rootlogentry SET what = 'x'",
            "REPLACE INTO core_rootlogentry SELECT * FROM core_rootlogentry",
            "DELETE FROM core_rootlogentry WHERE what = 'left'",
            # The same ID as a row there, at another place in the table.
            f"INSERT OR REPLACE INTO core_rootlogentry (seq, id, {rest}) "
            f"SELECT seq + 100, id, {rest} FROM core_rootlogentry",
            # The same place in the table, under another ID.
            f"INSERT OR REPLACE INTO core_rootlogentry (seq, id, {rest}) "
            f"SELECT seq, '{new_id}', {rest} FROM core_rootlogentry",
            "INSERT INTO core_rootlogentry SELECT * FROM core_rootlogentry WHERE true "
            "ON CONFLICT (id) DO UPDATE SET what = 'x'",
        )

    def test_django_is_refused_too(self):
        for name, attempt in (
            ("update", lambda: RootLogEntry.objects.update(what="left")),
            ("delete", lambda: RootLogEntry.objects.all().delete()),
            ("save", lambda: RootLogEntry.objects.first().save()),
        ):
            with self.subTest(name), writing():
                with self.assertRaises(DatabaseError), transaction.atomic():
                    attempt()
        self.assertEqual(len(self.stored()), 2)

    def test_the_triggers_exist_after_every_migration(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = %s",
                [RootLogEntry._meta.db_table],
            )
            found = {name: " ".join(sql.split()) for name, sql in cursor.fetchall()}
        self.assertEqual(found, TRIGGERS)

    def test_no_migration_takes_away_or_changes_a_column(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA table_info(core_rootlogentry)")
            found = {name: (kind.lower(), bool(required)) for _, name, kind, required, *_ in cursor}
        self.assertEqual({name: found.get(name) for name in COLUMNS}, COLUMNS)

    def test_no_migration_takes_the_protection_away_again(self):
        migration = import_module("core.migrations.0004_rootlogentry").Migration
        sql = [each for each in migration.operations if isinstance(each, migrations.RunSQL)]
        self.assertTrue(sql)
        self.assertEqual([each.reversible for each in sql], [False] * len(sql))


class SaveTests(BunnyTestCase):
    def test_every_root_change_is_in_both_logs(self):
        note = Note(title="A")
        done = [save(Create(note), by=ada)]
        done.append(save(Update(note, {"status": "done", "title": "B"}, versions(note)), by=ada))
        done.append(save(Delete(note), by=ada))
        done.append(save(Restore(note), by=ada))
        done.append(save(Purge(note, ("body",)), by=ada))
        late = note.created_at - datetime.timedelta(days=1)
        done.append(save(Update(note, {"status": "old"}), by=ada, made_at=late))
        changes = [change for each in done for change in each.changes]
        self.assertTrue(changes[-1].superseded)

        entries = lines()
        self.assertEqual([each.change_id for each in entries], [each.id for each in changes])
        for entry, change in zip(entries, changes):
            with self.subTest(change.op, part=change.part):
                self.assertEqual(entry.what, "change")
                for name in (
                    "made_at",
                    "made_where",
                    "actor_id",
                    "action_id",
                    "op",
                    "record_kind",
                    "record_id",
                    "part",
                    "superseded",
                ):
                    self.assertEqual(getattr(entry, name), getattr(change, name), name)
                self.assertEqual(entry.change_actor_id, change.actor_id)
                # The values too, but for a part whose values are left out.
                kept = change.part not in ("allergy", "secret")
                self.assertEqual(
                    (entry.before, entry.after),
                    (change.before, change.after) if kept else (None, None),
                )
                self.assertEqual(entry.at, change.received_at)
                self.assertTrue(change.root_mode and change.always_logged)

    def test_what_is_done_outside_root_mode_is_not_in_it(self):
        save(Create(Note(title="A")), by=bea)
        save(Create(Note(title="A")), by=SYSTEM)
        self.assertEqual(lines(), [])

    def test_medical_and_contact_values_are_left_out(self):
        note = Note(title="A", allergy="penicillin", secret="hunter2", status="new")
        save(Create(note), by=ada)
        save(Update(note, {"allergy": "peanuts", "secret": "hunter3"}, versions(note)), by=ada)
        person = get_user_model()(name="Cat", email="cat@example.org", password="a hash")
        save(Create(person), by=ada)
        save(Update(person, {"email": "dog@example.org"}, versions(person)), by=ada)
        save(Purge(person, ("email",)), by=ada)
        # What someone entered and had refused, which can be any part's value.
        save(
            Create(
                core_models.AwaitingMerge(
                    owner_id=bea.person_id,
                    record_kind="note",
                    record_id=note.pk,
                    part="allergy",
                    submitted="shellfish",
                    refused_action_id=uuid.uuid4(),
                    was_stale=True,
                )
            ),
            by=ada,
        )
        hidden = {
            ("note", "allergy"),
            ("note", "secret"),
            ("person", "email"),
            ("person", "password"),
            ("person", "sign_in_stamp"),
            ("awaiting_merge", "submitted"),
        }
        named = set()
        for entry in lines():
            if (entry.record_kind, entry.part) in hidden:
                named.add((entry.record_kind, entry.part))
                self.assertIsNone(entry.before, entry.part)
                self.assertIsNone(entry.after, entry.part)
        self.assertEqual(named, hidden)
        everything = repr(list(RootLogEntry.objects.values()))
        for value in ("penicillin", "peanuts", "shellfish", "cat@", "dog@", "hunter", "a hash"):
            self.assertNotIn(value, everything)
        # The change log has the medical ones, and other parts are in both.
        self.assertIn("penicillin", repr(list(Change.objects.values())))
        self.assertEqual(lines(part="title")[0].after, "A")
        self.assertEqual(lines(part="name")[0].after, "Cat")

    def test_a_save_that_is_undone_leaves_no_line(self):
        def no(ops, by):
            raise Refusal("No.")

        with mock.patch.object(saving, "_checks", []):
            after_save("note")(no)
            with self.assertRaises(Refusal):
                save(Create(Note(title="A")), by=ada)
        self.assertEqual(lines(), [])

    def test_if_the_line_cannot_be_written_nothing_is_saved(self):
        with mock.patch.object(root_log, "RootLogEntry", side_effect=RuntimeError("full")):
            with self.assertRaises(RuntimeError):
                save(Create(Note(title="A")), by=ada)
        self.assertEqual((Note.all_objects.count(), Change.objects.count()), (0, 0))

    def test_only_a_person_can_be_in_root_mode(self):
        nobody = Actor(None, root_mode=True)
        with self.assertRaises(ValueError):
            save(Create(Note(title="A")), by=nobody)
        with self.assertRaises(ValueError):
            note_root(nobody, "entered")
        self.assertEqual((Note.all_objects.count(), lines()), (0, []))

    def test_entering_and_leaving_are_noted(self):
        note_root(ada, "entered")
        note_root(ada, "left")
        self.assertEqual(
            [(each.what, each.actor_id, each.change_id, each.record_id) for each in lines()],
            [("entered", ada.person_id, None, None), ("left", ada.person_id, None, None)],
        )
        self.assertLess(timezone.now() - lines()[0].at, datetime.timedelta(minutes=1))
        for line in lines():
            self.assertEqual((line.made_at, line.made_where), (line.at, "site"))
        with self.assertRaises(ValueError):
            note_root(ada, "change")


class KindsKeptOutTests(BunnyTestCase):
    """Record types that say the log may hold no value of them (core.records.Record)."""

    def test_one_that_names_no_part_shows_no_value_either(self):
        # Nobody would think to look for values under a line that doesn't say what they are of.
        with mock.patch.object(Sample, "part_names_in_root_log", False):
            self.assertTrue(Sample.root_log_hides(None))
            self.assertTrue(Sample.root_log_hides(Sample.parts["count"]))
        self.assertFalse(Sample.root_log_hides(None))

    def test_what_belongs_to_one_is_kept_out_with_it(self):
        for kind, model in all_kinds().items():
            if model.parent_field is None:
                continue
            parent = model._meta.get_field(model.parent_field).related_model
            if parent.root_log_hides(None):
                with self.subTest(kind):
                    self.assertTrue(model.root_log_hides(None))


class NetTests(BunnyTestCase):
    """A save by the person in root mode, during their request, is root however it is made."""

    def setUp(self):
        self.ada = make_user("ada@example.org")
        give(self.ada.pk, tag="root", by=SYSTEM)

    def request(self, view, *, root_mode=True):
        request = RequestFactory().get("/")
        request.user = self.ada
        request.entered_code = True
        request.root_mode = root_mode
        return Permissions(lambda request: view(request) or HttpResponse())(request)

    def saved(self, by):
        """Save something as `by`. Returns what the change log says and the root log says:
        whether it was done as root, and who the root log puts it under, if it has it.
        """
        note = Note(title="A")
        done = save(Create(note), by=by)
        ((actor, root_mode, always),) = {
            (change.actor_id, change.root_mode, change.always_logged) for change in done.changes
        }
        self.assertEqual(actor, by.person_id)
        logged = {line.actor_id for line in lines(record_id=note.pk)}
        # Kept in the change log even when logging is switched off. Retention still clears it.
        self.assertEqual(always, bool(logged))
        return root_mode, next(iter(logged), None)

    def test_a_plain_actor_of_theirs_is_treated_as_root(self):
        results = []
        self.request(lambda request: results.append(self.saved(Actor(self.ada.pk))))
        self.assertEqual(results, [(True, self.ada.pk)])

    def test_and_the_rules_are_told_so(self):
        # What the log calls root is what the rules judged as root.
        self.request(lambda request: give(self.ada.pk, tag="root", by=Actor(self.ada.pk)) and None)
        bea = make_user("bea@example.org")
        self.request(lambda request: give(bea.pk, tag="root", by=Actor(self.ada.pk)) and None)
        self.assertEqual(lines(record_kind="grant", part="tag")[0].after, "root")

    def test_not_outside_root_mode(self):
        results = []
        self.request(
            lambda request: results.append(self.saved(Actor(self.ada.pk))), root_mode=False
        )
        self.assertEqual(results, [(False, None)])

    def test_what_is_saved_in_another_name_is_logged_under_who_is_in_root_mode(self):
        results = []
        someone = Actor(uuid.uuid4())

        def view(request):
            results.append(self.saved(someone))
            results.append(self.saved(SYSTEM))
            results.append(self.saved(Actor(uuid.uuid4(), root_mode=True)))

        self.request(view)
        self.assertEqual(results, [(False, self.ada.pk), (False, self.ada.pk), (True, self.ada.pk)])
        # The request over, there is nobody to put it under.
        self.assertEqual(self.saved(SYSTEM), (False, None))

    def test_and_the_line_says_in_whose_name(self):
        someone = uuid.uuid4()
        notes = [Note(title="own"), Note(title="theirs"), Note(title="the program's")]

        def view(request):
            for note, by in zip(notes, (Actor(self.ada.pk), Actor(someone), SYSTEM), strict=True):
                save(Create(note), by=by)

        self.request(view)
        for note, name in zip(notes, (self.ada.pk, someone, None), strict=True):
            found = {(each.actor_id, each.change_actor_id) for each in lines(record_id=note.pk)}
            self.assertEqual(found, {(self.ada.pk, name)})

    def test_the_rules_treat_another_name_as_before(self):
        bea = make_user("bea@example.org")

        def view(request):
            with self.assertRaisesMessage(Refusal, "from root mode"):
                give(bea.pk, tag="root", by=Actor(bea.pk))

        self.request(view)

    def test_it_ends_with_the_request(self):
        self.request(lambda request: None)
        self.assertEqual(self.saved(Actor(self.ada.pk)), (False, None))

    def test_it_ends_with_a_request_that_breaks(self):
        def view(request):
            raise RuntimeError("broke")

        with self.assertRaises(RuntimeError):
            self.request(view)
        self.assertEqual(self.saved(Actor(self.ada.pk)), (False, None))

    def test_no_other_thread_gets_it(self):
        seen = []

        def look():
            seen.append(root_log.root_request_person())

        def view(request):
            look()
            plain = threading.Thread(target=look)
            # As asyncio.to_thread and asgiref do it: with a copy of this context.
            copied = threading.Thread(target=contextvars.copy_context().run, args=(look,))
            for thread in (plain, copied):
                thread.start()
                thread.join()

        self.request(view)
        self.assertEqual(seen, [self.ada.pk, None, None])

    def test_it_stops_when_root_mode_is_ended_within_the_request(self):
        results = []

        def view(request):
            root_log.end_root_request()
            results.append(self.saved(Actor(self.ada.pk)))

        self.request(view)
        self.assertEqual(results, [(False, None)])

    def test_core_wants_both_the_mark_and_a_root_tag_that_counts(self):
        def viewer(**marks):
            request = RequestFactory().get("/")
            request.user = self.ada
            for name, value in marks.items():
                setattr(request, name, value)
            Permissions(lambda request: HttpResponse())(request)
            return request.viewer.root_mode

        self.assertIs(viewer(entered_code=True, root_mode=True), True)
        self.assertIs(viewer(entered_code=True), False)  # nobody marked it
        self.assertIs(viewer(entered_code=True, root_mode="yes"), False)
        self.assertIs(viewer(root_mode=True), False)  # no code, so root doesn't count
        self.ada = make_user("cat@example.org")  # no root tag
        self.assertIs(viewer(entered_code=True, root_mode=True), False)


class StandingTests(BunnyTestCase):
    """Whether someone has held root without a break, for as long as root mode asks."""

    def setUp(self):
        self.people = [make_user(f"{name}@example.org") for name in ("ada", "bea", "cat", "dan")]
        self.ada = self.people[0]
        self.grant, *_ = [give(person.pk, tag="root", by=SYSTEM) for person in self.people[:3]]
        self.before = root_standing(self.ada.pk)

    def holds_on(self):
        return bool(self.before & root_standing(self.ada.pk))

    def test_it_stays_while_they_hold_it(self):
        self.assertTrue(self.before)
        give(self.people[3].pk, tag="root", by=SYSTEM)
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        save(Update(self.ada, {"name": "Ada"}, versions(self.ada)), by=SYSTEM)
        self.assertTrue(self.holds_on())

    def test_someone_without_root_has_none(self):
        self.assertEqual(root_standing(self.people[3].pk), frozenset())

    def test_taking_it_away_breaks_it_even_if_it_is_given_back(self):
        take_away(self.grant, by=SYSTEM)
        self.assertEqual(root_standing(self.ada.pk), frozenset())
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.assertTrue(root_standing(self.ada.pk))
        self.assertFalse(self.holds_on())

    def test_so_does_deleting_and_restoring_the_grant(self):
        save(Delete(self.grant), by=SYSTEM)
        save(Restore(self.grant), by=SYSTEM)
        self.assertFalse(self.holds_on())

    def test_so_does_deleting_and_restoring_the_account(self):
        save(Delete(self.ada), by=SYSTEM)
        self.assertEqual(root_standing(self.ada.pk), frozenset())
        save(Restore(self.ada), by=SYSTEM)
        self.assertFalse(self.holds_on())


class HoldsRootTests(BunnyTestCase):
    def test_it_goes_by_a_root_tag_that_counts(self):
        with mock.patch.dict("core.access._declared"):
            declare("thing.use", HoldsRoot(), "use the thing")
            person = uuid.uuid4()
            holding = frozenset({"root"})
            self.assertTrue(may(Viewer(person, holding, holding), "thing.use").allowed)
            waiting = may(Viewer(person, holding, frozenset()), "thing.use")
            self.assertFalse(waiting.allowed)
            self.assertEqual(waiting.contributions, (("root", False),))
            self.assertIn("You hold root, but can't use it now.", waiting.explanation)
            self.assertFalse(may(Viewer(person, frozenset(), frozenset()), "thing.use").allowed)
            self.assertFalse(may(Viewer(None, holding, holding), "thing.use").allowed)
        with self.assertRaises(ValueError):
            declare("thing.other", NeedsTags("root"), "use the other thing")


class RootLogPageTests(PageTestCase):
    def enter_root_mode(self):
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.sign_in()
        self.enter_code()
        response = self.client.post("/root-mode/", {"password": PASSWORD})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def read(self, address="/root-log/"):
        response = self.client.get(address)
        self.assertEqual(response.status_code, 200)
        return response

    def test_reading_the_log_with_the_tag_or_in_root_mode_only(self):
        response = self.client.get("/root-log/")
        self.assertRedirects(response, "/sign-in/?next=/root-log/", fetch_redirect_response=False)

        for tag in ("Staff", "TagAdmin", "AuditReader", "root"):
            give(self.ada.pk, tag=tag, by=SYSTEM)
        self.sign_in()
        self.enter_code()
        self.assert_refused(self.client.get("/root-log/"))  # holding root is not enough
        self.client.post("/root-mode/", {"password": PASSWORD})
        self.assertContains(self.read(), "because you are in root mode")

        self.client.post("/sign-out/")
        give(self.bea.pk, tag="RootLogReader", by=SYSTEM)
        self.sign_in(self.bea)
        self.assertContains(self.read(), "because you hold RootLogReader")

    def test_the_header_leads_to_it(self):
        link = '<a href="/root-log/">Root log</a>'
        self.sign_in()
        self.assertNotContains(self.client.get("/"), link)
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        self.assertContains(self.client.get("/"), link, count=1)

    def test_it_says_who_did_what(self):
        self.enter_root_mode()
        note = Note(title="A", body="<b>first</b>", allergy="penicillin", secret="hunter2")
        save(Create(note), by=Actor(self.ada.pk, root_mode=True))
        save(Delete(note), by=Actor(self.ada.pk, root_mode=True))
        html = self.read().content.decode()
        for shown in (
            "Ada",
            str(self.ada.pk),
            "Switched root mode on",
            str(note.pk),
            "&lt;b&gt;first&lt;/b&gt;",
            "Values not kept in this log.",
        ):
            self.assertIn(shown, html)
        for hidden in ("penicillin", "hunter2", "<b>first</b>"):
            self.assertNotIn(hidden, html)
        # Newest first.
        self.assertLess(html.index("Deleted"), html.index("Switched root mode on"))

    def test_the_hour_the_clocks_go_back_says_which_time_it_is(self):
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        ops.change("time-zone", "America/New_York", by=SYSTEM)
        # 05:30 and 06:30 UTC are both 1:30 in New York that night.
        for hour in (5, 6):
            with clock(datetime.datetime(2026, 11, 1, hour, 30, tzinfo=datetime.UTC)):
                save(Create(Note(title="A")), by=Actor(uuid.uuid4(), root_mode=True))
        self.sign_in()
        page = self.read()
        self.assertContains(page, "1 November 2026, 01:30:00 EDT")
        self.assertContains(page, "1 November 2026, 01:30:00 EST")

    def test_it_copes_with_what_is_no_longer_there(self):
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        gone = uuid.uuid4()
        with writing():
            RootLogEntry.objects.bulk_create(
                [
                    RootLogEntry(
                        at=timezone.now(),
                        made_at=timezone.now(),
                        made_where="site",
                        actor_id=gone,
                        what="change",
                        change_id=uuid.uuid4(),
                        action_id=uuid.uuid4(),
                        op="update",
                        record_kind="old_kind",
                        record_id=uuid.uuid4(),
                        part="old_part",
                        after="kept",
                        superseded=True,
                    )
                ]
            )
        self.sign_in()
        response = self.read()
        for shown in ("old_kind", "old_part", "kept", str(gone), "Arrived late"):
            self.assertContains(response, shown)

    @mock.patch("core.views.root_log.PAGE_SIZE", 3)
    def test_it_is_shown_a_page_at_a_time_newest_first(self):
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        self.sign_in()
        self.assertContains(self.read(), "Nothing has been done in root mode.")
        people = [uuid.uuid4() for _ in range(7)]
        for person in people:
            note_root(Actor(person, root_mode=True), "entered")

        def shown(response):
            html = response.content.decode()
            return [number for number, person in enumerate(people) if str(person) in html]

        first = self.read()
        self.assertEqual(shown(first), [4, 5, 6])
        html = first.content.decode()
        self.assertLess(html.index(str(people[6])), html.index(str(people[4])))
        self.assertNotIn("Newest entries", html)
        older = first.context["older"]
        self.assertContains(first, f'href="/root-log/?before={older}"')

        second = self.read(f"/root-log/?before={older}")
        self.assertEqual(shown(second), [1, 2, 3])
        self.assertContains(second, 'href="/root-log/">Newest entries')
        third = self.read(f"/root-log/?before={second.context['older']}")
        self.assertEqual(shown(third), [0])
        self.assertIsNone(third.context["older"])
        self.assertNotContains(third, "Older entries")

    def test_a_place_that_is_not_one_is_refused_in_words(self):
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        self.sign_in()
        for place in ("x", "-1", "1.5", "", "9" * 40, "١"):
            with self.subTest(place):
                response = self.client.get("/root-log/", {"before": place})
                self.assertContains(response, "no such place in the log", status_code=400)

    def test_it_shows_when_and_where_a_change_was_made_if_not_here_and_then(self):
        self.enter_root_mode()
        root = Actor(self.ada.pk, root_mode=True)
        save(Create(Note(title="now")), by=root)
        html = self.read().content.decode()
        self.assertNotIn("Dated", html)
        self.assertNotIn("Made on", html)

        then = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
        with mock.patch.object(saving, "here", return_value="a-laptop"):
            save(Create(Note(title="then")), by=root, made_at=then)
        html = self.read().content.decode()
        self.assertRegex(html, r'Dated <time datetime="[^"]+">2 January 2026, 03:04:05 UTC</time>')
        self.assertIn("Made on a-laptop", html)

    def test_it_says_when_something_was_saved_in_another_name(self):
        self.enter_root_mode()
        save(Create(Note(title="own")), by=Actor(self.ada.pk, root_mode=True))
        self.assertNotContains(self.read(), "Saved in the name")

        with root_log.root_request(self.ada.pk):
            save(Create(Note(title="theirs")), by=Actor(self.bea.pk))
        html = self.read().content.decode()
        self.assertIn(f"Saved in the name of {self.bea.name} (account {self.bea.pk}).", html)
        self.assertNotIn("the program itself", html)

        with root_log.root_request(self.ada.pk):
            save(Create(Note(title="the program's")), by=SYSTEM)
        self.assertContains(self.read(), "Saved in the name of the program itself.")

    def test_it_says_what_the_names_are(self):
        give(self.ada.pk, tag="RootLogReader", by=SYSTEM)
        self.sign_in()
        self.assertContains(
            self.read(), "Names are as they are now. The account number says who it was."
        )

    def test_a_change_to_nothing_says_so(self):
        self.enter_root_mode()
        sample = Sample(day=datetime.date(2027, 1, 2))
        save(Create(sample), by=Actor(self.ada.pk, root_mode=True))
        save(Update(sample, {"day": None}), by=Actor(self.ada.pk, root_mode=True))
        html = self.read().content.decode()
        before = r"<dt>Before</dt>\s*<dd>2027-01-02</dd>"
        self.assertRegex(html, before + r"\s*<dt>After</dt>\s*<dd>nothing</dd>")

    def test_a_page_that_builds_its_own_actor_is_logged_too(self):
        self.enter_root_mode()
        self.assertEqual(self.client.get("/test/own-actor/").status_code, 200)
        line = Change.objects.filter(record_kind="note").first()
        self.assertEqual((line.actor_id, line.root_mode), (self.ada.pk, True))
        self.assertTrue(lines(record_kind="note"))

    async def test_and_when_served_as_uvicorn_serves_it(self):
        await sync_to_async(give)(self.ada.pk, tag="root", by=SYSTEM)
        client = self.async_client
        await client.post("/sign-in/", {"email": self.ada.email, "password": PASSWORD})
        secret = (await client.get("/code/set-up/")).context["setup"].secret
        await client.post("/code/set-up/", {"code": pyotp.TOTP(secret).now()})
        await client.post("/root-mode/", {"password": PASSWORD})
        self.assertEqual((await client.get("/test/own-actor/")).status_code, 200)

        def after():
            self.assertTrue(lines(record_kind="note"))
            # And nothing carries over to what comes after the request.
            done = save(Create(Note(title="later")), by=Actor(self.ada.pk))
            self.assertEqual({change.root_mode for change in done.changes}, {False})

        await sync_to_async(after)()

    def test_refusing_it_names_the_tag(self):
        self.sign_in()
        self.assertContains(
            self.client.get("/root-log/"),
            "It takes the tag RootLogReader, or root mode.",
            status_code=403,
        )


class AwaitingMergeValuesTests(BunnyTestCase):
    def test_a_refused_root_edit_keeps_its_values_out_of_the_log(self):
        note = Note(title="A")
        save(Create(note), by=SYSTEM)
        old = versions(note)
        save(Update(note, {"allergy": "stored"}, old), by=SYSTEM)
        save_or_keep(Update(note, {"allergy": "shellfish"}, old), by=ada)
        self.assertTrue(lines(record_kind="awaiting_merge", part="submitted"))
        self.assertNotIn("shellfish", repr(list(RootLogEntry.objects.values())))
