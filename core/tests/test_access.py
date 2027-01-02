"""core.access: the rules, and the one function that answers every permission question."""

import importlib
import uuid
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase
from django.urls import get_resolver

from bunnyarchives import asgi
from core import access
from core.access import (
    AllOf,
    AnyOf,
    Because,
    InStatus,
    NeedsTags,
    Owner,
    RootMode,
    SignedIn,
    Viewer,
    check_declared,
    declare,
    may,
    refused_reading,
)
from core.save import Actor
from core.tags import TAGS


def viewer(*tags, person_id=None, root_mode=False, active=None):
    """A signed-in person holding `tags`, all of them active unless `active` says which."""
    held = frozenset(tags)
    active = held if active is None else frozenset(active)
    return Viewer(person_id or uuid.uuid4(), held, active, root_mode)


everything_but_root = viewer(*(name for name in TAGS if name != "root"))


def owned_by(person, field="owner_id"):
    return SimpleNamespace(**{field: person})


class AccessTestCase(SimpleTestCase):
    """What a test declares is forgotten when it ends."""

    def setUp(self):
        self.enterContext(mock.patch.dict(access._declared))


class MayTests(AccessTestCase):
    def test_no_rule_means_no_access(self):
        decision = may(everything_but_root, "nobody.declared_this")
        self.assertEqual((decision.allowed, decision.because), (False, Because.NO_RULE))
        in_root_mode = may(viewer("root", root_mode=True), "nobody.declared_this")
        self.assertEqual((in_root_mode.allowed, in_root_mode.because), (False, Because.NO_RULE))

    def test_every_tag_a_rule_names_is_needed(self):
        declare("test.both", NeedsTags("CheckIn", "Committer"), "do both things")
        self.assertEqual(may(viewer("CheckIn", "Committer"), "test.both").because, Because.TAGS)
        decision = may(viewer("CheckIn", "Staff"), "test.both")
        self.assertEqual((decision.allowed, decision.because), (False, Because.MISSING_TAGS))
        self.assertEqual(decision.action, "test.both")
        self.assertEqual(decision.needed, ("CheckIn", "Committer"))
        self.assertEqual(decision.contributions, (("CheckIn", True), ("Committer", False)))
        self.assertEqual(
            decision.explanation,
            "You may not do both things. It takes the tags CheckIn and Committer. "
            "You don't hold Committer.",
        )

    def test_only_tags_that_are_active_count(self):
        declare("test.check_in", NeedsTags("CheckIn"), "check people in")
        self.assertFalse(may(viewer("CheckIn", active=()), "test.check_in").allowed)

    def test_a_tag_held_but_not_active_is_not_called_unheld(self):
        declare("test.three", NeedsTags("CheckIn", "Committer", "Staff"), "do all this")
        decision = may(viewer("CheckIn", "Staff", active=()), "test.three")
        self.assertEqual(
            decision.explanation,
            "You may not do all this. It takes the tags CheckIn, Committer and Staff. "
            "You don't hold Committer. You hold CheckIn and Staff, but can't use them now.",
        )

    def test_owner_rule(self):
        declare("test.read", Owner(), "see this")
        ada = viewer()
        record = owned_by(ada.person_id)
        self.assertEqual(may(ada, "test.read", record).because, Because.OWNER)
        for name, decision in {
            "someone else": may(viewer(), "test.read", record),
            "staff": may(everything_but_root, "test.read", record),
            "no record": may(ada, "test.read"),
            "nobody's": may(ada, "test.read", owned_by(None)),
            "no such field": may(ada, "test.read", SimpleNamespace()),
        }.items():
            with self.subTest(name):
                self.assertEqual((decision.allowed, decision.because), (False, Because.NOT_OWNER))
        # What is refused reads the same whether or not there is such a record.
        self.assertEqual(may(ada, "test.read"), may(ada, "test.read", owned_by(uuid.uuid4())))

    def test_owner_rule_on_another_field(self):
        declare("test.mine", Owner("person_id"), "see this")
        ada = viewer()
        self.assertTrue(may(ada, "test.mine", owned_by(ada.person_id, "person_id")).allowed)
        self.assertFalse(may(ada, "test.mine", owned_by(ada.person_id)).allowed)

    def test_signed_in_rule(self):
        declare("test.signed_in", SignedIn(), "do this")
        decision = may(viewer(), "test.signed_in")
        self.assertEqual((decision.allowed, decision.because), (True, Because.SIGNED_IN))
        self.assertEqual(decision.explanation, "You may do this, because you are signed in.")

    def test_root_mode_allows_everything_but_holding_root_does_not(self):
        ada = uuid.uuid4()
        rules = {
            "test.tags": NeedsTags("CheckIn"),
            "test.owner": Owner(),
            "test.signed_in": SignedIn(),
            "test.root_only": RootMode(),
            "test.either": AnyOf(Owner(), NeedsTags("Staff")),
        }
        for action, rule in rules.items():
            declare(action, rule, "do this")
        in_root_mode = viewer("root", person_id=ada, root_mode=True)
        holding_root = viewer("root", person_id=ada)
        for action in rules:
            with self.subTest(action):
                decision = may(in_root_mode, action, owned_by(uuid.uuid4()))
                self.assertEqual((decision.allowed, decision.because), (True, Because.ROOT_MODE))
                held = may(holding_root, action, owned_by(uuid.uuid4()))
                self.assertEqual(held.allowed, action == "test.signed_in")
        self.assertIn("root mode", may(holding_root, "test.root_only").explanation)

    def test_staff_does_not_unlock_a_tag_gated_action(self):
        declare("test.check_in", NeedsTags("CheckIn"), "check people in")
        decision = may(viewer("Staff"), "test.check_in")
        self.assertEqual((decision.allowed, decision.because), (False, Because.MISSING_TAGS))

    def test_any_of(self):
        declare("test.either", AnyOf(Owner(), NeedsTags("Staff")), "see this")
        ada = viewer()
        mine = may(ada, "test.either", owned_by(ada.person_id))
        self.assertEqual((mine.allowed, mine.because), (True, Because.OWNER))
        staff = may(viewer("Staff"), "test.either", owned_by(ada.person_id))
        self.assertEqual((staff.allowed, staff.because), (True, Because.TAGS))
        refused = may(viewer(), "test.either", owned_by(ada.person_id))
        self.assertFalse(refused.allowed)
        self.assertEqual(refused.needed, ("Staff",))
        self.assertIn("being its owner, or the tag Staff", refused.explanation)

    def test_a_signed_out_viewer_is_refused_by_every_rule(self):
        rules = {
            "test.tags": NeedsTags("CheckIn"),
            "test.owner": Owner(),
            "test.signed_in": SignedIn(),
            "test.root_only": RootMode(),
            "test.either": AnyOf(SignedIn(), NeedsTags("Staff")),
        }
        for action, rule in rules.items():
            declare(action, rule, "do this")
        tags = frozenset({"CheckIn", "Staff"})
        for nobody in (
            Viewer(None, frozenset(), frozenset()),
            Viewer(None, tags, tags, root_mode=True),  # not one anything should make
        ):
            for action in (*rules, "nobody.declared_this"):
                with self.subTest(action, root_mode=nobody.root_mode):
                    # An owner rule must not match a record with no owner.
                    decision = may(nobody, action, owned_by(None))
                    self.assertEqual(
                        (decision.allowed, decision.because), (False, Because.NOT_SIGNED_IN)
                    )


