import datetime
import uuid

from django.utils import timezone

from core.access_change import preview
from core.grants import (
    give,
    remove_all_staff_access,
    root_holder_ids,
    root_limits,
    tags_at,
    tags_of,
    take_away,
)
from core.models import Change, Grant, Role
from core.records import writing
from core.save import (
    SYSTEM,
    Actor,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    save,
    versions,
)
from core.testing import BunnyTestCase
from core.tests.helpers import ada, make_person, moment, on, root_mode

TICK = datetime.timedelta(microseconds=1)


def make_role(name, *tags):
    role = Role(name=name, tags=list(tags))
    save(Create(role), by=ada)
    return role


def edit(role, **values):
    save(Update(role, values, versions(role)), by=ada)


def stored(grant):
    return Grant.all_objects.get(pk=grant.pk)


def removed(grant, by, when=None):
    """A removal written directly, as take_away would write it: the operation and its time."""
    when = when or timezone.now()
    return Update(grant, {"removed_at": when, "removed_by": by.person_id}), when


def everything():
    return (
        list(Grant.all_objects.order_by("pk").values()),
        list(Change.objects.values_list("id", flat=True)),
    )


class GrantTestCase(BunnyTestCase):
    def assert_refused(self, message, attempt):
        before = everything()
        with self.assertRaisesMessage(Refusal, message):
            attempt()
        self.assertEqual(everything(), before)


class TagTests(GrantTestCase):
    def setUp(self):
        self.person = make_person()
        self.plot = make_role("Plot", "Committer", "LetterReader")
        self.door = make_role("Door", "CheckIn", "LetterReader")

    def give(self, **what):
        return give(self.person.pk, by=ada, **what)

    def tags(self):
        return tags_of(self.person.pk)

    def test_someone_with_no_grants_has_no_tags(self):
        self.assertEqual(self.tags(), frozenset())
        self.assertEqual(tags_of(uuid.uuid4()), frozenset())

    def test_tags_come_from_roles_and_single_tags(self):
        self.give(role=self.plot)
        self.give(tag="KitchenReader")
        self.assertEqual(self.tags(), {"Committer", "LetterReader", "KitchenReader"})

    def test_losing_one_role_keeps_a_tag_the_other_gives(self):
        plot = self.give(role=self.plot)
        self.give(role=self.door)
        take_away(plot, ada)
        self.assertEqual(self.tags(), {"CheckIn", "LetterReader"})

    def test_editing_a_role_changes_every_holder(self):
        other = make_person()
        self.give(role=self.plot)
        give(other.pk, role=self.plot, by=ada)
        edit(self.plot, tags=["WikiPublisher"])
        self.assertEqual((self.tags(), tags_of(other.pk)), ({"WikiPublisher"},) * 2)

    def test_deleting_a_role_removes_its_tags_from_holders(self):
        self.give(role=self.plot)
        self.give(role=self.door)
        save(Delete(self.plot), by=ada)
        self.assertEqual(self.tags(), {"CheckIn", "LetterReader"})
        save(Restore(self.plot), by=ada)
        self.assertEqual(self.tags(), {"CheckIn", "LetterReader", "Committer"})

    def test_a_deleted_person_has_no_tags(self):
        self.give(role=self.plot)
        save(Delete(self.person), by=ada)
        self.assertEqual(self.tags(), frozenset())

    def test_giving_the_same_thing_twice_changes_nothing(self):
        for what in ({"role": self.plot}, {"tag": "Staff"}):
            with self.subTest(what):
                first = self.give(**what)
                before = everything()
                self.assertEqual(self.give(**what), first)
                self.assertEqual(everything(), before)

    def test_it_can_be_given_again_after_it_was_taken_away(self):
        first = self.give(tag="Staff")
        take_away(first, ada)
        second = self.give(tag="Staff")
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(self.tags(), {"Staff"})

    def test_old_grants_are_kept(self):
        with on(1):
            grant = self.give(tag="Staff")
        with on(3):
            take_away(grant, ada)
        kept = stored(grant)
        self.assertEqual(
            (kept.created_by, kept.created_at), (ada.person_id, moment(1))
        )
        self.assertEqual((kept.removed_by, kept.removed_at), (ada.person_id, moment(3)))
        self.assertFalse(kept.deleted)
        self.assertEqual((grant.removed_by, grant.removed_at), (ada.person_id, moment(3)))

    def test_taking_away_twice_changes_nothing(self):
        grant = self.give(tag="Staff")
        take_away(grant, ada)
        before = everything()
        take_away(grant, SYSTEM)
        self.assertEqual(everything(), before)

    def test_taking_away_takes_effect_even_if_the_grant_is_dated_ahead(self):
        grant = Grant(person_id=self.person.pk, tag="Staff")
        save(Create(grant), by=ada, made_at=timezone.now() + datetime.timedelta(seconds=20))
        take_away(grant, ada)
        self.assertIsNotNone(stored(grant).removed_at)
        self.assertEqual(self.tags(), frozenset())

    def test_remove_all_staff_access_takes_everything_else(self):
        self.give(role=self.plot)
        self.give(tag="Staff")
        give(self.person.pk, tag="root", by=root_mode)
        other = make_person()
        give(other.pk, tag="Staff", by=ada)
        remove_all_staff_access(self.person.pk, ada)
        self.assertEqual((self.tags(), tags_of(other.pk)), ({"root"}, {"Staff"}))
        removed = Grant.objects.filter(removed_at__isnull=False)
        self.assertEqual({grant.removed_by for grant in removed}, {ada.person_id})
        last = Change.objects.last().action_id  # all in one action
        self.assertEqual(Change.objects.filter(action_id=last).count(), 4)

    def test_remove_all_staff_access_from_someone_with_none_changes_nothing(self):
        before = everything()
        remove_all_staff_access(self.person.pk, ada)
        self.assertEqual(everything(), before)

    def test_changes_to_grants_are_always_logged(self):
        take_away(self.give(tag="Staff"), ada)
        lines = Change.objects.filter(record_kind="grant")
        self.assertTrue(all(line.always_logged for line in lines))


