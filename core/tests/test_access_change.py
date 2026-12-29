"""The access-change warning: who would gain or lose what, and confirming that change."""

import datetime
import time
import uuid
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.access_change import (
    LASTS,
    AccessChange,
    fingerprint,
    preview,
    read_confirmation,
    records_stand,
    sign_confirmation,
)
from core.grants import give, tags_by_person, tags_of, take_away
from core.models import AwaitingMerge, Change, Grant, PartVersion, Role, RootLogEntry
from core.save import SYSTEM, Create, Delete, Refusal, Update, save, versions
from core.tags import TAGS
from core.testing import BunnyTestCase
from core.tests.helpers import ada, make_person, root_mode


def make_role(name, *tags):
    role = Role(name=name, tags=list(tags))
    save(Create(role), by=ada)
    return role


def set_tags(role, *tags, by=ada):
    """A change for `preview`: it loads the Role afresh, as such a change must."""

    def change():
        fresh = Role.all_objects.get(pk=role.pk)
        save(Update(fresh, {"tags": list(tags)}, versions(fresh)), by=by)

    return change


def names(tags):
    return [tag.name for tag in tags]


def told(changes):
    """person ID -> (the names of the tags gained, of those lost)."""
    return {each.person_id: (names(each.gained), names(each.lost)) for each in changes}


def everything():
    """All that a change could leave behind."""
    tables = (Role.all_objects, Grant.all_objects, AwaitingMerge.all_objects)
    return (
        [list(table.order_by("pk").values()) for table in tables],
        list(Change.objects.values()),
        list(PartVersion.objects.order_by("pk").values()),
        list(RootLogEntry.objects.values()),
    )


