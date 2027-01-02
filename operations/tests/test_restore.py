"""Restoring: which backup is put back, and repeating what was removed since (operations).

Nothing here reaches AWS (see test_removals.Elsewhere): the removal list and the backups are
folders. The tests that need restic are skipped without it, unless BUNNY_NEED_TOOLS=1.
"""

import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.test import Client, SimpleTestCase, override_settings
from django.utils import timezone

from botocore.exceptions import ClientError

from bunnyarchives import asof
from bunnyarchives.keys import get_key
from cipherdb.base import open_file
from core import tidy
from core import ops, policies
from core.grants import give, root_holder_ids, take_away
from core.models import Change, Grant, OpsParameter, PolicyValue, Role
from core.save import SYSTEM, Create, Delete, Purge, Restore, save
from core.testing import BunnyTestCase
from first_run.models import SetupState
from deploy import backups_as_of
from deploy.tests.test_backups_as_of import BUCKET as A_BUCKET
from deploy.tests.test_backups_as_of import FakeS3
from operations import backup, closed, removals, restore, storage
from operations.copy import check_copy, copy_database
from operations.management.commands import restore_backup
from operations.models import Removal
from operations.tests.test_backup import DATABASE, ROWS, BackupTestCase, at
from operations.tests.test_removals import (
    BUCKET,
    EMAIL,
    NAME,
    Elsewhere,
    a_person,
    a_role,
    change,
    granted,
)
from people.models import Person
from people.temporary import reset_sign_in
from people.tests.helpers import RIGHT, make_person

WHEN = datetime.datetime(2026, 3, 1, 12, tzinfo=datetime.UTC)
NEW_PASSWORD = "a made up password set later"
# A copy of now: the backups that these tests make are of now, and a copy is looked through from
# the time in its name.
NOW = datetime.datetime.now(datetime.UTC)
COPY = asof.folder_name(NOW, NOW)


class RepeatCase(Elsewhere, BunnyTestCase):
    """A database as a backup has it, and the removal list as it is now."""

    def setUp(self):
        super().setUp()
        data = self.folder / "data"
        data.mkdir()
        self.enterContext(override_settings(DATA_DIR=data))
        self.to_folder()
        self.store = storage.open_storage(os.environ["BUNNY_REMOVALS"])

    def since_the_backup(self, do):
        """Do something, keep what it put on the list, and undo it: what is left is the
        database as a backup from before would have it. Returns the entries.
        """
        before = set(Removal.objects.values_list("pk", flat=True))
        with transaction.atomic():
            do()
            new = Removal.objects.exclude(pk__in=before).order_by("made_at", "id")
            entries = [(removals.entry_name(row), removals.entry_data(row)) for row in new]
            transaction.set_rollback(True)
        for name, data in entries:
            self.store.put(name, data)
        return [json.loads(data) for _, data in entries]

    def on_the_list(self, what, **values):
        """An entry made by hand. Returns its id."""
        row = Removal(
            id=uuid.uuid4(),
            what=what,
            record_kind="person",
            record_id=uuid.uuid4(),
            change_id=uuid.uuid4(),
            made_at=timezone.now(),
            names=[],
        )
        for name, value in values.items():
            setattr(row, name, value)
        self.store.put(removals.entry_name(row), removals.entry_data(row))
        return str(row.id)

    def command(self, *arguments, typed=None):
        said = StringIO()
        with mock.patch("builtins.input", return_value=typed):
            call_command(*arguments, stdout=said)
        return said.getvalue()

    def restoring(self):
        """As `bunny restore` leaves things before the removals are repeated."""
        self.agree_to_what_is_pending()
        closed.begin_restore(WHEN)

    def agree_to_what_is_pending(self):
        """As a person does by typing "remove N". Nothing if the list can't be read."""
        try:
            entries = removals.waiting()
        except removals.ListUnreadable:
            return
        closed.agree([entry.name for entry in entries if not entry.problem])

    def open_the_site(self):
        """As "bunny open" does, with the answer typed."""
        try:
            pending = sum(count for _, count in removals.summary(removals.waiting()))
        except removals.ListUnreadable:
            pending = 0
        self.command("open_site", "--ask", typed=f"remove {pending}")
        return self.command("open_site")

    def assert_repeated(self, entries, done=1, absent=0):
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, found.refused), (done, absent, ()))
        rows = Removal.objects.filter(pk__in=[entry["id"] for entry in entries])
        self.assertEqual(rows.count(), len(entries))  # saved, under their own ids
        self.assertFalse(rows.filter(sent_at=None).exists())  # they are on the list already
        return found


class RepeatMissingTests(RepeatCase):
    def test_everything_removed_since_the_backup_is_removed_again_deleted(self):
        role = a_role()
        entries = self.since_the_backup(lambda: save(Delete(role), by=SYSTEM))
        self.assertFalse(Role.all_objects.get(pk=role.pk).deleted)
        found = self.assert_repeated(entries)
        self.assertTrue(Role.all_objects.get(pk=role.pk).deleted)
        self.assertIn("deleted", found.repeated[0])
        # The repeat's own save is not noted as another removal.
        self.assertEqual(Removal.objects.count(), 1)

    def test_everything_removed_since_the_backup_is_removed_again_purged(self):
        person = a_person()
        entries = self.since_the_backup(
            lambda: save(Purge(person, ("name", "email")), by=SYSTEM)
        )
        found = self.assert_repeated(entries)
        stored = Person.all_objects.get(pk=person.pk)
        self.assertEqual((stored.name, stored.email), ("", ""))
        self.assertEqual(Removal.objects.count(), 1)
        # What is printed goes by ids, as logs do.
        said = " ".join(found.repeated)
        self.assertIn(str(person.pk), said)
        self.assertNotIn(NAME, said)
        self.assertNotIn(EMAIL, said)

    def test_everything_removed_since_the_backup_is_removed_again_taken_away(self):
        grant = granted(a_person(), tag="Committer")
        entries = self.since_the_backup(
            lambda: take_away(Grant.objects.get(pk=grant.pk), by=SYSTEM)
        )
        found = self.assert_repeated(entries)
        self.assertIsNotNone(Grant.all_objects.get(pk=grant.pk).removed_at)
        self.assertIn("Committer", found.repeated[0])
        self.assertEqual(Removal.objects.count(), 1)

    def test_everything_removed_since_the_backup_is_removed_again_tags_dropped(self):
        role = a_role()
        entries = self.since_the_backup(
            lambda: change(Role.objects.get(pk=role.pk), tags=["LetterReader"])
        )
        found = self.assert_repeated(entries)
        self.assertEqual(Role.objects.get(pk=role.pk).tags, ["LetterReader"])
        self.assertIn("Committer", found.repeated[0])
        self.assertEqual(Removal.objects.count(), 1)

    def test_everything_removed_since_the_backup_is_removed_again_password_changed(self):
        person = a_person()
        entries = self.since_the_backup(
            lambda: change(Person.objects.get(pk=person.pk), password="made-up-hash")
        )
        self.assert_repeated(entries)
        self.assertEqual(Person.objects.get(pk=person.pk).password, "")
        self.assertEqual(Removal.objects.count(), 1)

    def test_what_is_printed_says_which_role_was_taken_away(self):
        person, role = a_person(), a_role("Made Up Writers")
        grant = granted(person, role=role)
        entries = self.since_the_backup(
            lambda: take_away(Grant.objects.get(pk=grant.pk), by=SYSTEM)
        )
        (said,) = self.assert_repeated(entries).repeated
        self.assertIn("the Role 'Made Up Writers'", said)
        self.assertEqual(said.count(str(person.pk)), 1)

    def test_they_are_done_oldest_first(self):
        first, second = a_role("Made Up One"), a_role("Made Up Two")

        def remove():
            save(Delete(Role.objects.get(pk=second.pk)), by=SYSTEM)
            save(Delete(Role.objects.get(pk=first.pk)), by=SYSTEM)

        self.since_the_backup(remove)
        done = []
        real = removals.repeat
        with mock.patch.object(removals, "repeat", lambda row: done.append(row) or real(row)):
            removals.repeat_missing()
        self.assertEqual([str(row.record_id) for row in done], [str(second.pk), str(first.pk)])

    def test_what_the_backup_already_had_is_not_repeated(self):
        role = a_role()
        save(Delete(role), by=SYSTEM)
        removals.send_waiting()
        save(Restore(role), by=SYSTEM)  # put back before the backup was made
        with mock.patch.object(storage.FolderStorage, "get") as fetched:
            found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, found.refused), (0, 0, ()))
        self.assertFalse(Role.all_objects.get(pk=role.pk).deleted)
        fetched.assert_not_called()

    def test_an_old_removal_whose_log_line_was_tidied_is_not_repeated(self):
        # Decision 6: it goes by the list's own row, which the tidy job never clears.
        role = a_role()
        long_ago = timezone.now() - datetime.timedelta(days=365 * 10)
        save(Delete(role), by=SYSTEM, made_at=long_ago)
        removals.send_waiting()
        save(Restore(role), by=SYSTEM)
        line = Removal.objects.get().change_id
        tidy.run(timezone.now())
        self.assertFalse(Change.objects.filter(pk=line).exists())
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, found.refused), (0, 0, ()))
        self.assertFalse(Role.all_objects.get(pk=role.pk).deleted)

    def test_a_second_restore_does_not_repeat_the_first_ones(self):
        person = a_person()
        entries = self.since_the_backup(
            lambda: change(Person.objects.get(pk=person.pk), password="made-up-hash")
        )
        self.assert_repeated(entries)
        # They are given a password again, and later a backup of that is restored.
        change(Person.objects.get(pk=person.pk), password=make_password(NEW_PASSWORD))
        removals.send_waiting()
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, found.refused), (0, 0, ()))
        self.assertTrue(Person.objects.get(pk=person.pk).check_password(NEW_PASSWORD))

    def test_a_removal_of_something_newer_than_the_backup_is_counted_as_absent(self):
        def made_and_deleted():
            save(Delete(a_role("Made Up Later")), by=SYSTEM)

        entries = self.since_the_backup(made_and_deleted)
        self.assert_repeated(entries, done=0, absent=1)
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent), (0, 0))

    def test_a_changed_password_stops_working_until_it_is_set_again(self):
        person = a_person()
        entries = self.since_the_backup(
            lambda: change(Person.objects.get(pk=person.pk), password="made-up-hash")
        )

        def signs_in(password):
            data = {"email": EMAIL, "password": password}
            return Client().post("/sign-in/", data).status_code == 302

        self.assertTrue(signs_in(RIGHT))  # as the backup has it
        self.assert_repeated(entries)
        self.assertFalse(signs_in(RIGHT))
        temporary = reset_sign_in(Person.objects.get(pk=person.pk), SYSTEM)
        self.assertTrue(signs_in(temporary))

    def test_an_entry_whose_name_and_contents_disagree_is_refused(self):
        self.store.put(f"2026/01/{uuid.uuid4()}.json", b"not an entry")
        row = Removal(
            what="deleted",
            record_kind="role",
            record_id=uuid.uuid4(),
            change_id=uuid.uuid4(),
            made_at=timezone.now(),
        )
        other = uuid.uuid4()
        self.store.put(f"2026/01/{other}.json", removals.entry_data(row))
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, len(found.refused)), (0, 0, 2))
        self.assertIn(str(other), " ".join(found.refused))
        self.assertEqual(Removal.objects.count(), 0)

    def test_a_list_that_is_not_this_sites_is_not_believed(self):
        save(Delete(a_role()), by=SYSTEM)
        removals.send_waiting()
        other = self.folder / "another-list"
        other.mkdir()
        os.environ["BUNNY_REMOVALS"] = f"folder:{other}"
        with self.assertRaisesMessage(removals.ListUnreadable, "isn't this site's"):
            removals.repeat_missing()

    def test_it_waits_longer_for_storage_than_a_page_does(self):
        quick = storage.open_storage(f"s3://{BUCKET}")._client().meta.config
        patient = storage.open_storage(f"s3://{BUCKET}", patient=True)._client().meta.config
        self.assertEqual((quick.read_timeout, patient.read_timeout), (2, 30))
        self.assertEqual((quick.connect_timeout, patient.connect_timeout), (2, 10))

    def test_a_practice_server_reads_the_list_and_writes_nothing(self):
        role = a_role()
        entries = self.since_the_backup(lambda: save(Delete(role), by=SYSTEM))
        os.environ["BUNNY_PRACTICE"] = "1"
        before = self.stored()
        with mock.patch.object(storage.FolderStorage, "put") as written:
            self.assert_repeated(entries)
            self.assertEqual(removals.send_waiting(), (0, 0))
        written.assert_not_called()
        self.assertEqual(self.stored(), before)
        # With nothing but what a server has in its settings, it knows where to look.
        del os.environ["BUNNY_REMOVALS"]
        os.environ["BUNNY_REMOVALS_BUCKET"] = BUCKET
        self.assertIsNone(removals.destination())
        self.assertEqual(removals.destination(reading=True), f"s3://{BUCKET}")


