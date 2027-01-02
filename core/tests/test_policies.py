"""Policies (§22): their values, the rules on them, and the screen for them."""

import re
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core import policies
from core.grants import give, root_limits, take_away
from core.models import AwaitingMerge, Change, PolicyValue
from core.policies import POLICIES, change, get
from core.save import SYSTEM, Create, Delete, Refusal, Update, save, versions
from core.testing import BunnyTestCase
from core.tests.helpers import ada, make_person, requirements_table, root_mode

PASSWORD = "correct horse battery"
LIST = "/policies/"
STATE = re.compile(r'name="state" value="([^"]*)"')
NOT_READY = "Don't turn this on until the site is open to players."

DEFAULTS = {
    "required-waivers": [],
    "audit-logging": True,
    "audit-retention": 3,
    "root-holders": {"min": 2, "max": 4},
    "rulebook-edition": None,
    "new-registration": False,
    # Added by the characters app.
    "skill-cap": 2,
    "speculative-cap": 3,
    "players-change-skills": False,
    "custom-skills-count": True,
}


def address(key):
    return f"{LIST}{key}/"


def waiver(name, version="1", waiver_id=None):
    return {"id": waiver_id or str(uuid.uuid4()), "name": name, "version": version}


def give_root(count):
    people = [make_person() for _ in range(count)]
    return [give(person.pk, tag="root", by=SYSTEM) for person in people]


class PolicyTestCase(BunnyTestCase):
    def assert_refused(self, key, value, message):
        before = (get(key), list(Change.objects.values_list("id", flat=True)))
        with self.subTest(key=key, value=value):
            with self.assertRaisesMessage(Refusal, message):
                change(key, value, by=ada)
            self.assertEqual((get(key), list(Change.objects.values_list("id", flat=True))), before)


class StoredTests(PolicyTestCase):
    def test_the_value_and_its_version_are_read_in_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(policies.stored("audit-retention"), (3, None))
        change("audit-retention", 5, by=ada)
        row = PolicyValue.objects.get()
        with self.assertNumQueries(1):
            found = policies.stored("audit-retention")
        self.assertEqual(found, (5, versions(row)["value"]))


class RegistryTests(PolicyTestCase):
    def test_numbers_match_the_requirements(self):
        rows, _ = requirements_table("Policy Registry")
        listed = {row[0]: row[1] for row in rows}
        self.assertEqual(
            {key: policy.number for key, policy in POLICIES.items()},
            {
                "required-waivers": "P5",
                "audit-logging": "P12",
                "audit-retention": "P13",
                "root-holders": "P14",
                "rulebook-edition": "P19",
                "new-registration": "P30",
                "skill-cap": "P6",
                "speculative-cap": "P8",
                "players-change-skills": "P33",
                "custom-skills-count": "P34",
                "character-print-fields": "P7",
            },
        )
        for key, policy in POLICIES.items():
            with self.subTest(key):
                self.assertIn(policy.number, listed)
                self.assertNotIn("~~", listed[policy.number])
                self.assertEqual(policy.name, listed[policy.number])

    def test_the_defaults_are_in_the_code_and_have_no_row(self):
        for key, default in DEFAULTS.items():
            with self.subTest(key):
                self.assertEqual(get(key), default)
        self.assertEqual(PolicyValue.all_objects.count(), 0)

    def test_a_value_got_can_be_altered_without_altering_the_policy(self):
        get("required-waivers").append("x")
        get("root-holders")["min"] = 99
        self.assertEqual(get("required-waivers"), [])
        self.assertEqual(get("root-holders"), {"min": 2, "max": 4})