class ViewerTests(SimpleTestCase):
    def test_a_viewer_saves_as_themselves(self):
        ada = viewer()
        self.assertEqual(ada.actor(), Actor(ada.person_id))
        in_root_mode = viewer(root_mode=True)
        self.assertEqual(in_root_mode.actor(), Actor(in_root_mode.person_id, root_mode=True))

    def test_nobody_is_not_the_program(self):
        # Actor(None) means the program itself, which no request may ever pass for.
        with self.assertRaisesMessage(ValueError, "signed in"):
            Viewer(None, frozenset(), frozenset()).actor()


class DeclareTests(AccessTestCase):
    def test_a_mistake_fails_at_once(self):
        declare("test.taken", SignedIn(), "do this")
        for why, action, rule in (
            ("twice", "test.taken", SignedIn()),
            ("no such tag", "test.a", NeedsTags("CheckInn")),
            ("no such tag, inside", "test.b", AnyOf(Owner(), NeedsTags("Nope"))),
            ("root", "test.c", NeedsTags("root")),
            ("root, among others", "test.d", NeedsTags("Staff", "root")),
            ("root, inside", "test.e", AnyOf(AnyOf(NeedsTags("root")))),
            ("no tags", "test.f", NeedsTags()),
            ("no tags, inside", "test.g", AnyOf(NeedsTags())),
            ("no rules", "test.h", AnyOf()),
            ("not a rule", "test.i", "Staff"),
            ("a class", "test.j", SignedIn),
            ("not a rule, inside", "test.k", AnyOf("Staff")),
            ("no field", "test.l", Owner("")),
            ("no verb", "test", SignedIn()),
            ("empty", "", SignedIn()),
        ):
            with self.subTest(why), self.assertRaises((ValueError, TypeError)):
                declare(action, rule, "do this")
        self.assertEqual(may(viewer(), "test.a").because, Because.NO_RULE)

    def test_it_says_in_plain_words_what_the_action_is(self):
        for what in ("", "  ", None):
            with self.subTest(what=what), self.assertRaises(ValueError):
                declare("test.words", SignedIn(), what)