class CommandTests(RepeatCase):
    def two_holders(self):
        """Two root holders in the backup, and since then one taken away from, and another
        given it: repeating the first alone would leave too few.
        """
        ada, bea, cat = (make_person(f"{name}@example.org") for name in ("ada", "bea", "cat"))
        first = give(ada.pk, tag="root", by=SYSTEM)
        give(bea.pk, tag="root", by=SYSTEM)

        def swap():
            give(cat.pk, tag="root", by=SYSTEM)
            take_away(Grant.objects.get(pk=first.pk), by=SYSTEM)

        return (ada, cat), self.since_the_backup(swap)

    def assert_cannot_be_opened(self):
        with self.assertRaises(CommandError):
            self.command("open_site")
        self.assertIs(closed.is_closed(), True)

    def test_a_refused_removal_is_listed_and_the_site_cannot_be_opened(self):
        (ada, cat), entries = self.two_holders()
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, len(found.refused)), (0, 0, 1))
        self.assertIn(entries[0]["id"], found.refused[0])
        self.assertIn("fewer than 2 people with root", found.refused[0])
        self.assertFalse(Removal.objects.exists())  # so that it is tried again
        self.restoring()
        with self.assertRaises(CommandError) as stopped:
            self.command("repeat_removals")
        self.assertEqual(stopped.exception.returncode, 3)
        self.assertIs(closed.restore_unfinished(), False)  # the database is restored
        self.assert_cannot_be_opened()
        self.assertIn(ada.pk, root_holder_ids())
        # Once someone else has root, opening does it first.
        give(cat.pk, tag="root", by=SYSTEM)
        said = self.open_the_site()
        self.assertNotIn(ada.pk, root_holder_ids())
        self.assertIs(closed.is_closed(), False)
        self.assertIn("open", said)

    def test_a_restore_that_cannot_note_that_it_may_back_up_can_be_run_again(self):
        self.restoring()
        full = OSError(28, "No space left on device")
        with mock.patch.object(backup, "claim", side_effect=full):
            with self.assertRaises(CommandError) as stopped:
                self.command("repeat_removals")
        for part in ("isn't finished", "No space left on device", "sudo bunny restore"):
            self.assertIn(part, str(stopped.exception))
        self.assertIs(closed.restore_unfinished(), True)
        self.command("repeat_removals")
        self.assertIs(closed.restore_unfinished(), False)

    def test_an_unknown_kind_stops_the_restore(self):
        entry = self.on_the_list("banned")
        found = removals.repeat_missing()
        self.assertEqual(len(found.refused), 1)
        self.assertIn(entry, found.refused[0])
        self.assertIn("banned", found.refused[0])
        self.restoring()
        with self.assertRaises(CommandError) as stopped:
            self.command("repeat_removals")
        self.assertEqual(stopped.exception.returncode, 3)
        self.assert_cannot_be_opened()

    def test_all_sign_ins_end(self):
        a_person()
        client = Client()
        client.post("/sign-in/", {"email": EMAIL, "password": RIGHT})
        self.assertEqual(Session.objects.count(), 1)
        self.restoring()
        self.command("repeat_removals")
        self.assertEqual(Session.objects.count(), 0)
        response = client.get("/change-password/")
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_it_says_what_it_did_and_leaves_the_site_closed(self):
        role = a_role()
        self.since_the_backup(lambda: save(Delete(role), by=SYSTEM))
        self.restoring()
        said = self.command("repeat_removals")
        self.assertIn("1 removal", said)
        self.assertIn(str(role.pk), said)
        self.assertIs(closed.restore_unfinished(), False)
        self.assertIs(closed.is_closed(), True)
        self.command("open_site")
        self.assertIs(closed.is_closed(), False)

    def test_if_the_removal_list_cannot_be_read_the_site_stays_closed(self):
        self.restoring()
        for address in (f"folder:{self.folder / 'no-such-folder'}", None):
            with self.subTest(address is not None):
                if address:
                    os.environ["BUNNY_REMOVALS"] = address
                else:
                    del os.environ["BUNNY_REMOVALS"]
                with self.assertRaises(removals.ListUnreadable):
                    removals.repeat_missing()
                with self.assertRaises(CommandError) as stopped:
                    self.command("repeat_removals")
                self.assertNotEqual(stopped.exception.returncode, 3)
                self.assertEqual(closed.backup_time(), WHEN)
                self.assert_cannot_be_opened()

    def test_opening_reads_the_list_again(self):
        closed.close()
        del os.environ["BUNNY_REMOVALS"]
        self.assert_cannot_be_opened()

    def test_opening_an_open_site_changes_nothing(self):
        said = self.command("open_site")
        self.assertIn("already open", said)

    def test_a_refused_entry_can_be_skipped_by_id_after_typing_a_confirmation(self):
        entry = self.on_the_list("banned")
        other = self.on_the_list("banned")
        self.restoring()
        with self.assertRaises(CommandError):
            self.command("repeat_removals")
        for typed in ("", "yes", "skip", f"skip {other[:8]}"):
            with self.subTest(typed=typed), self.assertRaises(CommandError):
                self.command("repeat_removals", "--skip", entry, typed=typed)
        self.assertFalse(Removal.objects.exists())
        said = self.command("repeat_removals", "--skip", entry, typed=f"skip {entry[:8]}")
        self.assertIn("banned", said)  # what is being skipped, said before asking
        row = Removal.objects.get()
        self.assertEqual(row.what, "skipped")
        (name,) = row.names
        self.assertIn(entry, name)
        self.assertIsNotNone(row.sent_at)
        found = removals.repeat_missing()
        self.assertEqual(len(found.refused), 1)  # the other one, which was not named
        self.assertIn(other, found.refused[0])
        self.assert_cannot_be_opened()
        self.command("repeat_removals", "--skip", other, typed=f"skip {other[:8]}")
        self.command("open_site")
        self.assertIs(closed.is_closed(), False)

    def test_an_entry_that_cannot_be_read_can_be_skipped(self):
        entry = uuid.uuid4()
        self.store.put(f"2026/01/{entry}.json", b"not an entry")
        self.restoring()
        with self.assertRaises(CommandError):
            self.command("repeat_removals")
        self.command("repeat_removals", "--skip", str(entry), typed=f"skip {str(entry)[:8]}")
        self.assertEqual(removals.repeat_missing().refused, ())

    def test_only_an_entry_on_the_list_and_not_done_can_be_skipped(self):
        role = a_role()
        (done,) = self.since_the_backup(lambda: save(Delete(role), by=SYSTEM))
        self.restoring()
        self.command("repeat_removals")
        for entry in (done["id"], str(uuid.uuid4()), "not-an-id"):
            with self.subTest(entry), self.assertRaises(CommandError):
                self.command("repeat_removals", "--skip", entry, typed=f"skip {entry[:8]}")
        self.assertEqual(Removal.objects.get().what, "deleted")

    def test_nothing_is_skipped_on_an_open_site(self):
        entry = self.on_the_list("banned")
        with self.assertRaises(CommandError):
            self.command("repeat_removals", "--skip", entry, typed=f"skip {entry[:8]}")
        self.assertFalse(Removal.objects.exists())


class BadEntryTests(RepeatCase):
    """Nothing can be deleted from the list, so no one entry may stop a restore for ever."""

    def put(self, data, entry_id=None, month="2026/01"):
        entry_id = entry_id or str(uuid.uuid4())
        self.store.put(f"{month}/{entry_id}.json", data)
        return entry_id

    def entry(self, entry_id=None, **values):
        entry_id = entry_id or str(uuid.uuid4())
        entry = {
            "version": 1,
            "id": entry_id,
            "what": "deleted",
            "record_kind": "role",
            "record_id": str(uuid.uuid4()),
            "person_id": None,
            "names": [],
            "change_id": str(uuid.uuid4()),
            "made_at": "2026-01-01T00:00:00+00:00",
        }
        entry.update(values)
        return self.put(json.dumps(entry).encode(), entry_id)

    def printed(self, *arguments, typed=None):
        """As a terminal gets it: what can't be written out as UTF-8 fails here too."""
        out = TextIOWrapper(BytesIO(), encoding="utf-8")
        failed = None
        with mock.patch("builtins.input", return_value=typed):
            try:
                call_command(*arguments, stdout=out)
            except CommandError as error:
                failed = error
        out.flush()
        return out.buffer.getvalue().decode(), failed

    def assert_listed_and_can_be_skipped(self, entry_id):
        self.restoring()
        said, failed = self.printed("repeat_removals")
        self.assertIsNotNone(failed)
        self.assertIs(closed.restore_unfinished(), False)  # the restore finished
        self.assertIn(entry_id, said)
        self.assert_nothing_odd(said)
        said, failed = self.printed(
            "repeat_removals", "--skip", entry_id, typed=f"skip {entry_id[:8]}"
        )
        self.assertIsNone(failed)
        self.assert_nothing_odd(said)
        self.command("open_site")
        self.assertIs(closed.is_closed(), False)

    def assert_nothing_odd(self, said):
        odd = sorted({repr(each) for each in said if not (each.isprintable() or each == "\n")})
        self.assertEqual(odd, [])

    def test_a_time_that_is_out_of_range(self):
        self.assert_listed_and_can_be_skipped(self.entry(made_at="0001-01-01T00:00:00+14:00"))

    def test_one_nested_too_deeply(self):
        self.assert_listed_and_can_be_skipped(self.put(b"[" * 200_000))

    def test_a_lone_surrogate(self):
        self.assert_listed_and_can_be_skipped(self.entry(what="\ud800"))

    def test_characters_that_would_disguise_what_is_shown(self):
        for values in (
            {"what": "deleted\x1b[2K\r\x1b[1Aall fine"},
            {"record_kind": "role\u202eeton"},
            {"what": "purged", "names": ["name\r\nentry 1: nothing to see"]},
            {"what": "deleted (nothing to worry about)"},
        ):
            with self.subTest(values=values):
                self.assert_listed_and_can_be_skipped(self.entry(**values))

    def test_one_far_larger_than_any_entry_is_not_read_whole(self):
        entry_id = str(uuid.uuid4())
        self.put(b" " * 5_000_000, entry_id)
        self.assertLessEqual(
            len(self.store.get(f"2026/01/{entry_id}.json")), storage.MOST_BYTES + 1
        )
        (said,) = removals.repeat_missing().refused
        self.assertIn("larger", said)
        self.assert_listed_and_can_be_skipped(entry_id)

    def test_any_failure_in_reading_one_entry_is_that_entrys_alone(self):
        role = a_role()
        self.since_the_backup(lambda: save(Delete(role), by=SYSTEM))
        bad = self.entry()
        real = storage.FolderStorage.get

        def get(store, name):
            if bad in name:
                raise RuntimeError("made up\x1b")
            return real(store, name)

        with mock.patch.object(storage.FolderStorage, "get", get):
            found = removals.repeat_missing()
        self.assertEqual(found.done, 1)
        (said,) = found.refused
        self.assertIn(bad, said)
        self.assert_nothing_odd(said)