class GrantRuleTests(GrantTestCase):
    def setUp(self):
        self.person = make_person()
        self.plot = make_role("Plot", "Committer")

    def create(self, **values):
        values.setdefault("person_id", self.person.pk)
        return lambda: save(Create(Grant(**values)), by=SYSTEM)

    def test_a_grant_is_a_role_or_a_tag_and_not_both(self):
        for values in ({}, {"role": self.plot, "tag": "Staff"}):
            with self.subTest(values):
                self.assert_refused("either a Role or a single tag", self.create(**values))

    def test_give_needs_a_role_or_a_tag_and_not_both(self):
        for values in ({}, {"role": self.plot, "tag": "Staff"}):
            with self.subTest(values), self.assertRaises(ValueError):
                give(self.person.pk, by=ada, **values)

    def test_unknown_tags_are_refused(self):
        for tag in ("Wizard", "staff"):
            with self.subTest(tag):
                self.assert_refused("isn't a tag", self.create(tag=tag))
                self.assert_refused("isn't a tag", lambda: give(self.person.pk, tag=tag, by=ada))

    def test_nothing_is_given_to_an_account_that_is_not_there(self):
        nobody = uuid.uuid4()
        self.assert_refused("account", self.create(person_id=nobody, tag="Staff"))
        self.assert_refused("account", lambda: give(nobody, tag="Staff", by=ada))

    def test_nothing_is_given_to_a_deleted_account(self):
        give(self.person.pk, tag="Staff", by=ada)
        save(Delete(self.person), by=ada)
        # Not even what it had: that would not take effect either.
        for tag in ("Staff", "CheckIn"):
            with self.subTest(tag):
                self.assert_refused("account", lambda: give(self.person.pk, tag=tag, by=ada))
        self.assert_refused("account", self.create(tag="CheckIn"))

    def test_a_deleted_role_is_not_given(self):
        give(self.person.pk, role=self.plot, by=ada)
        stale = Role.objects.get(pk=self.plot.pk)  # the caller's object doesn't know
        save(Delete(self.plot), by=ada)
        other = make_person()
        for person in (self.person, other):
            with self.subTest(person):
                self.assert_refused("Role", lambda: give(person.pk, role=stale, by=ada))
        self.assert_refused("Role", self.create(person_id=other.pk, role=stale))

    def test_a_role_that_is_not_there_is_not_given(self):
        missing = Role(name="Never saved")
        self.assert_refused("Role", lambda: give(self.person.pk, role=missing, by=ada))
        self.assert_refused("Role", self.create(role_id=uuid.uuid4()))

    def test_ids_are_not_quoted(self):
        text = "ada@example.org"
        for attempt in (
            lambda: give(text, tag="Staff", by=ada),
            lambda: tags_of(text),
            lambda: tags_at(text, timezone.now()),
            lambda: remove_all_staff_access(text, ada),
        ):
            with self.assertRaises(ValueError) as e:
                attempt()
            self.assertNotIn(text, str(e.exception))

    def test_who_and_what_a_grant_is_for_never_changes(self):
        grant = give(self.person.pk, tag="Staff", by=ada)
        held = give(self.person.pk, role=self.plot, by=ada)
        other = make_person()
        for record, values in (
            (grant, {"tag": "CheckIn"}),
            (grant, {"tag": "root"}),
            (grant, {"person": other.pk}),
            (held, {"role": make_role("Door").pk}),
        ):
            with self.subTest(values):
                update = Update(record, values, versions(record))
                self.assert_refused("can't be changed", lambda: save(update, by=root_mode))
        purge = Purge(grant, ("tag",))
        self.assert_refused("can't be changed", lambda: save(purge, by=SYSTEM))

    def test_a_removed_grant_stays_removed(self):
        grant = give(self.person.pk, tag="Staff", by=ada)
        take_away(grant, ada)
        for op in (
            Update(grant, {"removed_at": None, "removed_by": None}),
            Purge(grant, ("removed_at",)),
        ):
            with self.subTest(op):
                self.assert_refused("give it again", lambda: save(op, by=root_mode))

    # tags_at goes by when a grant was taken away, so that can't be made up.

    def test_a_new_grant_is_not_already_taken_away(self):
        later = timezone.now() + datetime.timedelta(days=365)
        for tag in ("root", "Staff"):  # not in force, so it would slip past the root rules
            with self.subTest(tag):
                self.assert_refused("already", self.create(tag=tag, removed_at=later))

    def test_when_and_by_whom_it_was_taken_away_never_changes(self):
        grant = give(self.person.pk, tag="Staff", by=ada)
        take_away(grant, ada)
        later = timezone.now() + datetime.timedelta(days=365)
        for values in ({"removed_at": later}, {"removed_by": uuid.uuid4()}):
            with self.subTest(values):
                update = Update(grant, values)
                self.assert_refused("give it again", lambda: save(update, by=root_mode))

    def test_nothing_is_taken_away_at_a_time_in_the_future(self):
        grant = give(self.person.pk, tag="Staff", by=ada)
        update, later = removed(grant, ada, timezone.now() + datetime.timedelta(minutes=5))
        self.assert_refused("future", lambda: save(update, by=ada, made_at=later))
        self.assert_refused("at the time", lambda: save(update, by=ada))

    def test_a_removal_says_truthfully_when_it_was_made_and_by_whom(self):
        with on(1):
            grant = give(self.person.pk, tag="Staff", by=ada)
        now = moment(6)
        with on(6):
            for values, made_at in (
                ({"removed_at": moment(2), "removed_by": ada.person_id}, None),  # dated back
                ({"removed_at": moment(2), "removed_by": ada.person_id}, moment(3)),
                ({"removed_at": now, "removed_by": uuid.uuid4()}, now),  # in another's name
                ({"removed_at": now, "removed_by": None}, now),  # as the program
            ):
                with self.subTest(values=values, made_at=made_at):
                    update = Update(grant, values)
                    self.assert_refused(
                        "at the time", lambda: save(update, by=ada, made_at=made_at)
                    )

    def test_a_late_removal_dated_when_it_was_made_is_accepted(self):
        with on(1):
            grant = give(self.person.pk, tag="Staff", by=ada)
        with on(6):
            update, made_at = removed(grant, ada, moment(3))
            done = save(update, by=ada, made_at=made_at)
        self.assertEqual(done.superseded, ())
        self.assertEqual(stored(grant).removed_at, moment(3))
        self.assertEqual(tags_at(self.person.pk, moment(2)), {"Staff"})
        self.assertEqual(tags_at(self.person.pk, moment(4)), frozenset())

    def test_nothing_gets_in_the_way_of_a_removal_that_arrives_late(self):
        with on(1):
            staff = give(self.person.pk, tag="Staff", by=ada)
            root, *_ = [give(make_person().pk, tag="root", by=SYSTEM) for _ in range(3)]
        for grant, remover in ((staff, ada), (root, root_mode)):
            with self.subTest(grant.tag), on(8):
                by_name, at_now = uuid.uuid4(), timezone.now()
                for ops in (
                    (Update(grant, {"removed_by": by_name}),),  # on its own
                    # Set and put back: nothing is different, but each makes a newer version.
                    (
                        Update(grant, {"removed_by": by_name}),
                        Update(grant, {"removed_by": None}),
                    ),
                    (
                        Update(grant, {"removed_at": at_now}),
                        Update(grant, {"removed_at": None}),
                    ),
                    (Purge(grant, ("removed_by",)),),  # empty already, but a newer version
                    (Purge(grant, ("removed_at",)),),
                ):
                    with self.subTest(ops=ops):
                        self.assert_refused("recorded together", lambda: save(*ops, by=ada))
                update, made_at = removed(grant, remover, moment(3))
                done = save(update, by=remover, made_at=made_at)
                self.assertEqual(done.superseded, ())
                self.assertEqual(stored(grant).removed_at, moment(3))

    def test_nothing_is_taken_away_before_it_was_given(self):
        with on(3):
            grant = give(self.person.pk, tag="Staff", by=ada)
        with on(8):
            long_ago = moment(1) - datetime.timedelta(days=400)
            update = Update(grant, {"removed_at": long_ago})
            self.assert_refused("before it was given", lambda: save(update, by=ada))
            # Dated then, it is older than the grant, so it changes nothing.
            update, made_at = removed(grant, ada, moment(1))
            self.assertEqual(len(save(update, by=ada, made_at=made_at).superseded), 2)
            self.assertIsNone(stored(grant).removed_at)
            # Not even where a purge in the same action would let it through as not late.
            purge = Purge(grant, ("removed_at", "removed_by"))
            self.assert_refused(
                "before it was given",
                lambda: save(purge, update, by=ada, made_at=made_at),
            )

    def test_take_away_removes_every_grant_in_force_for_the_same_thing(self):
        for what in ({"tag": "Staff"}, {"role": self.plot}):
            with self.subTest(what):
                one, two = (Grant(person_id=self.person.pk, **what) for _ in range(2))
                save(Create(one), Create(two), by=ada)
                other = give(self.person.pk, tag="CheckIn", by=ada)
                take_away(one, ada)
                self.assertEqual(tags_of(self.person.pk), {"CheckIn"})
                removals = {
                    (grant.removed_by, grant.removed_at) for grant in (stored(one), stored(two))
                }
                self.assertEqual(removals, {(ada.person_id, one.removed_at)})  # one action
                self.assertIsNone(stored(other).removed_at)

    def test_take_away_of_a_grant_removed_before_still_takes_the_thing_away(self):
        first = give(self.person.pk, tag="Staff", by=ada)
        take_away(first, ada)
        second = give(self.person.pk, tag="Staff", by=ada)
        take_away(first, ada)
        self.assertEqual(tags_of(self.person.pk), frozenset())
        self.assertIsNotNone(stored(second).removed_at)