class ValueTests(PolicyTestCase):
    def test_bad_values_are_refused_with_the_reason(self):
        with self.assertRaisesMessage(Refusal, "minimum must be ≥ 2"):
            change("root-holders", {"min": 1, "max": 5}, by=ada)
        self.assertEqual(get("root-holders"), {"min": 2, "max": 4})

    def test_each_bad_value_is_refused(self):
        same_id = str(uuid.uuid4())
        for key, values, message in (
            ("required-waivers", [[waiver("")], [waiver("   ")]], "Every waiver needs a name"),
            ("required-waivers", [[waiver("Site", "")], [waiver("Site", "  ")]], "needs a version"),
            (
                "required-waivers",
                [[waiver("Site rules"), waiver("site  RULES", "2")]],
                "Two waivers have the same name",
            ),
            (
                "required-waivers",
                [[waiver(" Site")], [waiver("Site", "2 ")], [waiver("Si\tte")]],
                "",
            ),
            ("required-waivers", [[waiver("x" * 201)], [waiver("Site", "1" * 51)]], "too long"),
            (
                "required-waivers",
                [
                    None,
                    "Site",
                    [["Site", "1"]],
                    [{"name": "Site", "version": "1"}],
                    [waiver("Site") | {"extra": 1}],
                    [waiver("Site", waiver_id="not-an-id")],
                    [waiver("Site", 2)],
                    [waiver("A", waiver_id=same_id), waiver("B", waiver_id=same_id)],
                ],
                "",
            ),
            ("audit-logging", [None, 0, 1, "on"], "either on or off"),
            ("audit-retention", [0, -1, 1.5, "3", True, None, "ever"], "at least 1 year"),
            ("root-holders", [{"min": 3, "max": 2}], "maximum can't be less than the minimum"),
            ("root-holders", [{"min": 0, "max": 4}, {"min": -2, "max": 4}], "minimum must be ≥ 2"),
            (
                "root-holders",
                [None, [2, 4], {"min": 2}, {"min": 2, "max": 4, "x": 1}, {"min": "2", "max": 4},
                 {"min": 2, "max": True}, {"min": 2.0, "max": 4}],
                "",
            ),
            ("rulebook-edition", [None, "", "   "], "can't be blank"),
            ("rulebook-edition", [5, " 2nd", "2nd\n", "x" * 101], ""),
            ("new-registration", [None, 0, 1, "off"], "either on or off"),
        ):
            for value in values:
                self.assert_refused(key, value, message)

    def test_good_values_are_kept(self):
        give_root(3)  # or the root limits below would leave the holders outside them
        waivers = [waiver("Site rules", "2027"), waiver("Photo consent", "1")]
        for key, value in (
            ("required-waivers", waivers),
            ("audit-logging", False),
            ("audit-logging", True),
            ("audit-retention", 1),
            ("audit-retention", "forever"),
            ("root-holders", {"min": 3, "max": 3}),
            ("rulebook-edition", "Third edition"),
            ("new-registration", True),
            ("required-waivers", []),
        ):
            with self.subTest(key=key, value=value):
                change(key, value, by=ada)
                self.assertEqual(get(key), value)
        self.assertEqual(PolicyValue.all_objects.count(), 6)

    def test_the_ranges_of_the_character_caps(self):
        for key, values, message in (
            ("skill-cap", [-1, 101], "Give a whole number from 0 to 100."),
            ("speculative-cap", [0, 101], "Give a whole number from 1 to 100."),
        ):
            for value in values:
                self.assert_refused(key, value, message)
        for key, value in (
            ("skill-cap", 0), ("skill-cap", 100), ("speculative-cap", 1), ("speculative-cap", 100)
        ):
            change(key, value, by=ada)
            self.assertEqual(get(key), value)

    def test_a_row_is_made_only_once_a_value_is_changed(self):
        for key, default in DEFAULTS.items():
            if default is not None:
                with self.subTest(key):
                    self.assertEqual(change(key, default, by=ada).changes, ())
        self.assertEqual(PolicyValue.all_objects.count(), 0)
        change("audit-retention", 5, by=ada)
        self.assertEqual(PolicyValue.all_objects.count(), 1)

    def test_the_rules_hold_however_a_policy_is_saved(self):
        def refused(*ops):
            before = list(Change.objects.values_list("id", flat=True))
            with self.assertRaises(Refusal):
                save(*ops, by=ada)
            self.assertEqual(list(Change.objects.values_list("id", flat=True)), before)

        refused(Create(PolicyValue(key="root-holders", value={"min": 1, "max": 4})))
        refused(Create(PolicyValue(key="no-such-policy", value=True)))
        change("audit-retention", 5, by=ada)
        row = PolicyValue.objects.get()
        refused(Update(row, {"value": 0}, versions(row)))
        refused(Update(row, {"key": "audit-logging"}, versions(row)))
        refused(Delete(row))
        self.assertEqual(get("audit-retention"), 5)