def with_status(status):
    return SimpleNamespace(status=status)


class StatusRuleTests(AccessTestCase):
    def test_in_status_looks_at_the_records_status(self):
        declare("test.read", InStatus("working", "committed"), "read it")
        for status, allowed in (("working", True), ("committed", True), ("draft", False)):
            with self.subTest(status):
                self.assertIs(may(viewer(), "test.read", with_status(status)).allowed, allowed)
        self.assertFalse(may(viewer(), "test.read").allowed)  # no record to look at
        self.assertEqual(
            may(viewer(), "test.read", with_status("working")).explanation,
            "You may read it, because its status is Working.",
        )
        self.assertEqual(
            may(viewer(), "test.read", with_status("draft")).explanation,
            "You may not read it. It takes its status being Working or Committed.",
        )

    def test_in_status_needs_statuses_there_are(self):
        for rule in (InStatus(), InStatus("published")):
            with self.subTest(rule.statuses), self.assertRaises(ValueError):
                declare("test.read", rule, "read it")

    def test_all_of_needs_every_rule(self):
        declare("test.read", AllOf(NeedsTags("CheckIn"), InStatus("working")), "read it")
        working, draft = with_status("working"), with_status("draft")
        decision = may(viewer("CheckIn"), "test.read", working)
        self.assertEqual((decision.allowed, decision.because), (True, Because.TAGS))
        self.assertEqual(
            decision.explanation,
            "You may read it, because you hold CheckIn and its status is Working.",
        )
        self.assertEqual(decision.needed, ("CheckIn",))
        self.assertFalse(may(viewer("CheckIn"), "test.read", draft).allowed)
        self.assertFalse(may(viewer(), "test.read", working).allowed)
        self.assertEqual(
            may(viewer(), "test.read", draft).explanation,
            "You may not read it. It takes the tag CheckIn and its status being Working. "
            "You don't hold CheckIn.",
        )

    def test_all_of_is_checked_as_it_is_declared(self):
        with self.assertRaises(ValueError):
            declare("test.read", AllOf(), "read it")
        with self.assertRaises(ValueError):
            declare("test.read", AllOf(NeedsTags("NoSuchTag")), "read it")
        with self.assertRaises(TypeError):
            declare("test.read", AllOf("Staff"), "read it")

    def test_one_part_may_have_a_rule_of_its_own(self):
        declare("note.read", SignedIn(), "read a note")
        self.assertIsNone(refused_reading(viewer(), "note", "title"))
        declare("note.read_title", NeedsTags("Staff"), "see a note's title")
        self.assertEqual(refused_reading(viewer(), "note", "title").action, "note.read_title")
        self.assertIsNone(refused_reading(viewer("Staff"), "note", "title"))
        self.assertIsNone(refused_reading(viewer(), "note", "body"))


class PartRuleTests(AccessTestCase):
    """A misspelt rule for reading one part is never asked, so the part is let through."""

    def test_a_rule_for_a_part_there_is_not_is_refused(self):
        for action in ("note.read_titel", "nothing.read_title", "nothing.read_contact"):
            with self.subTest(action), mock.patch.dict(access._declared):
                declare(action, SignedIn(), "read it")
                with self.assertRaises(ValueError) as refused:
                    check_declared()
                self.assertIn(action, str(refused.exception))

    def test_the_sites_own_rules_and_those_for_parts_there_are_pass(self):
        get_resolver().url_patterns  # which declares the site's own
        for part in ("title", "medical", "contact"):
            declare(f"note.read_{part}", SignedIn(), "read it")
        check_declared()

    def test_the_program_does_not_start_with_one(self):
        declare("note.read_titel", SignedIn(), "read it")
        with self.assertRaises(ValueError):
            importlib.reload(asgi)