class RootTests(GrantTestCase):
    def setUp(self):
        self.people = [make_person() for _ in range(5)]
        self.holder = Actor(self.people[0].pk)  # holds root, and is not in root mode

    def give_root(self, count):
        return [give(person.pk, tag="root", by=SYSTEM) for person in self.people[:count]]

    def holders(self):
        return root_holder_ids()

    def ids(self, *numbers):
        return {self.people[number].pk for number in numbers}

    def test_the_limits_are_two_and_four(self):
        self.assertEqual(root_limits(), (2, 4))

    def test_holders_are_those_with_root_in_force(self):
        first, second, third = self.give_root(3)
        take_away(first, root_mode)
        give(self.people[3].pk, tag="Staff", by=ada)
        self.assertEqual(self.holders(), self.ids(1, 2))
        self.assertEqual(tags_of(self.people[1].pk), {"root"})

    def test_root_is_given_only_from_root_mode_or_by_the_system(self):
        for by in (SYSTEM, root_mode):
            with self.subTest(by=by):
                grant = give(self.people[len(self.holders())].pk, tag="root", by=by)
                self.assertEqual(stored(grant).created_by, by.person_id)
        third = self.people[2].pk
        for by in (ada, self.holder):
            with self.subTest(by=by):
                self.assert_refused("root mode", lambda: give(third, tag="root", by=by))
                create = Create(Grant(person_id=third, tag="root"))
                self.assert_refused("root mode", lambda: save(create, by=by))

    def test_root_is_taken_away_only_from_root_mode_or_by_the_system(self):
        grants = self.give_root(4)
        update, made_at = removed(grants[0], self.holder)
        for attempt in (
            lambda: take_away(grants[0], self.holder),
            lambda: save(update, by=self.holder, made_at=made_at),
            lambda: save(Delete(grants[0]), by=self.holder),
        ):
            self.assert_refused("root mode", attempt)
        take_away(grants[0], root_mode)
        save(Delete(grants[1]), by=SYSTEM)
        self.assertEqual(self.holders(), self.ids(2, 3))

    def test_recording_a_removal_of_root_needs_root_mode_even_if_not_in_force(self):
        with on(1):
            grants = self.give_root(3)
        with on(5):
            save(Delete(grants[0]), by=root_mode)
        with on(8):
            update, made_at = removed(grants[0], ada, moment(6))
            for attempt in (
                lambda: take_away(grants[0], ada),
                lambda: save(update, by=ada, made_at=made_at),
                lambda: save(Update(grants[0], {"removed_at": moment(1)}), by=ada),
            ):
                self.assert_refused("root mode", attempt)
            self.assertEqual(tags_at(self.people[0].pk, moment(3)), {"root"})
            take_away(grants[0], root_mode)
        self.assertEqual(stored(grants[0]).removed_by, root_mode.person_id)

    def test_deleting_and_restoring_a_root_grant_needs_root_mode_even_if_not_in_force(self):
        with on(1):
            grants = self.give_root(3)
        with on(3):
            save(Delete(grants[0]), by=root_mode)
        with on(5):
            take_away(grants[0], root_mode)
        with on(8):
            # Dated back, either would change what tags_at says about days 3 to 5.
            for op in (Restore(grants[0]), Delete(grants[0])):
                with self.subTest(op):
                    later = moment(3) + datetime.timedelta(seconds=1)
                    self.assert_refused("root mode", lambda: save(op, by=ada, made_at=later))
            self.assertEqual(tags_at(self.people[0].pk, moment(4)), frozenset())
            save(Restore(grants[0]), by=root_mode)

    def test_take_away_removes_every_root_grant_of_that_person(self):
        first, *_ = self.give_root(3)
        save(Delete(first), by=root_mode)
        again = give(self.people[0].pk, tag="root", by=root_mode)
        save(Restore(first), by=root_mode)  # two in force now
        self.assert_refused("root mode", lambda: take_away(again, ada))
        take_away(again, root_mode)
        self.assertEqual(tags_of(self.people[0].pk), frozenset())
        self.assertEqual(self.holders(), self.ids(1, 2))

    def test_restoring_a_grant_gives_root_so_needs_root_mode(self):
        grants = self.give_root(3)
        save(Delete(grants[0]), by=root_mode)
        self.assert_refused("root mode", lambda: save(Restore(grants[0]), by=ada))
        save(Restore(grants[0]), by=root_mode)
        self.assertEqual(self.holders(), self.ids(0, 1, 2))

    def test_restoring_a_person_gives_root_so_needs_root_mode(self):
        self.give_root(3)
        save(Delete(self.people[0]), by=ada)  # deleting needs no root mode
        self.assertEqual(self.holders(), self.ids(1, 2))
        self.assert_refused("root mode", lambda: save(Restore(self.people[0]), by=ada))
        save(Restore(self.people[0]), by=root_mode)
        self.assertEqual(self.holders(), self.ids(0, 1, 2))

    def test_the_root_of_a_deleted_person_is_taken_away_from_root_mode(self):
        grants = self.give_root(3)
        save(Delete(self.people[0]), by=ada)
        self.assert_refused("root mode", lambda: take_away(grants[0], ada))
        take_away(grants[0], root_mode)
        save(Restore(self.people[0]), by=ada)  # it gives nothing back now
        self.assertEqual(self.holders(), self.ids(1, 2))

    def test_root_cannot_drop_below_the_minimum(self):
        grants = self.give_root(3)
        now = timezone.now()
        both = [removed(grant, root_mode, now)[0] for grant in grants[:2]]
        self.assert_refused("fewer than 2", lambda: save(*both, by=root_mode, made_at=now))
        take_away(grants[0], root_mode)  # 3 holders: allowed
        update, made_at = removed(grants[1], SYSTEM)
        for attempt in (  # 2 holders: refused
            lambda: take_away(grants[1], root_mode),
            lambda: save(Delete(grants[1]), by=root_mode),
            lambda: save(update, by=SYSTEM, made_at=made_at),
        ):
            self.assert_refused("fewer than 2", attempt)
        self.assertEqual(self.holders(), self.ids(1, 2))

    def test_the_minimum_stops_only_an_action_that_lowers_the_count(self):
        (first,) = self.give_root(1)  # from none, one at a time
        give(self.people[0].pk, tag="Staff", by=ada)
        save(Update(self.people[0], {"must_change_password": True}), by=ada)
        other = Grant(person_id=self.people[1].pk, tag="root")
        update, made_at = removed(first, root_mode)
        save(Create(other), update, by=root_mode, made_at=made_at)  # one for one
        self.assertEqual(self.holders(), self.ids(1))

    def test_root_cannot_go_above_the_maximum(self):
        grants = self.give_root(4)
        fifth = self.people[4].pk
        self.assert_refused("More than 4", lambda: give(fifth, tag="root", by=root_mode))
        save(Delete(grants[0]), by=root_mode)
        give(fifth, tag="root", by=root_mode)
        self.assert_refused("More than 4", lambda: save(Restore(grants[0]), by=root_mode))
        self.assertEqual(self.holders(), self.ids(1, 2, 3, 4))

    def test_restoring_a_person_obeys_the_maximum(self):
        self.give_root(4)
        save(Delete(self.people[0]), by=ada)
        give(self.people[4].pk, tag="root", by=root_mode)
        restore = Restore(self.people[0])
        self.assert_refused("More than 4", lambda: save(restore, by=root_mode))
        self.assertEqual(self.holders(), self.ids(1, 2, 3, 4))

    def test_deleting_a_person_obeys_the_root_minimum(self):
        self.give_root(3)
        self.assert_refused(
            "fewer than 2",
            lambda: save(Delete(self.people[0]), Delete(self.people[1]), by=ada),
        )
        save(Delete(self.people[0]), by=ada)
        for by in (ada, root_mode, SYSTEM):
            with self.subTest(by=by):
                delete = Delete(self.people[1])
                self.assert_refused("fewer than 2", lambda: save(delete, by=by))
        save(Delete(self.people[0]), by=ada)  # deleted already: nothing is lowered
        save(Delete(self.people[3]), by=ada)  # holds no root

    def test_a_late_change_that_is_superseded_is_not_judged(self):
        self.give_root(2)
        save(Restore(self.people[0]), by=ada)
        an_hour_ago = timezone.now() - datetime.timedelta(hours=1)
        done = save(Delete(self.people[0]), by=ada, made_at=an_hour_ago)
        self.assertEqual(len(done.superseded), 1)
        self.assertEqual(self.holders(), self.ids(0, 1))

    def test_a_late_change_that_takes_effect_is_judged(self):
        self.give_root(2)
        an_hour_ago = timezone.now() - datetime.timedelta(hours=1)
        delete = Delete(self.people[0])
        self.assert_refused("fewer than 2", lambda: save(delete, by=ada, made_at=an_hour_ago))

    def test_remove_all_staff_access_leaves_root(self):
        self.give_root(2)
        give(self.people[0].pk, tag="Staff", by=ada)
        remove_all_staff_access(self.people[0].pk, ada)
        self.assertEqual(tags_of(self.people[0].pk), {"root"})
        self.assertEqual(self.holders(), self.ids(0, 1))