class RootLimitTests(PolicyTestCase):
    def test_root_limits_follow_the_policy(self):
        give_root(3)
        change("root-holders", {"min": 2, "max": 3}, by=ada)
        self.assertEqual(root_limits(), (2, 3))
        with self.assertRaisesMessage(Refusal, "More than 3 people"):
            give(make_person().pk, tag="root", by=SYSTEM)

    def test_the_new_minimum_is_held_too(self):
        grants = give_root(3)
        change("root-holders", {"min": 3, "max": 4}, by=ada)
        with self.assertRaisesMessage(Refusal, "fewer than 3 people"):
            take_away(grants[0], root_mode)

    def test_limits_must_suit_todays_holders_once_setup_is_finished(self):
        give_root(3)
        self.assert_refused("root-holders", {"min": 2, "max": 2}, "3 people hold root")
        self.assert_refused("root-holders", {"min": 4, "max": 5}, "3 people hold root")
        change("root-holders", {"min": 3, "max": 3}, by=ada)

    def test_that_holds_however_the_limits_are_saved(self):
        # So it is checked in the save's transaction, where root can't be given meanwhile.
        give_root(3)
        too_few = Create(PolicyValue(key="root-holders", value={"min": 2, "max": 2}))
        with self.assertRaisesMessage(Refusal, "3 people hold root"):
            save(too_few, by=ada)
        self.assertEqual(get("root-holders"), {"min": 2, "max": 4})

    def test_during_setup_only_the_minimum_need_not_suit_todays_holders(self):
        give_root(3)
        with mock.patch.object(policies, "_setup_finished", lambda: False):
            change("root-holders", {"min": 4, "max": 5}, by=ada)
            self.assert_refused("root-holders", {"min": 2, "max": 2}, "3 people hold root")
            change("root-holders", {"min": 2, "max": 3}, by=ada)
        self.assertEqual(get("root-holders"), {"min": 2, "max": 3})

    def test_setup_counts_as_finished_unless_an_app_says_otherwise(self):
        self.assertTrue(policies._finished_unless_told())
        self.assertTrue(policies.setup_is_finished())
        with mock.patch.object(policies, "_setup_finished", policies._setup_finished):
            policies.set_setup_check(lambda: False)
            self.assertFalse(policies.setup_is_finished())
        self.assertTrue(policies.setup_is_finished())

    def test_limits_already_missed_dont_block_other_policies(self):
        change("audit-retention", 4, by=ada)  # no root holders at all
        change("new-registration", True, by=ada)


class LogTests(PolicyTestCase):
    def test_policy_changes_are_logged_even_with_logging_off(self):
        change("audit-logging", False, by=ada)
        done = change("audit-retention", 5, by=ada)
        self.assertTrue(done.changes)
        self.assertTrue(all(line.always_logged for line in done.changes))
        stored = Change.objects.get(action_id=done.action_id, part="value")
        self.assertEqual((stored.after, stored.actor_id), (5, ada.person_id))


def make_user(email, *tags, **values):
    """An account that can sign in. core's tests can't import people."""
    person = get_user_model()(email=email, password=make_password(PASSWORD), **values)
    save(Create(person), by=SYSTEM)
    for tag in tags:
        give(person.pk, tag=tag, by=SYSTEM)
    return person


class ScreenTestCase(BunnyTestCase):
    def setUp(self):
        self.ada = make_user("ada@example.org", "PolicyAdmin")
        self.sign_in("ada@example.org")

    def sign_in(self, email, client=None):
        client = client or self.client
        client.post("/sign-in/", {"email": email, "password": PASSWORD})

    def state(self, url, number=0):
        return STATE.findall(self.client.get(url).content.decode())[number]

    def send(self, key, state=None, **data):
        url = address(key)
        return self.client.post(url, {"state": state or self.state(url), **data})


