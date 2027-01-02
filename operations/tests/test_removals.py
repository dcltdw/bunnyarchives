"""The removal list (operations.removals): what is noted, and how it gets to storage.

Nothing here reaches AWS: see Elsewhere. The storage is a folder, a stand-in, or a server of
the test's own on this computer that says nothing.
"""

import datetime
import json
import os
import tempfile
import threading
import time
import uuid
from io import StringIO
from pathlib import Path
from unittest import mock

import boto3
from django.core.management import CommandError, call_command
from django.db import transaction
from django.test import SimpleTestCase
from django.utils import timezone

from characters import sheets
from characters.models import Character, HeldSkill, Skill, StaffNotes
from characters.tests.helpers import approved, person
from core import tidy
from core.grants import give, take_away
from core.models import (
    AwaitingMerge,
    Change,
    Grant,
    OpsParameter,
    PolicyValue,
    Role,
    SiteLogo,
)
from core.records import all_kinds
from core.save import (
    SYSTEM,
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
from core.status import COMMITTED
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from events.models import Event
from first_run.models import SetupState
from operations import removals, storage
from operations.models import Removal
from operations.tests.test_health import Listener
from people.models import Authenticator, Person
from people.temporary import reset_sign_in
from people.tests.helpers import make_person
from people.tests.test_access_screens import Screens, person_at
from writing import documents
from writing.models import Document, Issuance

EMAIL, NAME = "made-up-person@example.org", "Made Up Person"
NOWHERE = "http://127.0.0.1:9"
BUCKET = "made-up-bunnyarchives-removals"
STARTS = datetime.datetime(2035, 3, 3, 15, tzinfo=datetime.UTC)
ENDS = STARTS + datetime.timedelta(hours=8)


class Elsewhere:
    """Nothing of this computer's AWS or storage settings is seen, and each test has a folder
    for the list, which is nowhere until the test says so.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.enterContext(mock.patch.dict(os.environ))
        for name in list(os.environ):
            if name.startswith(("AWS_", "BOTO_", "BUNNY_REMOVALS")) or name == "BUNNY_PRACTICE":
                del os.environ[name]
        os.environ.update(
            AWS_ACCESS_KEY_ID="made-up",
            AWS_SECRET_ACCESS_KEY="made-up",
            AWS_CONFIG_FILE=str(self.folder / "no-config"),
            AWS_SHARED_CREDENTIALS_FILE=str(self.folder / "no-credentials"),
            AWS_EC2_METADATA_DISABLED="true",
            AWS_ENDPOINT_URL=NOWHERE,
        )
        boto3.DEFAULT_SESSION = None
        super().setUp()

    def to_folder(self):
        list_folder = self.folder / "list"
        list_folder.mkdir(exist_ok=True)
        os.environ["BUNNY_REMOVALS"] = f"folder:{list_folder}"
        return list_folder

    def stored(self):
        """Every entry in the folder, by its name."""
        found = self.folder / "list"
        return {
            path.relative_to(found).as_posix(): path.read_bytes()
            for path in sorted(found.rglob("*.json"))
        }


def rows():
    return list(Removal.objects.order_by("made_at", "what"))


def noted():
    return sorted((row.what, row.record_kind, row.names) for row in Removal.objects.all())


def a_person(**values):
    return make_person(EMAIL, name=NAME, **values)


def a_role(name="Writers", tags=("Committer", "LetterReader")):
    role = Role(name=name, tags=sorted(tags))
    save(Create(role), by=SYSTEM)
    return role


def change(record, **values):
    return save(Update(record, values, versions(record)), by=SYSTEM)


def granted(person, **what):
    return give(person.pk, **what, by=SYSTEM)


class RunnerTests(SimpleTestCase):
    def test_no_test_sees_where_the_real_list_is(self):
        # Whatever the shell has (bunnyarchives/tests/test_settings.py runs this with both).
        # Said by name only: a failure must not print what is in the environment.
        seen = [name for name in ("BUNNY_REMOVALS", "BUNNY_REMOVALS_BUCKET") if name in os.environ]
        self.assertEqual(seen, [])


class NotingTests(Elsewhere, BunnyTestCase):
    def setUp(self):
        super().setUp()
        self.person = a_person()

    def test_each_kind_is_noted_in_the_same_transaction(self):
        role = a_role()
        grant = granted(self.person, tag="Committer")
        by_role = granted(self.person, role=role)
        other = a_role("Readers", ("LetterReader",))

        save(Delete(other), by=SYSTEM)
        purged = save(Purge(self.person, ("name", "email")), by=SYSTEM)
        take_away(grant, by=SYSTEM)
        take_away(by_role, by=SYSTEM)
        change(role, tags=["LetterReader"])
        change(self.person, password="made-up-hash-after")

        self.assertEqual(
            noted(),
            [
                ("deleted", "role", []),
                ("password-changed", "person", []),
                ("purged", "person", ["email", "name"]),
                ("tags-dropped", "role", ["Committer"]),
                ("taken-away", "grant", []),
                ("taken-away", "grant", ["Committer"]),
            ],
        )
        row = Removal.objects.get(what="purged")
        line = next(line for line in purged.changes if line.part == "name")
        self.assertEqual((row.record_id, row.person_id), (self.person.pk, self.person.pk))
        self.assertEqual((row.change_id, row.made_at), (line.id, line.made_at))
        self.assertIsNone(row.sent_at)
        self.assertEqual(
            {row.person_id for row in Removal.objects.filter(what="taken-away")},
            {self.person.pk},
        )
        self.assertIsNone(Removal.objects.get(what="deleted").person_id)

    def test_an_undone_save_leaves_no_row(self):
        role = a_role()
        with self.assertRaises(RuntimeError), transaction.atomic():
            save(Delete(role), by=SYSTEM)
            self.assertEqual(len(rows()), 1)  # it is there, in the same transaction
            raise RuntimeError("never mind")
        self.assertEqual(rows(), [])

        with mock.patch("core.save._checks", []):

            @after_save("role")
            def never(ops, by):
                raise Refusal("Not that.")

            self.assertRaises(Refusal, save, Delete(role), by=SYSTEM)
        self.assertEqual(rows(), [])

    def test_nothing_else_is_noted(self):
        role = a_role()
        grant = granted(self.person, tag="Committer")
        change(role, tags=["Committer", "LetterReader", "BanViewer"])
        change(role, name="Scribes")
        change(self.person, name="Another Name", email="another-made-up@example.org")
        change(self.person, must_change_password=True)
        change(self.person, sign_in_stamp="made-up-stamp")
        save(Restore(role), by=SYSTEM)
        save(Restore(grant), by=SYSTEM)
        # Deleted and restored in one go, and tags taken out and put back.
        save(Delete(role), Restore(role), by=SYSTEM)
        old = versions(role)
        save(
            Update(role, {"tags": []}, old),
            Update(role, {"tags": ["BanViewer", "Committer", "LetterReader"]}, old),
            by=SYSTEM,
        )
        self.assertEqual(rows(), [])

    def test_late_and_repeated_removals_are_not_noted(self):
        role = a_role()
        earlier = timezone.now()
        change(self.person, password="made-up-hash-now")
        save(Restore(role), by=SYSTEM)  # logged all the same, so an older delete is late
        Removal.objects.all().delete()

        late = save(Delete(role), by=SYSTEM, made_at=earlier)
        self.assertTrue(late.superseded)
        late = save(
            Update(self.person, {"password": "made-up-hash-then"}), by=SYSTEM, made_at=earlier
        )
        self.assertTrue(late.superseded)
        self.assertEqual(rows(), [])

        save(Delete(role), by=SYSTEM)
        again = save(Delete(role), by=SYSTEM)
        self.assertEqual(len(again.changes), 1)  # logged, as before == after
        change(self.person, password="made-up-hash-now")  # the same as it has
        self.assertEqual(noted(), [("deleted", "role", [])])

    def test_what_goes_along_with_a_parent_is_not_listed(self):
        app = Authenticator(person=self.person, secret="made-up-secret")
        save(Create(app), by=SYSTEM)
        save(Delete(self.person), by=SYSTEM)
        self.assertEqual(noted(), [("deleted", "person", [])])
        # But deleted in its own right as well, it stays deleted when the parent comes back.
        save(Delete(app), by=SYSTEM)
        self.assertEqual(
            noted(), [("deleted", "authenticator", []), ("deleted", "person", [])]
        )
        row = Removal.objects.get(record_kind="authenticator")
        self.assertEqual(row.person_id, self.person.pk)

    def test_resetting_an_authenticator_is_a_purge_and_a_delete(self):
        save(Create(Authenticator(person=self.person, secret="made-up-secret")), by=SYSTEM)
        reset_sign_in(self.person, SYSTEM)
        self.assertEqual(
            noted(),
            [
                ("deleted", "authenticator", []),
                ("password-changed", "person", []),
                ("purged", "authenticator", ["confirmed_at", "secret"]),
            ],
        )

    def test_tidy_never_clears_them(self):
        change(self.person, password="made-up-hash-after")
        long_ago = timezone.now() - datetime.timedelta(days=365 * 30)
        Removal.objects.update(made_at=long_ago, sent_at=long_ago)
        before = rows()
        for now in (timezone.now(), timezone.now() + datetime.timedelta(days=365 * 30)):
            tidy.run(now)
        self.assertEqual([row.pk for row in rows()], [row.pk for row in before])

    def a_character(self, name="Made Up Miller", **values):
        made = Character(owner=self.person, name=name, **values)
        sheets.create(made, by=SYSTEM)
        return made

    def a_held_skill(self):
        skill = Skill(name=f"Made Up Skill {uuid.uuid4().hex[:6]}", status="committed")
        save(Create(skill), by=SYSTEM)
        return HeldSkill(character=self.a_character(), skill=skill)

    def an_issuance(self):
        made = Document(title="Made Up Letter", text="Made up.", status=COMMITTED)
        save(Create(made), by=SYSTEM)
        documents.issue(made, [self.a_character()], by=SYSTEM)
        return Issuance.objects.get(document=made)

    def test_every_record_type_that_can_be_deleted_is_covered(self):
        now = timezone.now()
        makers = {
            "authenticator": lambda: Authenticator(person=self.person, secret="made-up"),
            "grant": lambda: Grant(person=self.person, tag="Committer"),
            "awaiting_merge": lambda: AwaitingMerge(
                owner_id=self.person.pk,
                record_kind="role",
                record_id=uuid.uuid4(),
                part="name",
                refused_action_id=uuid.uuid4(),
                was_stale=True,
            ),
            "role": lambda: Role(name="Scribes"),
            "policy_value": lambda: PolicyValue(key="new-registration", value=True),
            "ops_parameter": lambda: OpsParameter(name="site-name", value="Made Up"),
            "setup_state": lambda: SetupState.objects.get(),
            "site_logo": lambda: SiteLogo(picture="bWFkZSB1cA=="),
            "event": lambda: Event(name="Made Up Night", starts_at=STARTS, ends_at=ENDS),
            "skill": lambda: Skill(name="Made Up Art"),
            "character": self.a_character,
            "staff_notes": lambda: StaffNotes.objects.get(character=self.a_character()),
            "held_skill": self.a_held_skill,
            "document": lambda: Document(title="Made Up Notice"),
            "issuance": self.an_issuance,
            "person": lambda: self.person,  # last: the others belong to them
        }
        whose = {
            "person": self.person.pk,
            "authenticator": self.person.pk,
            "grant": self.person.pk,
            "awaiting_merge": self.person.pk,
            "character": self.person.pk,
            "staff_notes": self.person.pk,
            "held_skill": self.person.pk,
            "issuance": self.person.pk,
        }
        ours = {
            kind
            for kind, model in all_kinds().items()
            if model._meta.app_label != "core_tests"
        }
        # A new type of record needs a line in removals.WHOSE, and one here.
        self.assertEqual(ours, set(makers))
        self.assertEqual(ours, set(removals.WHOSE))
        never_deleted = set()
        for kind, maker in makers.items():
            with self.subTest(kind):
                record = maker()
                if record._state.adding:
                    save(Create(record), by=SYSTEM)
                Removal.objects.all().delete()
                try:
                    save(Delete(record), by=SYSTEM)
                except Refusal:
                    never_deleted.add(kind)
                    self.assertEqual(rows(), [])
                    continue
                row = Removal.objects.get()
                self.assertEqual(
                    (row.what, row.record_kind, row.record_id, row.person_id),
                    ("deleted", kind, record.pk, whose.get(kind)),
                )
        self.assertEqual(
            never_deleted, {"policy_value", "ops_parameter", "setup_state", "site_logo"}
        )


class RepeatingTests(Elsewhere, BunnyTestCase):
    """What a restore does with each entry: `removals.repeat`."""

    def setUp(self):
        super().setUp()
        self.person = a_person()

    def entry(self, what):
        """The one row of this kind, as a restore would have it: read from storage."""
        row = Removal.objects.get(what=what)
        Removal.objects.all().delete()
        return row

    def repeated(self, entry):
        self.assertIs(removals.repeat(entry), True)
        self.assertIs(removals.repeat(entry), True)  # already done is done

    def test_deleted(self):
        role = a_role()
        save(Delete(role), by=SYSTEM)
        entry = self.entry("deleted")
        save(Restore(role), by=SYSTEM)
        self.repeated(entry)
        self.assertTrue(Role.all_objects.get(pk=role.pk).deleted)

    def a_character_with_a_skill(self, name="Made Up Miller"):
        """As its player made it, with a skill picked and a note from staff."""
        skill = Skill(name=f"Art of {name}", status="committed")
        save(Create(skill), by=SYSTEM)
        made = Character(owner=self.person, name=name)
        sheets.create(made, by=SYSTEM)
        sheets.pick(made, skill, by=SYSTEM)
        notes = StaffNotes.objects.get(character=made)
        save(Update(notes, {"text": "Made up note."}, versions(notes)), by=SYSTEM)
        return made

    def deleted_marks(self, made):
        return [
            kind.all_objects.get(**{field: made.pk}).deleted
            for kind, field in (
                (Character, "pk"),
                (HeldSkill, "character"),
                (StaffNotes, "character"),
            )
        ]

    def test_a_deleted_character_stays_deleted_whatever_the_backup_has_of_it(self):
        approver = person("abe@example.org", "CharacterApprover")
        for standing in ("speculative", "active"):
            with self.subTest(standing):
                Removal.objects.all().delete()
                made = self.a_character_with_a_skill(standing)
                if standing == "active":
                    approved(made, approver)  # only an approved one is ever active
                sheets.delete(made, by=SYSTEM)
                entry = self.entry("deleted")
                save(Restore(made), by=SYSTEM)  # as a backup from before the removal has it
                # Even one that was not speculative then, which a person couldn't delete.
                save(Update(made, {"standing": standing}), by=SYSTEM)
                self.repeated(entry)
                self.assertIs(Character.all_objects.get(pk=made.pk).deleted, True)

    def test_a_dropped_skill_stays_dropped(self):
        made = self.a_character_with_a_skill()
        held = HeldSkill.objects.get(character=made)
        sheets.drop(held, by=SYSTEM)
        entry = self.entry("deleted")
        self.assertEqual((entry.record_kind, entry.person_id), ("held_skill", self.person.pk))
        save(Restore(held), by=SYSTEM)
        self.repeated(entry)
        self.assertIs(HeldSkill.all_objects.get(pk=held.pk).deleted, True)

    def test_a_deleted_persons_characters_are_deleted_again_with_them(self):
        made = self.a_character_with_a_skill()
        save(Delete(self.person), by=SYSTEM)
        self.assertEqual(noted(), [("deleted", "person", [])])  # what goes along isn't listed
        entry = self.entry("deleted")
        save(Restore(self.person), by=SYSTEM)
        self.assertEqual(self.deleted_marks(made), [False, False, False])
        self.repeated(entry)
        self.assertEqual(self.deleted_marks(made), [True, True, True])
        # §5: what they wrote is kept, not erased.
        self.assertEqual(Character.all_objects.get(pk=made.pk).name, "Made Up Miller")

    def test_deleted_in_its_own_right_though_its_parent_took_it_along(self):
        app = Authenticator(person=self.person, secret="made-up-secret")
        save(Create(app), by=SYSTEM)
        save(Delete(self.person), by=SYSTEM)  # as a backup from before the app's removal has it
        entry = Removal(what="deleted", record_kind="authenticator", record_id=app.pk, names=[])
        self.repeated(entry)
        # So it doesn't come back if the person is restored.
        self.assertIs(Authenticator.all_objects.get(pk=app.pk).deleted_by_parent, False)

    def test_purged(self):
        save(Purge(self.person, ("name", "email")), by=SYSTEM)
        entry = self.entry("purged")
        change(self.person, name=NAME, email=EMAIL)
        self.repeated(entry)
        found = Person.all_objects.get(pk=self.person.pk)
        self.assertEqual((found.name, found.email), ("", ""))

    def test_taken_away(self):
        for deleted in (False, True):
            with self.subTest(deleted=deleted):
                grant = granted(self.person, tag="Committer")
                if deleted:
                    save(Delete(grant), by=SYSTEM)
                    Removal.objects.all().delete()
                entry = Removal(
                    what="taken-away", record_kind="grant", record_id=grant.pk, names=[]
                )
                self.repeated(entry)
                found = Grant.all_objects.get(pk=grant.pk)
                self.assertIsNotNone(found.removed_at)
                self.assertIsNone(found.removed_by)

    def test_tags_dropped(self):
        for deleted in (False, True):
            with self.subTest(deleted=deleted):
                Removal.objects.all().delete()
                role = a_role(f"Writers {deleted}")
                change(role, tags=["LetterReader"])
                entry = self.entry("tags-dropped")
                change(role, tags=["BanViewer", "Committer", "LetterReader"])
                if deleted:
                    save(Delete(role), by=SYSTEM)
                    Removal.objects.all().delete()
                self.repeated(entry)
                found = Role.all_objects.get(pk=role.pk)
                self.assertEqual(found.tags, ["BanViewer", "LetterReader"])
                self.assertIs(found.deleted, deleted)

    def test_password_changed_empties_the_password(self):
        change(self.person, password="made-up-hash-after")
        entry = self.entry("password-changed")
        self.repeated(entry)
        self.assertEqual(Person.all_objects.get(pk=self.person.pk).password, "")

    def test_a_record_that_is_not_there(self):
        for what, kind, names in (
            ("deleted", "role", []),
            ("purged", "person", ["name"]),
            ("taken-away", "grant", []),
            ("tags-dropped", "role", ["Committer"]),
            ("password-changed", "person", []),
        ):
            with self.subTest(what):
                entry = Removal(
                    what=what, record_kind=kind, record_id=uuid.uuid4(), names=names
                )
                self.assertIs(removals.repeat(entry), False)

    def test_what_this_version_does_not_know(self):
        entry = Removal(what="banned", record_kind="person", record_id=self.person.pk)
        with self.assertRaisesMessage(removals.UnknownKind, "banned"):
            removals.repeat(entry)

    # An entry is kept for ever, so it can name what a later version has renamed. To answer
    # "not there" for that would be to leave the removal out without a word.

    def test_a_type_of_record_this_version_does_not_have(self):
        for what in ("deleted", "purged", "taken-away", "tags-dropped", "password-changed"):
            with self.subTest(what):
                entry = Removal(
                    what=what, record_kind="renamed_kind", record_id=uuid.uuid4(), names=[]
                )
                with self.assertRaisesMessage(removals.UnknownKind, "renamed_kind"):
                    removals.repeat(entry)

    def test_a_purge_of_a_part_this_version_does_not_have(self):
        for record_id in (self.person.pk, uuid.uuid4()):  # here, and not here
            with self.subTest(here=record_id == self.person.pk):
                entry = Removal(
                    what="purged",
                    record_kind="person",
                    record_id=record_id,
                    names=["name", "nickname"],
                )
                with self.assertRaisesMessage(removals.UnknownKind, "nickname"):
                    removals.repeat(entry)
        self.assertEqual(Person.all_objects.get(pk=self.person.pk).name, NAME)  # untouched


class Stand:
    """Storage that does what the test says."""

    def __init__(self, fail=()):
        self.fail = list(fail)
        self.kept, self.asked = {}, []

    def put(self, name, data):
        self.asked.append(name)
        if self.fail and (error := self.fail.pop(0)):
            raise error
        if name in self.kept:
            raise storage.Taken
        self.kept[name] = data

    def get(self, name):
        return self.kept[name]


class TakingAwayTests(Elsewhere, BunnyTestCase):
    def test_only_the_save_that_takes_a_grant_away_is_noted(self):
        grant = granted(a_person(), tag="Committer")
        take_away(grant, by=SYSTEM)
        Removal.objects.all().delete()
        # A rule refuses these today. Were it ever to let one through, neither takes it away.
        with mock.patch("core.save._checks", []):
            change(grant, removed_at=grant.removed_at - datetime.timedelta(days=1))
            change(grant, removed_at=None)
        self.assertEqual(rows(), [])


class SendingTests(Elsewhere, BunnyTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.person = a_person()

    def stand(self, *fail):
        stand = Stand(fail)
        os.environ["BUNNY_REMOVALS"] = "folder:/made-up"
        self.enterContext(mock.patch.object(storage, "open_storage", return_value=stand))
        return stand

    def removals_waiting(self, count):
        for n in range(count):
            save(Delete(a_role(f"Role {n}")), by=SYSTEM)

    def test_it_is_sent_as_soon_as_the_save_is_done(self):
        folder = self.to_folder()
        role = a_role()
        self.assertEqual(list(folder.iterdir()), [])
        save(Delete(role), by=SYSTEM)
        row = Removal.objects.get()
        self.assertIsNotNone(row.sent_at)
        name = f"{row.made_at:%Y/%m}/{row.id}.json"
        self.assertEqual(list(self.stored()), [name])
        self.assertEqual(
            json.loads(self.stored()[name]),
            {
                "version": 1,
                "id": str(row.id),
                "what": "deleted",
                "record_kind": "role",
                "record_id": str(role.pk),
                "person_id": None,
                "names": [],
                "change_id": str(row.change_id),
                "made_at": row.made_at.isoformat(),
            },
        )

    def test_it_is_not_sent_before_the_whole_transaction_is_done(self):
        self.to_folder()
        with transaction.atomic():
            save(Delete(a_role()), by=SYSTEM)
            self.assertEqual(self.stored(), {})
        self.assertEqual(len(self.stored()), 1)

    def test_entries_hold_ids_only(self):
        self.to_folder()
        role = a_role("Made Up Role Name")
        grant = granted(self.person, role=role)
        save(Create(Authenticator(person=self.person, secret="made-up-secret")), by=SYSTEM)
        take_away(grant, by=SYSTEM)
        change(role, tags=[])
        hashed = Person.all_objects.get(pk=self.person.pk).password
        reset_sign_in(self.person, SYSTEM)
        after = Person.all_objects.get(pk=self.person.pk).password
        save(Purge(self.person, ("name", "email")), by=SYSTEM)
        save(Delete(self.person), Delete(role), by=SYSTEM)

        entries = self.stored()
        self.assertEqual(len(entries), Removal.objects.count())
        self.assertGreater(len(entries), 6)
        for data in entries.values():
            self.assertEqual(
                sorted(json.loads(data)),
                [
                    "change_id", "id", "made_at", "names", "person_id", "record_id",
                    "record_kind", "version", "what",
                ],
            )
            for value in (EMAIL, NAME, "Made Up Role Name", "made-up-secret", hashed, after):
                self.assertNotIn(value.encode(), data)

    def test_waiting_ones_are_sent_later_and_only_once(self):
        os.environ["BUNNY_REMOVALS"] = f"folder:{self.folder}/list"  # not there yet
        with self.assertLogs("operations.removals", "WARNING"):
            self.removals_waiting(2)
        with self.assertLogs("operations.removals", "WARNING"):
            self.assertEqual(removals.send_waiting(), (0, 2))
        self.to_folder()
        self.assertEqual(removals.send_waiting(), (2, 0))
        self.assertEqual(removals.send_waiting(), (0, 0))
        self.assertEqual(len(self.stored()), 2)
        self.assertFalse(Removal.objects.filter(sent_at=None).exists())

    def test_an_entry_that_is_there_already_counts_if_it_is_the_same(self):
        folder = self.to_folder()
        del os.environ["BUNNY_REMOVALS"]
        self.removals_waiting(1)
        row = Removal.objects.get()
        store = storage.open_storage(f"folder:{folder}")
        store.put(removals.entry_name(row), removals.entry_data(row))
        self.to_folder()
        self.assertEqual(removals.send_waiting(), (1, 0))

    def test_an_entry_that_is_there_already_and_differs_is_left_and_waits(self):
        folder = self.to_folder()
        del os.environ["BUNNY_REMOVALS"]
        self.removals_waiting(2)
        first, second = Removal.objects.order_by("made_at")
        store = storage.open_storage(f"folder:{folder}")
        store.put(removals.entry_name(first), b'{"someone": "else"}')
        self.to_folder()
        with self.assertLogs("operations.removals", "ERROR") as logged:
            self.assertEqual(removals.send_waiting(), (1, 1))
        self.assertIn(removals.entry_name(first), logged.output[0])
        self.assertEqual(store.get(removals.entry_name(first)), b'{"someone": "else"}')
        self.assertIsNone(Removal.objects.get(pk=first.pk).sent_at)
        self.assertIsNotNone(Removal.objects.get(pk=second.pk).sent_at)

    def test_one_that_is_refused_does_not_stop_the_others(self):
        self.removals_waiting(3)
        stand = self.stand(storage.Refused("ConditionalRequestConflict"))
        with self.assertLogs("operations.removals", "WARNING"):
            self.assertEqual(removals.send_waiting(), (2, 1))
        self.assertEqual(len(stand.asked), 3)

    def test_storage_that_cannot_be_reached_is_asked_once(self):
        self.removals_waiting(3)
        stand = self.stand(storage.Unreachable("no"), storage.Unreachable("no"))
        with self.assertLogs("operations.removals", "WARNING"):
            self.assertEqual(removals.send_waiting(), (0, 3))
        self.assertEqual(len(stand.asked), 1)

    def test_one_run_does_not_go_on_for_ever(self):
        self.removals_waiting(3)
        stand = self.stand()
        self.enterContext(mock.patch.object(removals, "RUN_SECONDS", 0))
        self.assertEqual(removals.send_waiting(), (0, 3))
        self.assertEqual(stand.asked, [])

    def test_a_practice_server_never_sends(self):
        self.to_folder()
        os.environ["BUNNY_PRACTICE"] = "1"
        save(Delete(a_role()), by=SYSTEM)
        self.assertEqual(removals.send_waiting(), (0, 1))
        self.assertEqual(self.stored(), {})

        del os.environ["BUNNY_REMOVALS"]
        os.environ["BUNNY_REMOVALS_BUCKET"] = BUCKET
        self.assertIsNone(removals.destination())
        with mock.patch.object(storage, "open_storage") as opened:
            self.assertEqual(removals.send_waiting(), (0, 1))
        opened.assert_not_called()

    def test_where_the_list_is(self):
        self.assertIsNone(removals.destination())
        os.environ["BUNNY_REMOVALS_BUCKET"] = BUCKET
        self.assertEqual(removals.destination(), f"s3://{BUCKET}")
        os.environ["BUNNY_REMOVALS"] = "folder:/made-up"
        self.assertEqual(removals.destination(), "folder:/made-up")
        del os.environ["BUNNY_REMOVALS"]
        os.environ["BUNNY_REMOVALS_BUCKET"] = "Not A Bucket"
        self.assertRaisesMessage(ValueError, "Not A Bucket", removals.destination)

    def test_a_bad_setting_does_not_stop_a_removal(self):
        role = a_role()
        os.environ["BUNNY_REMOVALS"] = "somewhere"
        with self.assertLogs("django", "ERROR"):
            save(Delete(role), by=SYSTEM)
        self.assertTrue(Role.all_objects.get(pk=role.pk).deleted)
        self.assertIsNone(Removal.objects.get().sent_at)

    def test_nothing_waiting_asks_nothing(self):
        os.environ["BUNNY_REMOVALS_BUCKET"] = BUCKET
        with mock.patch.object(storage, "open_storage") as opened:
            self.assertEqual(removals.send_waiting(), (0, 0))
            save(Create(Role(name="Scribes")), by=SYSTEM)
        opened.assert_not_called()

    def test_several_removals_in_one_go_are_waited_for_once(self):
        hung = threading.Event()
        self.addCleanup(hung.set)

        class Hung(Stand):
            def put(self, name, data):
                hung.wait(10)
                super().put(name, data)

        stand = Hung()
        os.environ["BUNNY_REMOVALS"] = "folder:/made-up"
        self.enterContext(mock.patch.object(storage, "open_storage", return_value=stand))
        self.enterContext(mock.patch.object(removals, "PAGE_WAIT_SECONDS", 0.5))
        roles = [a_role("One"), a_role("Two"), a_role("Three")]
        began = time.monotonic()
        with transaction.atomic():
            for role in roles:
                save(Delete(role), by=SYSTEM)
        self.assertLess(time.monotonic() - began, 1.4)
        self.assertEqual(Removal.objects.filter(sent_at=None).count(), 3)
        # The one that got through late is found there, and counted then.
        hung.set()
        deadline = time.monotonic() + 5
        while not stand.kept and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(removals.send_waiting(), (3, 0))
        self.assertEqual(len(stand.kept), 3)

    def test_a_slow_send_starts_nothing_more_once_the_page_has_gone_on(self):
        # Else it would go on through a long list, while the timer sends the same.
        hung = threading.Event()
        self.addCleanup(hung.set)

        class Hung(Stand):
            def put(self, name, data):
                hung.wait(10)
                super().put(name, data)

        stand = Hung()
        os.environ["BUNNY_REMOVALS"] = "folder:/made-up"
        self.enterContext(mock.patch.object(storage, "open_storage", return_value=stand))
        self.enterContext(mock.patch.object(removals, "PAGE_WAIT_SECONDS", 0.2))
        roles = [a_role("One"), a_role("Two"), a_role("Three")]
        with transaction.atomic():
            for role in roles:
                save(Delete(role), by=SYSTEM)
        before = threading.enumerate()
        hung.set()
        for thread in before:
            if thread is not threading.current_thread():
                thread.join(5)
        self.assertEqual(len(stand.asked), 1)

    def test_the_command(self):
        def run():
            said = StringIO()
            call_command("send_removals", stdout=said)
            return said.getvalue()

        self.assertEqual(run(), "")
        self.removals_waiting(2)
        self.assertEqual(run(), "Sent 0. 2 still waiting.\n")
        self.to_folder()
        self.assertEqual(run(), "Sent 2. 0 still waiting.\n")
        os.environ["BUNNY_REMOVALS"] = "somewhere"
        Removal.objects.update(sent_at=None)
        with self.assertRaisesMessage(CommandError, "BUNNY_REMOVALS"):
            run()


class PageTests(Elsewhere, Screens, BunnyTransactionTestCase):
    def test_unreachable_storage_does_not_stop_the_removal(self):
        listener = Listener()
        self.addCleanup(listener.close)
        os.environ["AWS_ENDPOINT_URL"] = f"http://127.0.0.1:{listener.port}"
        os.environ["BUNNY_REMOVALS_BUCKET"] = BUCKET
        grant = granted(self.bea, tag="Committer")
        address = person_at(self.bea, f"take-away/{grant.pk}/")
        warning = self.browser.post(address)
        began = time.monotonic()
        with self.assertLogs("operations.removals", "WARNING"):
            response = self.confirm(warning)
        self.assertLess(time.monotonic() - began, 5)
        self.assert_done(response, person_at(self.bea))
        self.assertIsNotNone(Grant.objects.get(pk=grant.pk).removed_at)
        self.assertIsNone(Removal.objects.get().sent_at)
        self.assertTrue(listener.held)  # it was tried