class PastTests(GrantTestCase):
    """What someone had at a past moment. Days are in January 2027."""

    def setUp(self):
        with on(1):
            self.person = make_person()
            self.plot = make_role("Plot", "Committer")

    def give(self, **what):
        return give(self.person.pk, by=ada, **what)

    def assert_tags(self, **days):
        for day, tags in days.items():
            with self.subTest(day):
                found = tags_at(self.person.pk, moment(int(day.removeprefix("day"))))
                self.assertEqual(found, set(tags))

    def test_tags_at_a_past_moment(self):
        with on(3):
            single = self.give(tag="Staff")
            self.give(role=self.plot)
        with on(5):
            take_away(single, ada)
        with on(7):
            edit(self.plot, tags=["LetterReader"])
        with on(9):
            edit(self.plot, tags=["CheckIn"])
        self.assert_tags(
            day2=[],
            day4=["Staff", "Committer"],
            day6=["Committer"],
            day8=["LetterReader"],
            day10=["CheckIn"],
        )

    def test_tags_at_honours_when_the_person_was_deleted_and_restored(self):
        with on(2):
            self.give(tag="Staff")
        with on(4):
            save(Delete(self.person), by=ada)
        with on(6):
            save(Restore(self.person), by=ada)
        self.assert_tags(day3=["Staff"], day5=[], day7=["Staff"])

    def test_tags_at_honours_when_the_role_was_deleted_and_restored(self):
        with on(2):
            self.give(role=self.plot)
        with on(4):
            save(Delete(self.plot), by=ada)
        with on(6):
            save(Restore(self.plot), by=ada)
        self.assert_tags(day3=["Committer"], day5=[], day7=["Committer"])

    def test_tags_at_honours_when_the_grant_was_deleted_and_restored(self):
        with on(2):
            grant = self.give(tag="Staff")
        with on(4):
            save(Delete(grant), by=ada)
        with on(6):
            save(Restore(grant), by=ada)
        self.assert_tags(day3=["Staff"], day5=[], day7=["Staff"])

    def test_tags_at_still_answers_after_old_log_lines_are_cleared(self):
        with on(2):
            grant = self.give(tag="Staff")
            self.give(role=self.plot)
        with on(3):
            save(Delete(grant), by=ada)
        with on(6):
            edit(self.plot, tags=["CheckIn"])
        with writing():
            Change.objects.filter(made_at__lt=moment(4)).delete()
        self.assert_tags(day5=["Committer"], day7=["CheckIn"])

    def test_tags_at_needs_a_time_zone(self):
        with self.assertRaisesMessage(ValueError, "time zone"):
            tags_at(self.person.pk, datetime.datetime(2027, 1, 1))