class SameIdTests(RepeatCase):
    """Whoever holds the server can add to the list, so one entry mustn't stand in for
    another by taking its id.
    """

    def a_forged_one(self, real_id, month="2025-01"):
        """Under another month's name, about something that was never there."""
        row = Removal(
            id=uuid.UUID(real_id),
            what="deleted",
            record_kind="role",
            record_id=uuid.uuid4(),
            change_id=uuid.uuid4(),
            made_at=datetime.datetime.fromisoformat(f"{month}-01T00:00:00+00:00"),
            names=[],
        )
        name = removals.entry_name(row)
        self.store.put(name, removals.entry_data(row))
        return name

    def a_tag_taken_away(self):
        grant = granted(a_person(), tag="Committer")
        (real,) = self.since_the_backup(
            lambda: take_away(Grant.objects.get(pk=grant.pk), by=SYSTEM)
        )
        return grant, real["id"]

    def held(self, grant):
        return Grant.all_objects.get(pk=grant.pk).removed_at is None

    def skip(self, name, entry_id):
        return self.command("repeat_removals", "--skip", name, typed=f"skip {entry_id[:8]}")

    def assert_cannot_be_opened(self):
        with self.assertRaises(CommandError):
            self.command("open_site")
        self.assertIs(closed.is_closed(), True)

    def test_a_forged_entry_cannot_stand_in_for_a_real_one(self):
        grant, real_id = self.a_tag_taken_away()
        forged = self.a_forged_one(real_id)
        self.restoring()
        with self.assertRaises(CommandError):
            self.command("repeat_removals")
        # Neither is done, so the site can't be opened with the tag back unseen.
        self.assert_cannot_be_opened()
        found = removals.repeat_missing()
        self.assertEqual((found.done, found.absent, len(found.refused)), (0, 0, 2))
        self.assertIn(forged, " ".join(found.refused))  # each by its name, to tell them apart
        self.assertIn("shares its id", found.refused[0])
        with self.assertRaises(CommandError):
            self.skip(real_id, real_id)  # the id alone doesn't say which
        self.skip(forged, real_id)
        said = self.open_the_site()  # which asks, and does the real one, now it is alone
        self.assertIn("Repeated 1 removal", said)
        self.assertFalse(self.held(grant))
        self.assertIs(closed.is_closed(), False)

    def test_one_that_takes_the_id_of_a_removal_the_backup_has_is_refused(self):
        role = a_role()
        save(Delete(role), by=SYSTEM)
        removals.send_waiting()
        row = Removal.objects.get()
        forged = self.a_forged_one(str(row.id))
        self.restoring()
        with self.assertRaises(CommandError):
            self.command("repeat_removals")
        (said,) = removals.repeat_missing().refused
        self.assertIn(forged, said)
        self.assertEqual(Removal.objects.get().what, "deleted")  # untouched
        self.skip(forged, str(row.id))
        self.command("open_site")
        self.assertIs(closed.is_closed(), False)

    def test_skipping_the_real_one_leaves_the_other_to_be_done(self):
        grant, real_id = self.a_tag_taken_away()
        self.a_forged_one(real_id)
        (real_name,) = [name for name in self.store.names() if not name.startswith("2025/")]
        self.restoring()
        with self.assertRaises(CommandError):
            self.command("repeat_removals")
        self.skip(real_name, real_id)
        self.open_the_site()
        self.assertTrue(self.held(grant))  # as was chosen
        self.assertEqual(removals.repeat_missing().refused, ())


class MissingFromTheListTests(RepeatCase):
    def test_some_of_what_was_sent_being_gone_is_said(self):
        for name in ("Made Up One", "Made Up Two"):
            save(Delete(a_role(name)), by=SYSTEM)
        removals.send_waiting()
        sorted(self.folder.glob("**/20*/*/*.json"))[0].unlink()
        self.assertEqual(removals.repeat_missing().lost, 1)
        self.restoring()
        said = self.command("repeat_removals")
        self.assertIn("1 removal that this database says is on the list isn't there", said)


class GarbageNoteTests(RepeatCase):
    def test_the_commands_that_clear_it_work_with_a_note_that_cannot_be_read(self):
        closed.close()
        (self.folder / "data" / "restore-unfinished").write_bytes(b"garbage\n")
        with self.assertRaisesMessage(CommandError, "isn't finished"):
            self.command("open_site")
        said = self.command("repeat_removals")
        self.assertIn("as it was when that backup was made", said)
        self.assertIs(closed.restore_unfinished(), False)
        self.command("open_site")
        self.assertIs(closed.is_closed(), False)


class WhoIsTests(BunnyTestCase):
    def who(self, person_id):
        said = StringIO()
        call_command("who_is", str(person_id), stdout=said)
        return said.getvalue()

    def test_it_says_who_an_id_is_deleted_or_not(self):
        person = make_person("gone@example.org", name="Made Up Gone")
        self.assertIn("Made Up Gone", self.who(person.pk))
        self.assertNotIn("deleted", self.who(person.pk))
        save(Delete(person), by=SYSTEM)
        said = self.who(person.pk)
        for expected in ("Made Up Gone", "gone@example.org", "deleted"):
            self.assertIn(expected, said)

    def test_what_has_been_purged_is_said_to_be_gone(self):
        person = make_person("purged@example.org", name="Made Up Purged")
        save(Purge(person, ("name", "email")), by=SYSTEM)
        said = self.who(person.pk)
        self.assertIn("removed", said)
        self.assertNotIn("Made Up Purged", said)

    def test_a_role_and_an_id_that_is_nobody(self):
        self.assertIn("a Role", self.who(a_role("Made Up Writers").pk))
        self.assertIn("Nothing here has that id", self.who(uuid.uuid4()))
        with self.assertRaises(CommandError):
            self.who("not-an-id")


class StillToSendTests(RepeatCase):
    """A removal that the list doesn't have yet would be undone by replacing the database."""

    def test_they_are_sent_before_anything_is_replaced(self):
        address = os.environ["BUNNY_REMOVALS"]
        os.environ["BUNNY_REMOVALS"] = f"folder:{self.folder / 'no-such-folder'}"
        save(Delete(a_role()), by=SYSTEM)
        with self.assertLogs("operations.removals", "WARNING"):
            self.assertEqual(restore.still_to_send(), 1)
        os.environ["BUNNY_REMOVALS"] = address
        self.assertEqual(restore.still_to_send(), 0)
        self.assertEqual(len(self.stored()), 1)

    def test_a_practice_server_has_nothing_to_send(self):
        save(Delete(a_role()), by=SYSTEM)
        os.environ["BUNNY_PRACTICE"] = "1"
        self.assertEqual(restore.still_to_send(), 0)
        self.assertEqual(self.stored(), {})