class PolicyScreenTests(ScreenTestCase):
    def test_the_list_shows_each_policy_and_its_value(self):
        response = self.client.get(LIST)
        for policy in POLICIES.values():
            self.assertContains(response, policy.name)
        for shown in ("At least 2, at most 4", "3 years", "Not set yet", "None yet"):
            self.assertContains(response, shown)
        for key in POLICIES:
            self.assertContains(response, f'href="{address(key)}"')

    def test_opening_a_form_doesnt_take_the_write_lock(self):
        change("rulebook-edition", "Third", by=ada)
        for key in ("rulebook-edition", "required-waivers"):
            with self.subTest(key):
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(self.client.get(address(key)).status_code, 200)
                opened = [
                    q["sql"] for q in queries if q["sql"].startswith(("SAVEPOINT", "BEGIN"))
                ]
                self.assertEqual(opened, [])

    def test_the_registration_switch_says_it_is_not_ready(self):
        for url in (LIST, address("new-registration")):
            response = self.client.get(url)
            self.assertContains(response, NOT_READY.replace("'", "&#x27;"))
            self.assertContains(response, "needs email to be set up")
            # What was true before sign-up was made safe.
            self.assertNotContains(response, "already has an account")
            self.assertNotContains(response, "confirmed")

    def test_each_policy_has_a_page_that_changes_it(self):
        give_root(3)
        for key, data, value in (
            ("audit-logging", {"value": "off"}, False),
            ("audit-retention", {"mode": "years", "years": "7"}, 7),
            ("audit-retention", {"mode": "forever", "years": ""}, "forever"),
            ("root-holders", {"min": " 3 ", "max": "5"}, {"min": 3, "max": 5}),
            ("rulebook-edition", {"value": "Third edition"}, "Third edition"),
            ("new-registration", {"value": "on"}, True),
        ):
            with self.subTest(key=key, data=data):
                response = self.send(key, **data)
                self.assertRedirects(response, LIST, fetch_redirect_response=False)
                self.assertEqual(get(key), value)
                self.assertContains(self.client.get(LIST), "The change was saved.")

    def test_a_bad_value_is_refused_with_the_reason_and_kept_in_the_boxes(self):
        response = self.send("root-holders", min="1", max="5")
        self.assertContains(response, "minimum must be ≥ 2")
        self.assertContains(response, 'name="max" value="5"')
        for min_typed in ("", "two", "2.5", "9" * 5000):
            with self.subTest(min_typed[:10]):
                response = self.send("root-holders", min=min_typed, max="5")
                self.assertContains(response, "whole number")
        response = self.send("audit-retention", mode="years", years="0")
        self.assertContains(response, "at least 1 year")
        self.assertContains(self.send("audit-retention", years="4"), "Choose")
        self.assertContains(self.send("audit-logging"), "on or off")
        self.assertContains(self.send("rulebook-edition", value=""), "be blank")
        self.assertEqual(PolicyValue.all_objects.count(), 0)

    def test_limits_that_dont_suit_todays_holders_are_refused_on_the_screen(self):
        give_root(3)
        response = self.send("root-holders", min="2", max="2")
        self.assertContains(response, "3 people hold root now, more than that maximum")
        self.assertContains(response, 'name="max" value="2"')
        self.assertEqual(get("root-holders"), {"min": 2, "max": 4})

    def test_waivers_are_added_changed_and_removed(self):
        url = address("required-waivers")
        response = self.send(
            "required-waivers",
            **{"name-0": "Site rules", "version-0": "1", "name-1": "", "version-1": ""},
        )
        self.assertRedirects(response, LIST, fetch_redirect_response=False)
        [first] = get("required-waivers")
        self.assertEqual((first["name"], first["version"]), ("Site rules", "1"))
        self.assertContains(self.client.get(url), 'value="Site rules"')
        self.send(
            "required-waivers",
            **{"name-0": "Site rules", "version-0": "2", "name-1": "Photos", "version-1": "1"},
        )
        changed, second = get("required-waivers")
        self.assertEqual(changed, first | {"version": "2"})  # the same waiver, so the same ID
        self.assertEqual(second["name"], "Photos")
        self.send(
            "required-waivers",
            **{"name-0": "Site rules", "version-0": "2", "remove-0": "on",
               "name-1": "Photos", "version-1": "1"},
        )
        self.assertEqual(get("required-waivers"), [second])

    def test_a_half_filled_new_waiver_is_refused(self):
        response = self.send("required-waivers", **{"name-0": "Site rules", "version-0": ""})
        self.assertContains(response, "needs a version")
        self.assertContains(response, 'value="Site rules"')
        self.assertEqual(get("required-waivers"), [])

    def test_the_same_form_sent_twice_is_not_a_conflict(self):
        for key, data in (
            ("audit-retention", {"mode": "years", "years": "7"}),
            ("required-waivers", {"name-0": "Site rules", "version-0": "1"}),
            ("required-waivers", {"name-0": "Site rules", "version-0": "2"}),
        ):
            with self.subTest(key=key, data=data):
                state = self.state(address(key))
                self.send(key, state=state, **data)
                lines = Change.objects.count()
                response = self.send(key, state=state, **data)
                self.assertRedirects(response, LIST, fetch_redirect_response=False)
                self.assertEqual(Change.objects.count(), lines)
        self.assertEqual(AwaitingMerge.objects.count(), 0)

    def test_an_edit_of_what_someone_else_has_changed_is_kept_for_you(self):
        for label, first_change in (("never changed before", False), ("changed before", True)):
            with self.subTest(label):
                if first_change:
                    change("audit-retention", 4, by=ada)
                state = self.state(address("audit-retention"))
                theirs = get("audit-retention") + 1
                change("audit-retention", theirs, by=ada)
                response = self.send("audit-retention", state=state, mode="years", years="9")
                self.assertContains(response, "Nothing was changed")
                self.assertEqual(get("audit-retention"), theirs)
                item = AwaitingMerge.objects.filter(settled=False).order_by("created_at").last()
                self.assertEqual((item.owner_id, item.submitted), (self.ada.pk, 9))
                self.assertContains(response, f'href="/awaiting-merge/{item.pk}/"')
                for url in ("/awaiting-merge/", f"/awaiting-merge/{item.pk}/"):
                    self.assertContains(self.client.get(url), "Audit retention")

    def test_an_untouched_form_changes_nothing_even_if_someone_else_has(self):
        state = self.state(address("audit-retention"))
        change("audit-retention", 5, by=ada)
        response = self.send("audit-retention", state=state, mode="years", years="3")
        self.assertContains(response, "You didn&#x27;t change anything")
        self.assertEqual(get("audit-retention"), 5)
        self.assertEqual(AwaitingMerge.objects.count(), 0)

    def test_a_form_that_cant_be_read_changes_nothing(self):
        for state in ("nonsense", self.state(address("audit-logging"))):
            with self.subTest(state[:10]):
                response = self.send("audit-retention", state=state, mode="years", years="9")
                self.assertContains(response, "couldn&#x27;t be read")
                self.assertEqual(get("audit-retention"), 3)

    def test_there_is_no_page_for_a_policy_there_isnt(self):
        self.assertEqual(self.client.get(address("no-such")).status_code, 404)
        self.assertEqual(self.client.post(address("no-such"), {}).status_code, 404)

    def test_only_policy_admins_may_see_or_change_them(self):
        state = self.state(address("audit-retention"))
        data = {"state": state, "mode": "years", "years": "9"}
        signed_out = self.client_class()
        for url in (LIST, address("audit-retention")):
            self.assertRedirects(
                signed_out.get(url), f"/sign-in/?next={url}", fetch_redirect_response=False
            )
        response = signed_out.post(address("audit-retention"), data)
        self.assertEqual(response.status_code, 302)
        make_user("bea@example.org", "OpsAdmin", "Staff")
        other = self.client_class()
        self.sign_in("bea@example.org", other)
        self.assertEqual(other.get(LIST).status_code, 403)
        self.assertEqual(other.post(address("audit-retention"), data).status_code, 403)
        self.assertEqual(other.get(address("no-such")).status_code, 403)
        self.assertEqual(PolicyValue.all_objects.count(), 0)

    def test_the_header_links_to_it_for_those_who_may(self):
        self.assertContains(self.client.get("/"), f'href="{LIST}"')
        make_user("bea@example.org", "OpsAdmin")
        other = self.client_class()
        self.sign_in("bea@example.org", other)
        self.assertNotContains(other.get("/"), f'href="{LIST}"')