class ClockPutRightTests(GrantTestCase):
    """Access given while the clock was days ahead can be taken back once it is corrected."""

    def setUp(self):
        self.person = make_person()
        self.plot = make_role("Plot", "Committer")
        with on(9):  # days ahead of everything that follows
            self.grants = [
                give(self.person.pk, role=self.plot, by=ada),
                give(self.person.pk, tag="Staff", by=ada),
                give(self.person.pk, tag="root", by=root_mode),
            ]
            # So that root may be taken from the person above: two are the fewest there may be.
            for _ in range(2):
                give(make_person().pk, tag="root", by=root_mode)

    def assert_removed(self, grant, by):
        found = stored(grant)
        self.assertEqual(found.removed_by, by.person_id)
        self.assertGreater(found.removed_at, found.created_at)
        line = Change.objects.get(record_id=grant.pk, part="removed_at", op="update")
        self.assertEqual((line.made_at, line.superseded), (found.removed_at, False))

    def test_take_away(self):
        with on(6):
            for grant, by in zip(self.grants, (ada, ada, root_mode)):
                take_away(grant, by)
                self.assert_removed(grant, by)
                self.assertEqual(grant.removed_at, stored(grant).removed_at)
            self.assertEqual(tags_of(self.person.pk), frozenset())

    def test_remove_all_staff_access(self):
        with on(6):
            remove_all_staff_access(self.person.pk, ada)
            for grant in self.grants[:2]:
                self.assert_removed(grant, ada)
            self.assertEqual(tags_of(self.person.pk), {"root"})

    def test_what_they_held_at_a_past_moment_goes_by_the_recorded_times(self):
        with on(6):
            take_away(self.grants[1], ada)
        after = stored(self.grants[1]).removed_at
        self.assertEqual(tags_at(self.person.pk, moment(9)), {"Committer", "Staff", "root"})
        self.assertEqual(tags_at(self.person.pk, after), {"Committer", "root"})
        self.assertEqual(tags_at(self.person.pk, moment(20)), {"Committer", "root"})

    def test_a_grant_deleted_and_restored_meanwhile(self):
        with on(9):
            save(Delete(self.grants[1]), by=ada)
            save(Restore(self.grants[1]), by=ada)
        with on(6):
            save(Delete(self.grants[1]), by=ada)
            self.assertNotIn("Staff", tags_of(self.person.pk))
            self.assertNotIn("Staff", tags_at(self.person.pk, moment(20)))

    def test_the_account_can_be_deleted_and_restored(self):
        other = make_person()  # holds no root, which would keep the account from being deleted
        with on(9):
            give(other.pk, tag="Staff", by=ada)
            save(Delete(other), by=ada)
            save(Restore(other), by=ada)
        with on(6):
            done = save(Delete(other), by=ada)
            self.assertEqual(done.superseded, ())
            self.assertEqual(tags_of(other.pk), frozenset())
            self.assertEqual(tags_at(other.pk, moment(20)), frozenset())