class PreviewTests(BunnyTestCase):
    def setUp(self):
        self.bea, self.cat, self.dan = make_person(), make_person(), make_person()
        self.plot = make_role("Writers", "Committer", "LetterReader")
        for person in (self.bea, self.cat):
            give(person.pk, role=self.plot, by=ada)

    def test_preview_saves_nothing(self):
        before = everything()
        changes = preview(set_tags(self.plot, "CheckIn", by=root_mode))
        self.assertEqual(len(changes), 2)  # it really ran
        self.assertEqual(everything(), before)

    def test_preview_leaves_no_new_record(self):
        before = everything()

        def change():
            role = Role(name="Door", tags=["CheckIn"])
            save(Create(role), by=ada)
            give(self.dan.pk, role=role, by=ada)

        self.assertEqual(told(preview(change)), {self.dan.pk: (["CheckIn"], [])})
        self.assertEqual(everything(), before)

    def test_role_edit_lists_every_holder_affected(self):
        changes = preview(set_tags(self.plot, "CheckIn", "LetterReader"))
        self.assertEqual(
            told(changes),
            {person.pk: (["CheckIn"], ["Committer"]) for person in (self.bea, self.cat)},
        )
        self.assertIsInstance(changes[0], AccessChange)
        self.assertEqual(changes[0].gained, (TAGS["CheckIn"],))
        self.assertEqual(changes[0].lost, (TAGS["Committer"],))

    def test_tags_are_listed_in_the_order_of_the_registry(self):
        gained = preview(set_tags(self.plot, "EventHost", "CheckIn", "Staff"))[0].gained
        self.assertEqual(names(gained), ["Staff", "CheckIn", "EventHost"])

    def test_a_tag_still_held_another_way_is_not_shown_as_lost(self):
        give(self.bea.pk, tag="Committer", by=ada)
        give(self.cat.pk, role=make_role("Readers", "LetterReader"), by=ada)
        self.assertEqual(
            told(preview(set_tags(self.plot))),
            {
                self.bea.pk: ([], ["LetterReader"]),
                self.cat.pk: ([], ["Committer"]),
            },
        )

    def test_someone_whose_tags_stay_the_same_is_left_out(self):
        for person in (self.bea, self.cat):
            give(person.pk, tag="Committer", by=ada)
            give(person.pk, tag="LetterReader", by=ada)
        self.assertEqual(preview(set_tags(self.plot)), ())

    def test_a_deleted_account_is_left_out(self):
        save(Delete(self.cat), by=SYSTEM)
        self.assertEqual(list(told(preview(set_tags(self.plot)))), [self.bea.pk])

    def test_deleting_a_role_takes_what_it_gave(self):
        def change():
            save(Delete(Role.all_objects.get(pk=self.plot.pk)), by=ada)

        self.assertEqual(
            told(preview(change))[self.bea.pk], ([], ["Committer", "LetterReader"])
        )

    def test_a_refusal_is_passed_on_and_nothing_is_left(self):
        before = everything()
        with self.assertRaisesMessage(Refusal, "A Role can never include root."):
            preview(set_tags(self.plot, "root"))
        self.assertEqual(everything(), before)

    def test_there_is_no_query_for_each_person(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                preview(lambda: None)
            return len(queries)

        few = count()
        for _ in range(8):
            give(make_person().pk, role=self.plot, by=ada)
        self.assertEqual(count(), few)

    def test_everyones_tags_are_as_tags_of_has_them(self):
        give(self.bea.pk, tag="CheckIn", by=ada)
        gone = give(self.cat.pk, tag="KitchenReader", by=ada)
        take_away(gone, by=ada)
        give(self.dan.pk, role=make_role("Gone", "BanViewer"), by=ada)
        save(Delete(Role.objects.get(name="Gone")), by=ada)
        found = tags_by_person()
        for person in (self.bea, self.cat, self.dan, make_person()):
            self.assertEqual(found.get(person.pk, frozenset()), tags_of(person.pk))


class FingerprintTests(BunnyTestCase):
    def setUp(self):
        self.bea = make_person()
        self.plot = make_role("Writers", "Committer")
        self.grant = give(self.bea.pk, role=self.plot, by=ada)

    def test_it_stays_while_nothing_behind_it_changes(self):
        first = fingerprint(preview(set_tags(self.plot, "CheckIn")))
        self.assertEqual(fingerprint(preview(set_tags(self.plot, "CheckIn"))), first)

    def test_it_changes_with_any_role_or_grant(self):
        seen = [fingerprint(())]
        other = make_role("Door")
        seen.append(fingerprint(()))
        save(Update(other, {"name": "Gate"}, versions(other)), by=ada)
        seen.append(fingerprint(()))
        save(Delete(other), by=ada)
        seen.append(fingerprint(()))
        give(make_person().pk, tag="CheckIn", by=ada)
        seen.append(fingerprint(()))
        take_away(self.grant, by=ada)
        seen.append(fingerprint(()))
        self.assertEqual(len(set(seen)), len(seen))

    def test_it_tells_a_change_to_a_role_or_grant_from_one_elsewhere(self):
        then = fingerprint(preview(set_tags(self.plot, "CheckIn")))
        save(Delete(self.bea), by=SYSTEM)
        self.assertTrue(records_stand(then))
        make_role("Door")
        self.assertFalse(records_stand(then))

    def test_it_changes_with_what_the_change_would_do(self):
        first = fingerprint(preview(set_tags(self.plot, "CheckIn")))
        # An account deleted: no Role or grant changed, only what would happen.
        save(Delete(self.bea), by=SYSTEM)
        self.assertNotEqual(fingerprint(preview(set_tags(self.plot, "CheckIn"))), first)


class ConfirmationTests(BunnyTestCase):
    by = uuid.uuid4()
    data = {"values": {"tags": ["CheckIn"]}}

    def token(self, name="role.edit:1"):
        return sign_confirmation(name, self.data, by=self.by, fingerprint="abc")

    def test_it_says_what_was_asked_for(self):
        found = read_confirmation(self.token(), "role.edit:1", by=self.by)
        self.assertEqual((found.data, found.fingerprint, found.expired), (self.data, "abc", False))

    def test_it_cannot_be_altered(self):
        token = self.token()
        for altered in (
            token[:-1] + ("A" if token[-1] != "A" else "B"),
            "x" + token,
            token.replace(":", "", 1),
            "",
            "é",
        ):
            with self.subTest(altered=altered[:12]):
                self.assertIsNone(read_confirmation(altered, "role.edit:1", by=self.by))

    def test_it_is_for_one_person(self):
        self.assertIsNone(read_confirmation(self.token(), "role.edit:1", by=uuid.uuid4()))

    def test_it_is_for_one_change_of_one_thing(self):
        for name in ("role.edit:2", "role.delete:1"):
            with self.subTest(name):
                self.assertIsNone(read_confirmation(self.token(), name, by=self.by))

    def test_it_does_not_last(self):
        token = self.token()
        self.assertEqual(LASTS, datetime.timedelta(minutes=10))
        lasts = LASTS.total_seconds()
        for seconds, expired in ((lasts - 5, False), (lasts + 5, True)):
            later = time.time() + seconds
            with mock.patch("django.core.signing.time.time", return_value=later):
                found = read_confirmation(token, "role.edit:1", by=self.by)
            self.assertEqual(found.expired, expired, seconds)