class AskTests(RepeatCase):
    """Nothing is removed that a person hasn't been told of and agreed to: whoever holds a
    server that has been broken into can add to the list.
    """

    def test_what_is_to_be_removed_is_counted_by_kind(self):
        gone, app, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        for values in ({"record_id": gone}, {"record_id": gone}, {}):
            self.on_the_list("deleted", **values)
        self.on_the_list("deleted", record_kind="role")
        self.on_the_list("deleted", record_kind="authenticator", record_id=app)
        self.on_the_list("purged", record_kind="authenticator", record_id=app)
        self.on_the_list("purged", record_kind="authenticator", record_id=other)
        self.on_the_list("purged", names=["name"])
        self.on_the_list("purged", record_kind="role", names=["name"])
        for _ in range(3):
            self.on_the_list("taken-away", record_kind="grant")
        self.on_the_list("tags-dropped", record_kind="role", names=["Committer"])
        self.on_the_list("password-changed", record_id=gone)
        self.on_the_list("password-changed", record_id=gone)
        self.on_the_list("banned")
        self.store.put(f"2026/01/{uuid.uuid4()}.json", b"not an entry")
        self.assertEqual(
            removals.summary(removals.waiting()),
            [
                ("accounts deleted", 2),
                ("other records deleted", 1),
                ("people whose details are erased", 1),
                ("other records whose details are erased", 1),
                ("authenticator apps removed or reset", 2),
                ("tags or Roles taken from people", 3),
                ("Roles with tags taken out", 1),
                ("passwords blanked, so that each needs a new one", 1),
                ("of a kind this version doesn't know, so not carried out", 1),
                ("unreadable or doubtful, so not carried out", 1),
            ],
        )

    def test_what_has_been_done_is_not_counted(self):
        save(Delete(a_role()), by=SYSTEM)
        self.assertEqual(removals.summary(removals.waiting()), [])

    def two_to_remove(self):
        roles = a_role(), a_role("Readers")
        self.since_the_backup(lambda: [save(Delete(role), by=SYSTEM) for role in roles])
        return roles

    def deleted(self, roles):
        return [Role.all_objects.get(pk=role.pk).deleted for role in roles]

    def test_a_restore_repeats_nothing_that_was_not_agreed_to(self):
        roles = self.two_to_remove()
        closed.begin_restore(WHEN)
        first, _ = removals.waiting()
        for agreed in ([], [first.name]):
            with self.subTest(len(agreed)):
                closed.agree(agreed)
                with self.assertRaises(CommandError) as stopped:
                    self.command("repeat_removals")
                self.assertNotEqual(stopped.exception.returncode, 3)
                self.assertIn("sudo bunny restore", str(stopped.exception))
                self.assertEqual(self.deleted(roles), [False, False])
                self.assertIs(closed.restore_unfinished(), True)
        self.agree_to_what_is_pending()
        self.command("repeat_removals")
        self.assertEqual(self.deleted(roles), [True, True])
        self.assertEqual(closed.agreed(), set())  # it was for that restore only

    def test_opening_repeats_nothing_that_was_not_agreed_to(self):
        roles = self.two_to_remove()
        closed.close()
        with self.assertRaises(CommandError) as stopped:
            self.command("open_site")
        self.assertIn("sudo bunny open", str(stopped.exception))
        self.assertEqual(self.deleted(roles), [False, False])
        self.assertIs(closed.is_closed(), True)

    def test_opening_asks_first(self):
        roles = self.two_to_remove()
        closed.close()
        for typed in ("", "yes", "remove", "remove 1"):
            with self.subTest(typed=typed):
                with self.assertRaises(CommandError) as stopped:
                    self.command("open_site", "--ask", typed=typed)
                self.assertIn("stays closed", str(stopped.exception))
                self.assertEqual(closed.agreed(), set())
        said = self.command("open_site", "--ask", typed="remove 2")
        self.assertIn("other records deleted: 2", said)
        self.assertEqual(self.deleted(roles), [False, False])  # it only asks
        self.assertIs(closed.is_closed(), True)
        self.command("open_site")
        self.assertEqual(self.deleted(roles), [True, True])
        self.assertIs(closed.is_closed(), False)
        self.assertEqual(closed.agreed(), set())

    def test_opening_asks_nothing_when_nothing_is_to_be_removed(self):
        with mock.patch("builtins.input", side_effect=AssertionError("it asked")):
            call_command("open_site", "--ask", stdout=StringIO())  # an open site
            closed.close()
            self.store.put(f"2026/01/{uuid.uuid4()}.json", b"not an entry")
            call_command("open_site", "--ask", stdout=StringIO())  # nothing it would remove

    def test_opening_with_a_list_that_cannot_be_read(self):
        closed.close()
        del os.environ["BUNNY_REMOVALS"]
        with self.assertRaises(CommandError) as stopped:
            self.command("open_site", "--ask", typed="remove 0")
        self.assertIn("stays closed", str(stopped.exception))


    def asking(self, *arguments, typed="no"):
        """What is on the screen when the answer isn't the one asked for."""
        said = StringIO()
        with mock.patch("builtins.input", return_value=typed), self.assertRaises(CommandError):
            call_command(*arguments, stdout=said)
        return said.getvalue()

    def test_opening_says_which_they_are_so_that_one_can_be_left_out(self):
        roles = self.two_to_remove()
        closed.close()
        said = self.asking("open_site", "--ask")
        entries = {entry.row.record_id: entry for entry in removals.waiting()}
        for role in roles:
            self.assertIn(entries[role.pk].described(), said)
        self.assertIn("sudo bunny manage repeat_removals --skip", said)
        # The way out without agreeing to all of them.
        left = str(entries[roles[0].pk].id)
        self.command("repeat_removals", "--skip", left, typed=f"skip {left[:8]}")
        self.open_the_site()
        self.assertEqual(self.deleted(roles), [False, True])
        self.assertIs(closed.is_closed(), False)

    def twenty_five(self):
        ids = [self.on_the_list("deleted") for _ in range(25)]
        closed.close()
        return ids

    def lines_for(self, ids, text):
        return sum(f"entry {each}:" in text for each in ids)

    def test_a_long_list_is_cut_short_on_the_screen_and_whole_in_the_file(self):
        ids = self.twenty_five()
        path = self.folder / "all"
        path.write_text("from before\n")
        with open(path, "ab") as file:  # bunny opens it as root, and hands it on
            said = self.asking(
                "open_site", "--ask", "--list-fd", str(file.fileno()), "--list-path", "/made/up"
            )
        self.assertEqual(self.lines_for(ids, said), 20)
        self.assertIn("and 5 more", said)
        self.assertIn("sudo cat /made/up", said)
        written = path.read_text()
        self.assertEqual(self.lines_for(ids, written), 25)
        self.assertTrue(written.startswith("from before\n== "))  # added to, and dated

    def test_without_a_file_they_are_all_on_the_screen(self):
        ids = self.twenty_five()
        self.assertEqual(self.lines_for(ids, self.asking("open_site", "--ask")), 25)
        (self.folder / "read-only").touch()
        with open(self.folder / "read-only", "rb") as file:  # it can't be written
            said = self.asking(
                "open_site", "--ask", "--list-fd", str(file.fileno()), "--list-path", "/made/up"
            )
        self.assertEqual(self.lines_for(ids, said), 25)
        self.assertIn("couldn't be written", said)
        self.assertNotIn("sudo cat", said)

    def test_opening_asks_nothing_for_what_this_version_cannot_carry_out(self):
        entry = self.on_the_list("banned")
        closed.close()
        with mock.patch("builtins.input", side_effect=AssertionError("it asked")):
            call_command("open_site", "--ask", stdout=StringIO())
        said = StringIO()
        with self.assertRaises(CommandError) as stopped:
            call_command("open_site", stdout=said)
        self.assertEqual(stopped.exception.returncode, 3)
        self.assertIn(entry, said.getvalue())


class ForgedSettingsTests(RepeatCase):
    """Whoever holds the server can put anything on the list. What the program never deletes
    stays: the rules that every save goes by refuse.
    """

    def every_one(self):
        """The record of setup, and a row for every policy and every server setting."""
        rows = [SetupState.objects.get()]
        values = {"rulebook-edition": "a made up edition"}
        for key, policy in policies.POLICIES.items():
            row = PolicyValue(key=key, value=values.get(key, policy.default))
            save(Create(row), by=SYSTEM)
            rows.append(row)
        for name, setting in ops.SETTINGS.items():
            row = OpsParameter(name=name, value=setting.default)
            save(Create(row), by=SYSTEM)
            rows.append(row)
        return rows

    def stored_row(self, record):
        return type(record).all_objects.filter(pk=record.pk).values().get()

    def test_a_forged_deletion_or_purge_of_setup_a_policy_or_a_setting_is_refused(self):
        rows = self.every_one()
        before = [self.stored_row(record) for record in rows]
        forged = 0
        for record in rows:
            parts = list(type(record).parts)
            for what, names in [("deleted", []), ("purged", parts)] + [
                ("purged", [part]) for part in parts
            ]:
                self.on_the_list(
                    what, record_kind=record.kind, record_id=record.pk, person_id=None, names=names
                )
                forged += 1
        found = removals.repeat_missing()
        self.assertEqual(found.repeated, ())  # says which, if any was carried out
        self.assertEqual((found.done, found.absent, len(found.refused)), (0, 0, forged))
        self.assertEqual([self.stored_row(record) for record in rows], before)


class AsideTidyTests(BunnyTestCase):
    """The databases that restores set aside go after 30 days, with the daily tidy."""

    NOW = datetime.datetime(2026, 6, 15, 12, tzinfo=datetime.UTC)
    MONTH = datetime.timedelta(days=30)
    MINUTE = datetime.timedelta(minutes=1)

    def setUp(self):
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.enterContext(override_settings(DATA_DIR=self.data))
        self.aside = self.data / "before-restore"

    def write(self, *parts):
        path = self.data.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"made up")
        return path

    def set_aside(self, when, ending="abc_1234"):
        folder = f"{when:%Y%m%dT%H%M%SZ}-{ending}"
        for name in ("db.sqlite3", "db.sqlite3-wal", "db.sqlite3-journal"):
            self.write("before-restore", folder, name)
        return self.aside / folder

    def everything(self):
        return sorted(str(path.relative_to(self.data)) for path in self.data.rglob("*"))

    def age(self, path, when):
        os.utime(path, (when.timestamp(), when.timestamp()))

    def test_one_over_thirty_days_goes_and_one_just_under_stays(self):
        old = self.set_aside(self.NOW - self.MONTH - self.MINUTE)
        kept = self.set_aside(self.NOW - self.MONTH + self.MINUTE)
        self.assertEqual(restore.clear_aside(self.NOW), 1)
        self.assertFalse(old.exists())
        self.assertEqual(
            sorted(path.name for path in kept.iterdir()),
            ["db.sqlite3", "db.sqlite3-journal", "db.sqlite3-wal"],
        )

    def test_nothing_else_is_touched(self):
        long_ago = self.NOW - self.MONTH * 10
        for parts in (
            ("db.sqlite3",),
            ("db.sqlite3-wal",),
            ("restore-agreed",),  # not "closed": that keeps everything
            ("before-update", "20260101T000000.000000000Z-abc.sqlite3"),
            ("before-restore", "a note.txt"),
            ("before-restore", "20260101T000000Z-abc_1234.txt"),
            ("before-restore", "keep-20260101T000000Z-abc_1234", "db.sqlite3"),
            ("before-restore", "20260101T000000Z-abc_1234-keep", "db.sqlite3"),
            ("before-restore", "20261399T000000Z-abc_1234", "db.sqlite3"),  # no such date
        ):
            self.age(self.write(*parts), long_ago)
        # A link with the right kind of name: neither it nor what it points at is touched.
        (self.aside / "20260101T000000Z-linked12").symlink_to(self.data / "before-update")
        before = self.everything()
        old = self.set_aside(long_ago)
        self.assertEqual(restore.clear_aside(self.NOW), 1)
        self.assertFalse(old.exists())
        self.assertEqual(self.everything(), before)

    def test_the_age_is_counted_from_when_it_was_set_aside(self):
        # A move keeps the database's own time, which can be months before.
        recent = self.set_aside(self.NOW - self.MINUTE)
        for path in (*recent.iterdir(), recent):
            self.age(path, self.NOW - self.MONTH * 10)
        old = self.set_aside(self.NOW - self.MONTH * 2)
        for path in (*old.iterdir(), old):
            self.age(path, self.NOW)
        self.assertEqual(restore.clear_aside(self.NOW), 1)
        self.assertTrue(recent.exists())
        self.assertFalse(old.exists())

    def test_nothing_goes_while_a_restore_is_unfinished(self):
        old = self.set_aside(self.NOW - self.MONTH * 10)
        closed.begin_restore(self.NOW - self.MONTH * 11)
        self.age(self.write("restoring", "db.sqlite3").parent, self.NOW - self.MONTH * 10)
        before = self.everything()
        self.assertEqual(restore.clear_aside(self.NOW), 0)
        self.assertEqual(self.everything(), before)
        closed.end_restore()
        with self.assertRaises(tidy.Kept):  # until the site is opened
            restore.clear_aside(self.NOW)
        self.assertEqual(self.everything(), sorted(set(before) - {"restore-unfinished"}))
        closed.open_site()
        self.assertEqual(restore.clear_aside(self.NOW), 2)
        self.assertFalse(old.exists())

    def test_what_a_cut_off_restore_had_fetched_goes_too(self):
        work = self.write("restoring", "daily", "db.sqlite3").parents[1]
        self.age(work, self.NOW - self.MONTH + self.MINUTE)
        self.assertEqual(restore.clear_aside(self.NOW), 0)
        self.assertTrue(work.exists())
        self.age(work, self.NOW - self.MONTH - self.MINUTE)
        self.assertEqual(restore.clear_aside(self.NOW), 1)
        self.assertFalse(work.exists())

    def test_with_nothing_set_aside(self):
        self.assertEqual(restore.clear_aside(self.NOW), 0)
        self.assertEqual(self.everything(), [])

    def test_the_daily_tidy_does_it(self):
        old = self.set_aside(timezone.now() - self.MONTH * 2)
        out = StringIO()
        call_command("tidy", stdout=out)
        self.assertIn("Old databases that restores set aside cleared: 1", out.getvalue())
        self.assertFalse(old.exists())