CAP = policies.whole_number(
    "P98", "Made-up cap", 2, least=0, most=100, says="How many made-up things each may have."
)
SWITCH = policies.switch(
    "P99", "Made-up switch", True, says="Whether made-up things are counted."
)


class AddedPolicyTests(ScreenTestCase):
    """Policies that an app adds, as the program starts: core can't name them."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(POLICIES))
        policies.add("made-up-cap", CAP)
        policies.add("made-up-switch", SWITCH)

    def test_adding_one_twice_is_fine_and_another_of_its_key_is_not(self):
        policies.add("made-up-cap", CAP)  # an app may be made ready more than once
        with self.assertRaisesMessage(ValueError, "already another policy"):
            policies.add("made-up-cap", SWITCH)
        with self.assertRaisesMessage(ValueError, "already another policy"):
            policies.add("audit-logging", SWITCH)
        self.assertIs(POLICIES["made-up-cap"], CAP)

    def test_its_value_is_checked_however_it_is_saved(self):
        self.assertEqual((get("made-up-cap"), get("made-up-switch")), (2, True))
        for value in (-1, 101, 2.0, "2", True, None):
            with self.subTest(value):
                with self.assertRaisesMessage(Refusal, "Give a whole number from 0 to 100."):
                    change("made-up-cap", value, by=ada)
        for value in (0, 1, "on", None):
            with self.subTest(value), self.assertRaisesMessage(Refusal, "either on or off"):
                change("made-up-switch", value, by=ada)
        with self.assertRaisesMessage(Refusal, "from 0 to 100"):
            save(Create(PolicyValue(key="made-up-cap", value=500)), by=SYSTEM)
        for value in (0, 100):
            change("made-up-cap", value, by=ada)
            self.assertEqual(get("made-up-cap"), value)

    def test_it_is_listed_with_the_others_and_nought_is_shown(self):
        change("made-up-cap", 0, by=ada)
        response = self.client.get(LIST)
        page = response.content.decode()
        for key, name, shown in (
            ("made-up-cap", "Made-up cap", "0"),
            ("made-up-switch", "Made-up switch", "On"),
        ):
            self.assertRegex(page, rf"<h2>{name}</h2>\s*<p>{shown}</p>")
            self.assertIn(f'href="{address(key)}"', page)

    def test_a_whole_number_is_changed_on_its_page(self):
        shown = self.client.get(address("made-up-cap"))
        self.assertContains(shown, "How many made-up things each may have.")
        self.assertContains(shown, "Made-up cap (from 0 to 100)")
        self.assertContains(shown, 'name="value" value="2" inputmode="numeric"')
        change("made-up-cap", 0, by=ada)
        self.assertContains(self.client.get(address("made-up-cap")), 'name="value" value="0"')
        self.assertRedirects(self.send("made-up-cap", value=" 7 "), LIST)
        self.assertEqual(get("made-up-cap"), 7)
        for typed, message in (
            ("101", "Give a whole number from 0 to 100."),
            ("-1", "Give a whole number from 0 to 100."),
            ("many", "Type a whole number, in digits."),
            ("", "Type a whole number, in digits."),
        ):
            with self.subTest(typed):
                response = self.send("made-up-cap", value=typed)
                self.assertContains(response, message)
                self.assertContains(response, f'name="value" value="{typed}"')
                self.assertEqual(get("made-up-cap"), 7)

    def test_a_switch_is_changed_on_its_page(self):
        shown = self.client.get(address("made-up-switch"))
        self.assertContains(shown, "Whether made-up things are counted.")
        self.assertContains(shown, "<legend>Made-up switch</legend>", html=True)
        self.assertContains(shown, 'value="on" checked')
        self.assertRedirects(self.send("made-up-switch", value="off"), LIST)
        self.assertIs(get("made-up-switch"), False)
        self.assertContains(self.send("made-up-switch", value="perhaps"), "either on or off")
        self.assertIs(get("made-up-switch"), False)

    def test_a_change_made_meanwhile_is_kept_as_awaiting_merge(self):
        state = self.state(address("made-up-cap"))
        change("made-up-cap", 9, by=ada)
        self.assertContains(self.send("made-up-cap", state=state, value="4"), "Made-up cap")
        self.assertEqual(get("made-up-cap"), 9)
        self.assertEqual(AwaitingMerge.objects.get().submitted, 4)