class OneGrantDatedAheadTests(GrantTestCase):
    """A grant given while the clock was ahead doesn't date the removal of the others."""

    def setUp(self):
        self.person = make_person()

    def give_on(self, day, tag="Staff", by=ada):
        with on(day):
            return give(self.person.pk, tag=tag, by=by)

    def give_several(self, *days, tag="Staff", by=ada):
        """Grants of one thing all in force, as when old ones are restored."""
        grants = []
        for day in days:
            grants.append(self.give_on(day, tag, by))
            with on(day):
                save(Delete(grants[-1]), by=by)
        for day, grant in zip(days, grants):
            with on(day):
                save(Restore(grant), by=by)
        return grants

    def test_remove_all_staff_access(self):
        true = self.give_on(1, "TagAdmin")
        ahead = self.give_on(25, "CheckIn")
        further = self.give_on(28, "KitchenReader")
        with on(10):
            remove_all_staff_access(self.person.pk, ada)
            self.assertEqual(tags_of(self.person.pk), frozenset())
        self.assertEqual(stored(true).removed_at, moment(10))
        self.assertEqual(tags_at(self.person.pk, moment(11)), frozenset())
        for grant in (ahead, further):  # each just after its own date, not the other's
            self.assertEqual(stored(grant).removed_at, grant.created_at + TICK)
        self.assertEqual(tags_at(self.person.pk, moment(26)), frozenset())

    def test_take_away_with_two_grants_of_one_thing(self):
        for name, days in (("the one named is ahead", (1, 25)), ("the other is", (25, 1))):
            with self.subTest(name):
                self.person = make_person()
                first, second = self.give_several(*days)
                with on(10):
                    take_away(second, ada)
                    self.assertEqual(tags_of(self.person.pk), frozenset())
                removed_at = {days[0]: stored(first), days[1]: stored(second)}
                self.assertEqual(removed_at[1].removed_at, moment(10))
                self.assertEqual(removed_at[25].removed_at, moment(25) + TICK)
                self.assertEqual(second.removed_at, stored(second).removed_at)
                self.assertEqual(second.removed_by, ada.person_id)

    def assert_no_root_grant_goes(self, days):
        """All of them, or none: taking the last away would leave too few holders."""
        give(make_person().pk, tag="root", by=root_mode)
        spare = give(make_person().pk, tag="root", by=root_mode)  # while there is one grant less
        grants = self.give_several(*days, tag="root", by=root_mode)
        take_away(spare, root_mode)  # leaving two holders, this person one of them
        named = grants[-1]
        with on(10):
            self.assert_refused("fewer than 2", lambda: take_away(named, root_mode))
        self.assertEqual((named.removed_at, named.removed_by), (None, None))
        self.assertEqual({stored(grant).removed_at for grant in grants}, {None})

    def test_a_refusal_undoes_all_of_it_when_the_one_named_is_ahead(self):
        self.assert_no_root_grant_goes((1, 25))

    def test_a_refusal_undoes_all_of_it_when_the_other_is_ahead(self):
        self.assert_no_root_grant_goes((25, 1))

    def test_a_refusal_leaves_the_grant_named_as_it_was_though_it_was_saved_first(self):
        self.assert_no_root_grant_goes((1, 25, 5))  # the one named goes along with the first

    def test_a_preview_keeps_nothing(self):
        self.give_on(1, "TagAdmin")
        self.give_on(25, "CheckIn")
        before = everything()
        with on(10):
            changes = preview(lambda: remove_all_staff_access(self.person.pk, ada))
        self.assertEqual([tag.name for tag in changes[0].lost], ["TagAdmin", "CheckIn"])
        self.assertEqual(everything(), before)