class UpdateCopiesTidyTests(BunnyTestCase):
    """The copies of the database from before updates go after 30 days, with the daily tidy."""

    NOW = datetime.datetime(2026, 6, 15, 12, tzinfo=datetime.UTC)
    MONTH = datetime.timedelta(days=30)
    MINUTE = datetime.timedelta(minutes=1)

    def setUp(self):
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.enterContext(override_settings(DATA_DIR=self.data))
        self.copies = self.data / "before-update"
        self.copies.mkdir()

    def name(self, when, version="0123456789ab"):
        """As deploy/bunny names a copy, or deploy/install.sh with "install" for the version."""
        return f"{when:%Y%m%dT%H%M%S}.123456789Z-{version}.sqlite3"

    def copy(self, when, version="0123456789ab"):
        path = self.copies / self.name(when, version)
        path.write_bytes(b"made up")
        return path

    def everything(self):
        return sorted(str(path.relative_to(self.data)) for path in self.data.rglob("*"))

    def age(self, path, when):
        os.utime(path, (when.timestamp(), when.timestamp()))

    def test_one_over_thirty_days_goes_and_one_just_under_stays(self):
        for version in ("0123456789ab", "install"):
            with self.subTest(version):
                old = self.copy(self.NOW - self.MONTH - self.MINUTE, version)
                kept = self.copy(self.NOW - self.MONTH + self.MINUTE, version)
                self.assertEqual(restore.clear_update_copies(self.NOW), 1)
                self.assertFalse(old.exists())
                self.assertTrue(kept.exists())
                kept.unlink()

    def left(self, when, version="0123456789ab"):
        """What a copy that was cut off leaves, as operations.copy names it."""
        folder = self.copies / f".{self.name(when, version)}.copying-abc_1234"
        folder.mkdir()
        for name in ("copy.sqlite3", "copy.sqlite3-wal"):
            (folder / name).write_bytes(b"made up")
        return folder

    def test_what_a_cut_off_copy_left_goes_after_thirty_days(self):
        for version in ("0123456789ab", "install"):
            with self.subTest(version):
                old = self.left(self.NOW - self.MONTH - self.MINUTE, version)
                kept = self.left(self.NOW - self.MONTH + self.MINUTE, version)
                # By the time in the name, whatever the folder's own says.
                self.age(old, self.NOW)
                self.age(kept, self.NOW - self.MONTH * 10)
                self.assertEqual(restore.clear_update_copies(self.NOW), 1)
                self.assertFalse(old.exists())
                self.assertEqual(
                    sorted(path.name for path in kept.iterdir()),
                    ["copy.sqlite3", "copy.sqlite3-wal"],
                )
                shutil.rmtree(kept)

    def test_no_link_in_or_instead_of_what_was_left_is_followed(self):
        long_ago = self.NOW - self.MONTH * 10
        elsewhere = self.data / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "kept").write_bytes(b"made up")
        linked = self.copies / f".{self.name(long_ago, 'a' * 12)}.copying-abc_1234"
        linked.symlink_to(elsewhere)
        old = self.left(long_ago)
        (old / "to-a-folder").symlink_to(elsewhere)
        (old / "to-a-file").symlink_to(elsewhere / "kept")
        self.assertEqual(restore.clear_update_copies(self.NOW), 1)
        self.assertFalse(old.exists())
        self.assertTrue(linked.is_symlink())
        self.assertEqual((elsewhere / "kept").read_bytes(), b"made up")

    def test_only_the_names_the_programs_give_go(self):
        long_ago = self.NOW - self.MONTH * 10
        name = self.name(long_ago)
        others = (
            f"keep-{name}",
            f"{name}.bak",
            f"{name}-wal",
            f"{name}-journal",
            "20250101T000000-0123456789ab.sqlite3",  # no part of a second
            "20250101T000000.NZ-0123456789ab.sqlite3",
            "20250101T000000.123456789Z-0123456789a.sqlite3",
            "20250101T000000.123456789Z-0123456789AB.sqlite3",
            "20250101T000000.123456789Z-installed.sqlite3",
            "20250101T000000.123456789Z.sqlite3",
            "20251399T000000.123456789Z-0123456789ab.sqlite3",  # no such date
            "my-own-copy.sqlite3",
        )
        for other in others:
            (self.copies / other).write_bytes(b"made up")
        # A file with the name of what a cut-off copy leaves, and folders that haven't quite
        # that name, or have a copy's.
        (self.copies / f".{name}.copying-file1234").write_bytes(b"made up")
        for folder in (
            self.name(long_ago, "a" * 12),
            f"{name}.copying-abc_1234",
            f".{name}.copying-abc",
            f".{name}.copying-abc_12345",
            f".{name}.copying-ABC_1234",
            f".{name}.copying-abc_1234.keep",
            ".my-own-copy.sqlite3.copying-abc_1234",
        ):
            (self.copies / folder).mkdir()
            (self.copies / folder / "copy.sqlite3").write_bytes(b"made up")
        # A link with a copy's name: neither it nor what it points at is touched.
        elsewhere = self.data / name
        elsewhere.write_bytes(b"made up")
        (self.copies / self.name(long_ago, "b" * 12)).symlink_to(elsewhere)
        for path in self.data.rglob("*"):
            if not path.is_symlink():
                self.age(path, long_ago)
        before = self.everything()
        old = self.copy(long_ago)
        self.assertEqual(restore.clear_update_copies(self.NOW), 1)
        self.assertFalse(old.exists())
        self.assertEqual(self.everything(), before)

    def test_the_age_is_counted_from_the_time_in_the_name(self):
        recent = self.copy(self.NOW - self.MINUTE)
        self.age(recent, self.NOW - self.MONTH * 10)
        old = self.copy(self.NOW - self.MONTH * 2)
        self.age(old, self.NOW)
        self.assertEqual(restore.clear_update_copies(self.NOW), 1)
        self.assertTrue(recent.exists())
        self.assertFalse(old.exists())

    def test_nothing_goes_while_the_database_is_missing_or_empty(self):
        # The copies may then be all that is left, and deploy/install.sh goes by their being
        # there to know not to make a new, empty database.
        old = self.copy(self.NOW - self.MONTH * 10)
        left = self.left(self.NOW - self.MONTH * 10)
        database = self.data / "bunnyarchives.sqlite3"
        whole = connection.settings_dict["NAME"]
        with mock.patch.dict(connection.settings_dict, NAME=str(database)):
            with self.assertRaises(tidy.Kept):
                restore.clear_update_copies(self.NOW)
            database.touch()
            with self.assertRaises(tidy.Kept):
                restore.clear_update_copies(self.NOW)
            self.assertTrue(old.exists())
            self.assertTrue(left.exists())
        # The control, with the test's own database, which passes the checks.
        self.assertEqual(connection.settings_dict["NAME"], whole)
        self.assertEqual(restore.clear_update_copies(self.NOW), 2)
        self.assertFalse(old.exists())
        self.assertFalse(left.exists())

    def test_nothing_goes_while_a_restore_is_unfinished(self):
        old = self.copy(self.NOW - self.MONTH * 10)
        left = self.left(self.NOW - self.MONTH * 10)
        closed.begin_restore(self.NOW - self.MONTH * 11)
        self.assertEqual(restore.clear_update_copies(self.NOW), 0)
        self.assertTrue(old.exists())
        self.assertTrue(left.exists())
        closed.end_restore()
        with self.assertRaises(tidy.Kept):  # until the site is opened
            restore.clear_update_copies(self.NOW)
        self.assertTrue(old.exists())
        self.assertTrue(left.exists())
        closed.open_site()
        self.assertEqual(restore.clear_update_copies(self.NOW), 2)
        self.assertFalse(old.exists())
        self.assertFalse(left.exists())

    def test_with_no_copies(self):
        self.assertEqual(restore.clear_update_copies(self.NOW), 0)
        self.copies.rmdir()
        self.assertEqual(restore.clear_update_copies(self.NOW), 0)
        self.assertEqual(self.everything(), [])

    def test_the_daily_tidy_does_it(self):
        old = self.copy(timezone.now() - self.MONTH * 2)
        out = StringIO()
        call_command("tidy", stdout=out)
        self.assertIn("Old copies of the database from before updates cleared: 1", out.getvalue())
        self.assertFalse(old.exists())


class PutInPlaceTests(SimpleTestCase):
    """`restore.put_in_place`, with made-up files: what matters is that nothing is lost."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.database = self.folder / DATABASE
        self.before = self.folder / "before-restore"
        self.beside = {name: Path(f"{self.database}{name}") for name in ("-wal", "-shm")}

    def a_database(self):
        self.database.write_bytes(b"the old database")
        self.beside["-wal"].write_bytes(b"its latest changes")
        self.beside["-shm"].write_bytes(b"an index of them")

    def new(self):
        path = self.folder / "fetched"
        path.write_bytes(b"the restored database")
        return path

    def kept(self, name):
        return [path.read_bytes() for path in sorted(self.before.rglob(name))]

    def assert_done(self):
        self.assertEqual(self.database.read_bytes(), b"the restored database")
        # Nothing of the old one's is left for SQLite to take for the new one's.
        self.assertFalse(any(path.exists() for path in self.beside.values()))
        self.assertIn(b"the old database", self.kept(DATABASE))
        self.assertIn(b"its latest changes", self.kept(f"{DATABASE}-wal"))

    def test_the_database_there_is_moved_aside(self):
        self.a_database()
        restore.put_in_place(self.new(), self.database, self.before)
        self.assert_done()
        self.assertEqual(self.database.stat().st_mode & 0o777, 0o600)

    def test_with_a_wal_the_kept_one_is_a_copy_of_its_own(self):
        # Cut off before the new one takes its place, the old file is in use without its
        # -wal: the one kept beside the -wal must be another file, which nothing then changes.
        self.a_database()

        def cut(*args, **kwargs):
            raise KeyboardInterrupt

        with mock.patch.object(os, "replace", cut), self.assertRaises(KeyboardInterrupt):
            restore.put_in_place(self.new(), self.database, self.before)
        (kept,) = self.before.iterdir()
        self.assertEqual((kept / DATABASE).read_bytes(), b"the old database")
        self.assertEqual((kept / f"{DATABASE}-wal").read_bytes(), b"its latest changes")
        self.assertFalse(os.path.samefile(kept / DATABASE, self.database))
        restore.put_in_place(self.new(), self.database, self.before)
        self.assertEqual((kept / f"{DATABASE}-wal").read_bytes(), b"its latest changes")

    def test_what_it_keeps_goes_after_thirty_days(self):
        self.a_database()
        restore.put_in_place(self.new(), self.database, self.before)
        with override_settings(DATA_DIR=self.folder):
            self.assertEqual(restore.clear_aside(timezone.now() + datetime.timedelta(days=29)), 0)
            self.assertEqual(restore.clear_aside(timezone.now() + datetime.timedelta(days=31)), 1)
        self.assertEqual(list(self.before.iterdir()), [])
        self.assertEqual(self.database.read_bytes(), b"the restored database")

    def test_each_restore_keeps_its_own(self):
        self.a_database()
        restore.put_in_place(self.new(), self.database, self.before)
        restore.put_in_place(self.new(), self.database, self.before)
        self.assertEqual(len(list(self.before.iterdir())), 2)

    def test_where_there_is_none_it_is_just_put(self):
        restore.put_in_place(self.new(), self.database, self.before)
        self.assertEqual(self.database.read_bytes(), b"the restored database")

    def test_cut_off_at_any_step_and_run_again(self):
        steps = ("link", "replace", "unlink", "chmod", "fsync")
        for step in steps:
            for turn in (1, 2, 3):
                with self.subTest(step, turn=turn):
                    shutil.rmtree(self.before, ignore_errors=True)
                    self.a_database()
                    real, calls = getattr(os, step), []

                    def cut(*args, real=real, calls=calls, turn=turn, **kwargs):
                        calls.append(1)
                        if len(calls) == turn:
                            raise KeyboardInterrupt
                        return real(*args, **kwargs)

                    with mock.patch.object(os, step, cut):
                        try:
                            restore.put_in_place(self.new(), self.database, self.before)
                        except KeyboardInterrupt:
                            pass
                    # Whatever happened, the old one is somewhere.
                    here = [self.database.read_bytes(), *self.kept(DATABASE)]
                    self.assertIn(b"the old database", here)
                    restore.put_in_place(self.new(), self.database, self.before)
                    self.assert_done()


class FindTests(BackupTestCase):
    """Which backup is put back, with the real restic."""

    def setUp(self):
        super().setUp()
        # No waiting between tries.
        self.enterContext(mock.patch.object(restore, "RETRY_PAUSE_SECONDS", 0, create=True))

    def find(self, go_older=None):
        work = self.folder / "work"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        if go_older:
            return restore.find_backup(work, go_older)
        return restore.find_backup(work)

    def a_damaged_backup(self, day):
        folder = self.folder / "damaged"
        folder.mkdir()
        (folder / DATABASE).write_bytes(b"not a database" * 100)
        give_up = time.monotonic() + 120
        repository = backup._set_to_write(str(self.storage), at(day).date(), give_up)
        backup._send(repository, folder, [DATABASE], at(day), give_up)

    def test_what_a_backup_has_not_got_is_told_from_its_own_rows(self):
        list_folder = self.folder / "list"
        list_folder.mkdir()
        os.environ["BUNNY_REMOVALS"] = f"folder:{list_folder}"
        os.environ.pop("BUNNY_REMOVALS_BUCKET", None)
        save(Delete(a_role()), by=SYSTEM)  # in the backup, and done
        skipped = Removal(
            id=uuid.uuid4(), what="banned", record_kind="person", record_id=uuid.uuid4(),
            change_id=uuid.uuid4(), made_at=timezone.now(), names=[],
        )
        storage.open_storage(os.environ["BUNNY_REMOVALS"]).put(
            removals.entry_name(skipped), removals.entry_data(skipped)
        )
        (entry,) = removals.waiting()
        removals.skip(entry)  # in the backup too, as skipped
        backup.back_up(at(3))
        later = a_role("Readers")
        save(Delete(later), by=SYSTEM)  # since the backup
        path = self.find().folder / DATABASE
        entries, lost = removals.preview(path)
        self.assertEqual(([each.row.record_id for each in entries], lost), ([later.pk], 0))
        self.assertEqual(removals.waiting(), [])  # this database has all three
        # A backup from before there was a list has no rows at all.
        opened = open_file(path, "database")
        try:
            opened.execute("DROP TABLE operations_removal")
            opened.commit()
        finally:
            opened.close()
        self.assertEqual(len(removals.preview(path)[0]), 3)

    def test_the_lines_shown_are_written_from_the_backup_not_the_database_in_use(self):
        list_folder = self.folder / "list"
        list_folder.mkdir()
        os.environ["BUNNY_REMOVALS"] = f"folder:{list_folder}"
        os.environ.pop("BUNNY_REMOVALS_BUCKET", None)
        role = a_role("Writers", tags=("Committer", "LetterReader"))
        grant = give(a_person().pk, role=role, by=SYSTEM)
        backup.back_up(at(3))
        take_away(grant, by=SYSTEM)
        change(role, tags=["LetterReader"])
        change(role, name="Scribes")  # since the backup: the backup's name is the one to use
        path = self.find().folder / DATABASE
        # The database in use may be broken, or about to be moved: it isn't asked anything.
        with self.assertNumQueries(0):
            entries, _ = removals.preview(path)
            said = [entry.described() for entry in entries]
        self.assertEqual(len(said), 2)
        for line in said:
            self.assertIn("the Role 'Writers'", line)

    def test_the_newest_good_one_is_taken_and_described(self):
        backup.back_up(at(1))
        make_person("ada@example.org")
        make_person("bea@example.org")
        save(Create(Role(name="Made Up", tags=[])), by=SYSTEM)
        backup.back_up(at(2))
        found = self.find()
        self.assertEqual((found.snapshot.made_at, found.contents.accounts), (at(2), 2))
        self.assertIsNotNone(found.contents.changed)
        self.assertEqual(found.skipped, ())
        check_copy(found.folder / DATABASE)

    def test_a_damaged_newest_backup_falls_back_to_the_one_before_and_says_so(self):
        backup.back_up(at(2))
        self.a_damaged_backup(3)
        found = self.find()
        self.assertEqual(found.snapshot.made_at, at(2))
        self.assertEqual(len(found.skipped), 1)
        self.assertIn("2026-03-03 12:00 UTC", found.skipped[0])
        self.assertIn("damaged", found.skipped[0])

    def test_one_that_opens_but_is_damaged_further_in_is_passed_over(self):
        backup.back_up(at(2))
        folder = self.folder / "damaged-inside"
        folder.mkdir()
        copy_database(folder / DATABASE)
        with open(folder / DATABASE, "r+b") as file:
            file.seek(-100, os.SEEK_END)  # in the last page, far from the list of changes
            (byte,) = file.read(1)
            file.seek(-100, os.SEEK_END)
            file.write(bytes([byte ^ 1]))
        self.assertEqual(restore._unknown_changes(folder / DATABASE), [])  # it does open
        give_up = time.monotonic() + 120
        repository = backup._set_to_write(str(self.storage), at(3).date(), give_up)
        backup._send(repository, folder, [DATABASE], at(3), give_up)
        found = self.find()
        self.assertEqual(found.snapshot.made_at, at(2))
        self.assertIn("2026-03-03 12:00 UTC is damaged", found.skipped[0])

    def failing(self, command, day="", times=None, said="dial tcp: i/o timeout"):
        """restic failing at one of its commands, for one day if given, `times` times."""
        real, failed = backup._run, []

        def run(repository, *arguments, **kwargs):
            if arguments[0] == command and day in repository:
                if times is None or len(failed) < times:
                    failed.append(repository)
                    return subprocess.CompletedProcess([], 1, "", said)
            return real(repository, *arguments, **kwargs)

        self.enterContext(mock.patch.object(backup, "_run", run))
        return failed

    def two_days(self):
        backup.back_up(at(2))
        backup.back_up(at(3))

    def asked(self, answer):
        questions = []

        def go_older(question):
            questions.append(question)
            return answer

        return questions, go_older

    def test_one_failed_fetch_is_tried_again(self):
        self.two_days()
        self.failing("restore", times=1)
        questions, go_older = self.asked(True)
        found = self.find(go_older)
        self.assertEqual((found.snapshot.made_at, found.skipped, questions), (at(3), (), []))

    def test_one_that_cannot_be_fetched_is_not_passed_over_unasked(self):
        self.two_days()
        self.failing("restore", "2026-03-03")
        with self.assertRaisesMessage(restore.Unreadable, "Try again later"):
            self.find()
        questions, go_older = self.asked(True)
        found = self.find(go_older)
        self.assertEqual(found.snapshot.made_at, at(2))
        (question,) = questions
        self.assertIn("2026-03-03 12:00 UTC", question)
        self.assertIn("lost", question)
        self.assertIn("2026-03-03 12:00 UTC", found.skipped[0])

    def test_a_day_that_cannot_be_read_is_not_passed_over_unasked(self):
        self.two_days()
        config = self.storage / "2026-03-03" / "config"
        config.chmod(0o600)
        config.write_bytes(b"not restic's")
        with self.assertRaisesMessage(restore.Unreadable, "2026-03-03"):
            self.find()
        questions, go_older = self.asked(True)
        found = self.find(go_older)
        self.assertEqual(found.snapshot.made_at, at(2))
        (question,) = questions
        self.assertIn("2026-03-03", question)
        self.assertIn("lost", question)

    def test_storage_that_does_not_answer_at_first_is_tried_again(self):
        self.two_days()
        self.failing("cat", "reach-check", times=1)
        self.assertEqual(self.find().snapshot.made_at, at(3))
        self.failing("cat", "reach-check")
        with self.assertRaisesMessage(restore.Unreadable, "Try again later"):
            self.find()

    def test_a_full_disk_is_said_and_nothing_older_is_offered(self):
        self.two_days()
        questions, go_older = self.asked(True)
        usage = shutil.disk_usage(self.folder)
        with mock.patch("shutil.disk_usage", return_value=usage._replace(free=1000)):
            with self.assertRaisesMessage(restore.NoRoom, "disk"):
                self.find(go_older)
        self.failing("restore", said="write /x: no space left on device")
        with self.assertRaisesMessage(restore.NoRoom, "disk"):
            self.find(go_older)
        self.assertEqual(questions, [])

    def test_the_older_one_is_gone_on_to_only_when_the_word_is_typed(self):
        command = restore_backup.Command(stdout=StringIO())
        for typed, goes in (("older", True), ("restore", False), ("", False), ("yes", False)):
            with self.subTest(typed=typed), mock.patch("builtins.input", return_value=typed):
                self.assertIs(command._go_older("Made up."), goes)

    def test_a_practice_server_reads_the_backups_and_writes_nothing(self):
        backup.back_up(at(2))

        def stored():
            return sorted(
                (path, path.stat().st_mtime_ns) for path in self.stored_files(self.storage)
            )

        before = stored()
        os.environ["BUNNY_PRACTICE"] = "1"
        self.assertEqual(self.find().snapshot.made_at, at(2))
        self.assertEqual(stored(), before)
        # With nothing but what a server has in its settings, it knows where to look.
        del os.environ["BUNNY_BACKUPS"]
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        self.assertIsNone(backup.destination())
        self.assertTrue(backup.destination(reading=True).endswith("/made-up-backups/daily"))

    def test_no_backup_is_said_plainly(self):
        self.storage.mkdir()
        with self.assertRaisesMessage(restore.NoBackup, "no backup"):
            self.find()

    def test_if_none_can_be_used_it_says_so(self):
        self.a_damaged_backup(3)
        with self.assertRaisesMessage(restore.NoBackup, "2026-03-03"):
            self.find()

    def test_one_made_by_a_newer_version_is_said_to_be(self):
        backup.back_up(at(1))
        self.sql(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('core', '9999_made_up', '2026-03-01')"
        )
        self.addCleanup(self.sql, "DELETE FROM django_migrations WHERE name = '9999_made_up'")
        backup.back_up(at(2))
        with self.assertRaisesMessage(restore.NeedsUpdate, "made by a newer version"):
            self.find()

    def test_what_cannot_be_opened_is_described_as_that(self):
        broken = self.folder / "broken"
        broken.write_bytes(b"not a database" * 100)
        self.assertIn("can't be read", restore.describe(broken).text)


class FromACopyTests(BackupTestCase):
    """Reading from a copy of the backups as they were at a chosen time (deploy/backups_as_of.py),
    with the real restic.
    """

    def load(self, fake, when):
        """Put into the stand-in bucket what has been stored since the last time."""
        for path in self.stored_files():
            key = f"daily/{path.relative_to(self.storage).as_posix()}"
            if key not in fake.history:
                fake.stored(key, path.read_bytes(), when)

    def test_the_copy_that_the_tool_makes_can_be_restored_from(self):
        fake = FakeS3()
        back_up = backup.back_up
        back_up(at(3))
        self.load(fake, at(3, 13))
        self.add(7)
        back_up(at(4))
        self.load(fake, at(4, 13))
        # What a broken-into server does: writes over everything that is there, and more.
        for key in list(fake.history):
            fake.stored(key, b"rubbish", at(4, 14))
        said = StringIO()
        with mock.patch("builtins.input", return_value="copy"), mock.patch("sys.stdout", said):
            done = backups_as_of.main(
                [A_BUCKET, "2026-03-03 14:00"], client_for=lambda: fake, now=at(5)
            )
        self.assertEqual(done, 0, said.getvalue())
        name = asof.folder_name(at(3, 14), at(5))
        for key, content in fake.current(f"{name}/").items():
            path = self.folder / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        shutil.rmtree(self.storage)  # nothing of it is read
        work = self.folder / "work"
        work.mkdir()
        with backup.reading_from(name):
            self.assertEqual(backup.copy_is_of(name), at(3, 14))
            found = restore.find_backup(work)
        self.assertEqual(found.snapshot.made_at, at(3))
        self.assertEqual(self.total(found.folder / DATABASE), ROWS)

    def test_an_old_copy_is_looked_through_from_the_time_it_is_of(self):
        backup.back_up(at(3))
        name = "as-of-20260303-1400-made-20260330-1015"
        shutil.copytree(self.storage, self.folder / name)
        work = self.folder / "work"
        work.mkdir()
        # Nearly 60 days on: the copy was made late and is still kept, and the backup in it is
        # further back than the usual look.
        later = mock.patch.object(backup, "_today", lambda: datetime.date(2026, 4, 28))
        with later, backup.reading_from(name):
            self.assertEqual(max(backup.recent_days()), datetime.date(2026, 3, 4))
            self.assertEqual(restore.find_backup(work).snapshot.made_at, at(3))
        with later:
            self.assertEqual(max(backup.recent_days()), datetime.date(2026, 4, 29))

    def test_only_reading_goes_to_the_copy(self):
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        del os.environ["BUNNY_BACKUPS"]
        bucket = f"s3:s3.{backup.BUCKET_REGION}.amazonaws.com/made-up-backups"
        with backup.reading_from(COPY):
            self.assertEqual(backup._stored(), f"{bucket}/{COPY}")
            self.assertEqual(backup.destination(), f"{bucket}/daily")
        self.assertEqual(backup._stored(), f"{bucket}/daily")

    def test_a_name_of_another_shape_is_not_read(self):
        for name in ("daily", "../daily", f"{COPY}/..", f"{COPY}\n", "as-of-x", ""):
            with self.subTest(name=name), self.assertRaisesMessage(backup.BackupFailed, "name"):
                with backup.reading_from(name):
                    pass

    def test_whether_a_copy_in_the_bucket_is_whole(self):
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        del os.environ["BUNNY_BACKUPS"]
        asked = []

        class Bucket:
            def __init__(self, content=None, code=None):
                self.content, self.code = content, code

            def get_object(self, **values):
                asked.append(values)
                if self.code:
                    error = {"Error": {"Code": self.code}, "ResponseMetadata": {}}
                    raise ClientError(error, "GetObject")
                return {"Body": BytesIO(self.content)}

        def is_of(bucket):
            with mock.patch.object(storage.S3Storage, "_client", lambda self: bucket):
                return backup.copy_is_of(COPY)

        whole = Bucket(b'{"as_of": "2026-03-01T12:00:00+00:00"}')
        self.assertEqual(is_of(whole), at(1))
        self.assertEqual(asked, [{"Bucket": "made-up-backups", "Key": f"{COPY}/copy-is-whole"}])
        with self.assertRaisesMessage(backup.BackupFailed, "no whole copy"):
            is_of(Bucket(code="NoSuchKey"))
        # Out of reach isn't the same as not there.
        with self.assertRaisesMessage(backup.BackupFailed, "couldn't be read"):
            is_of(Bucket(code="AccessDenied"))
        with self.assertRaisesMessage(backup.BackupFailed, "can't be understood"):
            is_of(Bucket(b"garbage"))


class ASiteOfItsOwn(SimpleTestCase):
    """`manage.py` run in processes of its own, on a data folder of its own, with storage in a
    folder. Needs restic.
    """

    @classmethod
    def setUpClass(cls):
        if not shutil.which("restic"):
            if os.environ.get("BUNNY_NEED_TOOLS") == "1":
                raise AssertionError("BUNNY_NEED_TOOLS=1, but restic isn't on PATH.")
            raise unittest.SkipTest("restic isn't installed")
        super().setUpClass()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-restore-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.data = self.folder / "data"
        self.data.mkdir(mode=0o700)
        self.storage = self.folder / "daily"
        (self.folder / "list").mkdir()
        self.database = self.data / DATABASE

    def environment(self):
        # Given straight to a process, and never to an assertion, so that no failure shows it.
        return {
            **{
                name: value
                for name, value in os.environ.items()
                if not name.startswith(("AWS_", "BOTO_", "BUNNY_")) or name == "BUNNY_KEYS_FILE"
            },
            "BUNNY_DATA_DIR": str(self.data),
            "BUNNY_BACKUPS": str(self.storage),
            "BUNNY_REMOVALS": f"folder:{self.folder / 'list'}",
        }

    def manage(self, *arguments, expect=0, typed=""):
        done = subprocess.run(
            [sys.executable, "manage.py", *arguments],
            cwd=settings.BASE_DIR,
            env=self.environment(),
            input=typed,
            capture_output=True,
            text=True,
            timeout=300,
        )
        said = done.stdout + done.stderr
        self.assertEqual(done.returncode, expect, f"{arguments[0]}: {said}")
        return said

    def python(self, code):
        head = (
            "from core.save import *\nfrom core.models import *\n"
            "from core.grants import *\nfrom people.models import Person\n"
        )
        return self.manage("shell", "-v", "0", "-c", head + code)

    def restic(self, folder, when, *names):
        """Send `names` from `folder` to the set of the day `when` is on, as restic itself."""
        with mock.patch.dict(os.environ, {"RESTIC_PASSWORD": get_key("backup")}):
            repository = str(self.storage / when.date().isoformat())
            restic = ["restic", "--no-cache", "--quiet", "--repo", repository]
            run = {"cwd": folder, "check": True, "stdout": subprocess.DEVNULL, "timeout": 300}
            environment = os.environ.copy() | {"TZ": "UTC"}
            if not Path(repository, "config").exists():
                subprocess.run([*restic, "init"], env=environment, **run)
            at = f"{when:%Y-%m-%d %H:%M:%S}"
            subprocess.run([*restic, "backup", "--time", at, *names], env=environment, **run)

    def a_damaged_newer_backup(self):
        folder = self.folder / "damaged"
        folder.mkdir()
        (folder / DATABASE).write_bytes(b"not a database" * 100)
        now = datetime.datetime.now(datetime.UTC)
        self.restic(folder, now + datetime.timedelta(seconds=1), DATABASE)


class WholeRestoreTests(ASiteOfItsOwn):
    """`manage.py`'s three commands, as `bunny restore` and `bunny open` run them."""

    def a_site_with_a_backup(self):
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        self.manage("backup")

    def a_rebuilt_server_set_up_as_new(self):
        shutil.rmtree(self.data)
        self.data.mkdir(mode=0o700)
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        self.assertIn("nothing was written", self.manage("backup", expect=1))

    def test_a_logo_saved_before_a_backup_is_there_after_a_restore(self):
        change_to = "from core import logo; logo.change(b'{}', by=SYSTEM)"
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        self.python(change_to.format("the logo that was backed up"))
        self.manage("backup")
        self.python(change_to.format("a later logo"))
        self.manage("restore_backup", "--replace", typed="restore\n")
        said = self.python(
            "import base64; print(base64.b64decode(SiteLogo.objects.get().picture))"
        )
        self.assertIn("b'the logo that was backed up'", said)

    def test_after_a_restore_a_rebuilt_server_backs_up_with_nothing_to_confirm(self):
        self.a_site_with_a_backup()
        self.a_rebuilt_server_set_up_as_new()
        self.manage("restore_backup", "--replace", typed="restore\n")
        self.manage("repeat_removals")
        self.assertIn("closed", self.manage("backup"))
        self.manage("open_site")
        self.assertIn("Backed up.", self.manage("backup"))

    def test_a_restore_that_was_stopped_gives_no_leave_to_back_up(self):
        self.a_site_with_a_backup()
        self.a_rebuilt_server_set_up_as_new()
        self.manage("restore_backup", "--replace", typed="no\n", expect=1)
        self.assertIn("nothing was written", self.manage("backup", expect=1))

    def test_a_dropped_connection_at_the_question_leaves_the_site_open(self):
        self.a_site_with_a_backup()
        for signum in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(signum=signum):
                running = subprocess.Popen(
                    [sys.executable, "-u", "manage.py", "restore_backup", "--replace"],
                    cwd=settings.BASE_DIR,
                    env=self.environment(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                self.addCleanup(running.kill)
                said = b""
                while b'Type "restore"' not in said:
                    more = os.read(running.stdout.fileno(), 4096)
                    self.assertTrue(more, said)
                    said += more
                self.assertTrue((self.data / "closed").exists())
                running.send_signal(signum)
                said += running.communicate(timeout=60)[0]
                self.assertNotEqual(running.returncode, 0)
                self.assertFalse((self.data / "closed").exists(), said)
                self.assertFalse((self.data / "restoring").exists(), said)

    def test_with_the_list_out_of_reach_nothing_is_replaced(self):
        self.a_site_with_a_backup()
        self.python("save(Create(Role(name='Made Up', tags=[])), by=SYSTEM)\n")
        self.manage("backup")
        self.python("save(Delete(Role.objects.get(name='Made Up')), by=SYSTEM)\n")
        (self.folder / "list").rename(self.folder / "away")
        was = self.database.read_bytes()
        said = self.manage("restore_backup", "--replace", expect=1, typed="restore\ngo on\n")
        self.assertIn("removal list can't be read", said)
        self.assertIn("Nothing was replaced", said)
        self.assertNotIn('Type "', said)  # there is nothing to agree to
        self.assertEqual(self.database.read_bytes(), was)
        self.assertFalse((self.data / "closed").exists())
        self.assertFalse((self.data / "before-restore").exists())
        (self.folder / "away").rename(self.folder / "list")
        said = self.manage("restore_backup", "--replace", typed="restore\nremove 1\n")
        self.assertIn("1 removal on the list isn't in that backup. It is carried out", said)
        # A restore that isn't finished stays so.
        (self.folder / "list").rename(self.folder / "away")
        said = self.manage("restore_backup", expect=1, typed="restore\n")
        self.assertIn("removal list can't be read", said)
        self.assertTrue((self.data / "restore-unfinished").exists())
        self.assertTrue((self.data / "closed").exists())

    def test_what_a_newer_backup_needs_is_said_as_it_can_be_done(self):
        self.manage("migrate", "-v", "0")
        self.python("from first_run.testing import set_up_site; set_up_site()")
        newer = (
            "from django.db import connection\n"
            "with connection.cursor() as cursor:\n"
            '    cursor.execute("INSERT INTO django_migrations (app, name, applied) '
            "VALUES ('core', '9999_made_up', '2026-03-01')\")\n"
        )
        self.python(newer)
        self.manage("backup")
        said = self.manage("restore_backup", "--replace", expect=1)
        self.assertIn("sudo bunny update", said)
        # Once a restore has been cut off, bunny won't update this server.
        (self.data / "restore-unfinished").write_text("garbage")
        said = self.manage("restore_backup", expect=1)
        self.assertIn("build a new server", said)
        self.assertNotIn("sudo bunny update", said)

    def test_an_existing_database_is_never_overwritten(self):
        self.manage("migrate", "-v", "0")
        self.python(
            "from first_run.testing import set_up_site; set_up_site()\n"
            "save(Create(Person(email='ada@example.org', password='made-up-hash')), by=SYSTEM)\n"
            "save(Create(Role(name='Made Up', tags=['Committer', 'LetterReader'])), by=SYSTEM)\n"
            "save(Create(Role(name='Made Up Too', tags=[])), by=SYSTEM)\n"
        )
        self.manage("backup")
        # Since the backup: a tag taken out of the Role, and a password changed.
        self.python(
            "role = Role.objects.get(name='Made Up')\n"
            "save(Update(role, {'tags': ['LetterReader']}, versions(role)), by=SYSTEM)\n"
            "person = Person.objects.get()\n"
            "save(Update(person, {'password': 'made-up-later'}, versions(person)), by=SYSTEM)\n"
        )
        self.a_damaged_newer_backup()
        was = self.database.read_bytes()
        # A removal that the list doesn't have yet, which replacing the database would undo.
        list_folder = self.folder / "list"
        list_folder.rename(self.folder / "away")
        self.python("save(Delete(Role.objects.get(name='Made Up Too')), by=SYSTEM)\n")
        said = self.manage("restore_backup", "--replace", expect=1, typed="restore\n")
        self.assertIn("haven't reached the removal list", said)
        self.assertFalse((self.data / "closed").exists())
        (self.folder / "away").rename(list_folder)
        self.manage("send_removals")
        was = self.database.read_bytes()

        refused = self.manage("restore_backup", expect=1)
        self.assertIn("--replace", refused)
        self.assertEqual(self.database.read_bytes(), was)
        self.assertFalse((self.data / "closed").exists())

        # With something to lose, it asks first, and leaves everything as it was if not told.
        for typed in ("", "no\n"):
            said = self.manage("restore_backup", "--replace", expect=1, typed=typed)
            self.assertIn("Nothing was replaced", said)
        self.assertEqual(self.database.read_bytes(), was)
        self.assertFalse((self.data / "closed").exists())
        self.assertFalse((self.data / "before-restore").exists())

        # And told what it would remove, and asked again: the count has to be typed.
        for typed in ("restore\n", "restore\nyes\n", "restore\nremove 2\n"):
            said = self.manage("restore_backup", "--replace", expect=1, typed=typed)
            self.assertIn("Nothing was replaced", said)
            self.assertIn('Type "remove 3"', said)
        # Which they are, too, for whoever looks after the program: the Roles by name.
        self.assertIn("3 removals on the list aren't in that backup. They are carried out", said)
        self.assertEqual(said.count("  entry "), 3)
        self.assertIn("the Role 'Made Up'", said)
        self.assertNotIn("--skip", said)  # nothing can be left out before a restore is done
        for line in (
            "other records deleted: 1",
            "Roles with tags taken out: 1",
            "passwords blanked, so that each needs a new one: 1",
        ):
            self.assertIn(line, said)
        self.assertEqual(self.database.read_bytes(), was)
        self.assertFalse((self.data / "closed").exists())
        self.assertFalse((self.data / "before-restore").exists())
        self.assertFalse((self.data / "restore-agreed").exists())

        said = self.manage("restore_backup", "--replace", typed="restore\nremove 3\n")
        self.assertIn("1 account", said)
        self.assertIn("damaged", said)  # the newer one, passed over
        # Said before it is asked: which backup, and how old.
        self.assertLess(said.index("The backup to be restored was made"), said.index('Type "'))
        self.assertTrue((self.data / "closed").exists())
        self.assertTrue((self.data / "restore-unfinished").exists())
        (aside,) = (self.data / "before-restore").iterdir()
        self.assertEqual((aside / DATABASE).read_bytes(), was)
        self.assertNotEqual(self.database.read_bytes(), was)
        self.assertFalse((self.data / "restoring").exists())  # what was fetched is cleared away
        self.manage("open_site", expect=1)

        self.manage("migrate", "-v", "0")
        said = self.manage("repeat_removals")
        # The tag, the password, and the Role that was deleted while the list was away.
        self.assertIn("3 removals", said)
        self.manage("open_site")
        self.assertFalse((self.data / "closed").exists())
        found = self.python(
            "print('tags', Role.objects.get(name='Made Up').tags)\n"
            "print('password', repr(Person.objects.get().password))\n"
            "print('gone', Role.all_objects.get(name='Made Up Too').deleted)\n"
        )
        self.assertIn("tags ['LetterReader']", found)
        self.assertIn("password ''", found)
        self.assertIn("gone True", found)

    def a_copy(self, name=COPY, *, whole=True):
        """As deploy/backups_as_of.py makes one, beside the folder that is written to."""
        shutil.copytree(self.storage, self.folder / name)
        if whole:
            said = '{"as_of": "2026-03-01T12:00:00+00:00"}'
            (self.folder / name / "copy-is-whole").write_text(said)

    def stored(self, folder):
        return sorted(
            path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()
        )

    def roles(self):
        return self.python("print('roles', sorted(Role.objects.values_list('name', flat=True)))\n")

    def a_copy_from_before_the_damage(self):
        self.a_site_with_a_backup()
        self.python("save(Create(Role(name='Good', tags=[])), by=SYSTEM)\n")
        self.manage("backup")
        self.a_copy()
        self.python("save(Create(Role(name='Damage', tags=[])), by=SYSTEM)\n")
        self.manage("backup")

    def test_a_restore_can_take_the_backup_from_a_copy(self):
        self.a_copy_from_before_the_damage()
        copy = self.stored(self.folder / COPY)
        said = self.manage("restore_backup", "--replace", "--from", COPY, typed="restore\n")
        self.assertIn(f"the copy {COPY}, of the backups as they were at 2026-03-01 12:00 UTC", said)
        self.assertTrue((self.data / "closed").exists())
        self.manage("repeat_removals")
        self.assertIn("'Good'", self.roles())
        self.assertNotIn("Damage", self.roles())
        self.assertFalse((self.data / "restore-from").exists())
        self.manage("open_site")
        before = self.stored(self.storage)
        self.assertIn("Backed up.", self.manage("backup"))
        # Backups carry on to the normal place, and the copy is left as it was.
        self.assertGreater(len(self.stored(self.storage)), len(before))
        self.assertEqual(self.stored(self.folder / COPY), copy)

    def test_after_a_restore_from_a_copy_a_rebuilt_server_backs_up_there(self):
        self.a_site_with_a_backup()
        self.a_copy()
        self.a_rebuilt_server_set_up_as_new()
        self.manage("restore_backup", "--replace", f"--from={COPY}", typed="restore\n")
        self.manage("repeat_removals")
        self.manage("open_site")
        before = self.stored(self.storage)
        self.assertIn("Backed up.", self.manage("backup"))
        self.assertGreater(len(self.stored(self.storage)), len(before))

    def test_a_copy_that_is_not_whole_or_not_there_is_not_restored_from(self):
        self.a_site_with_a_backup()
        self.a_copy(whole=False)
        was = self.database.read_bytes()
        other = "as-of-20260302-1200-made-20260305-1015"
        for name, says in (
            (COPY, "no whole copy"),
            (other, "no whole copy"),
            ("daily", "isn't the name of a copy"),
            ("../daily", "isn't the name of a copy"),
            ("", "isn't the name of a copy"),
        ):
            with self.subTest(name=name):
                said = self.manage(
                    "restore_backup", "--replace", "--from", name, expect=1, typed="restore\n"
                )
                self.assertIn(says, said)
                self.assertIn("Nothing was replaced", said)
                self.assertNotIn('Type "', said)
                self.assertEqual(self.database.read_bytes(), was)
                self.assertFalse((self.data / "closed").exists())
        self.assertFalse((self.data / "restore-from").exists())

    def test_an_unfinished_restore_from_a_copy_is_finished_from_it(self):
        self.a_copy_from_before_the_damage()
        self.manage("restore_backup", "--replace", "--from", COPY, typed="restore\n")
        self.assertTrue((self.data / "restore-unfinished").exists())
        # Cut off here, and run again as the messages say: without --from.
        said = self.manage("restore_backup", typed="restore\n")
        self.assertIn(f"was from the copy {COPY}", said)
        self.manage("repeat_removals")
        self.assertNotIn("Damage", self.roles())
        # Once finished, a restore is from the usual place again.
        self.manage("open_site")
        said = self.manage("restore_backup", "--replace", typed="restore\n")
        self.assertNotIn(COPY, said)

    def test_if_the_note_of_the_copy_cannot_be_read_the_newest_is_not_taken_instead(self):
        self.a_copy_from_before_the_damage()
        self.manage("restore_backup", "--replace", "--from", COPY, typed="restore\n")
        (self.data / "restore-from").write_bytes(b"\xff garbage")
        was = self.database.read_bytes()
        said = self.manage("restore_backup", expect=1, typed="restore\n")
        self.assertIn("sudo bunny restore --from", said)
        self.assertEqual(self.database.read_bytes(), was)
        self.assertTrue((self.data / "restore-unfinished").exists())
        # Naming it puts that right.
        self.manage("restore_backup", "--from", COPY, typed="restore\n")
        self.manage("repeat_removals")
        self.assertNotIn("Damage", self.roles())
