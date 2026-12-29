import datetime
import os
import re
import subprocess
import sys
import tempfile

from django.conf import settings
from django.utils import timezone

from core.models import Change, Role
from core.roles import DEFAULT_ROLES, install_default_roles, put_back_default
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
from core.testing import BunnyTestCase
from core.tests.helpers import ada, names_in, requirements_table


def make_role(name, *tags):
    role = Role(name=name, tags=list(tags))
    save(Create(role), by=ada)
    return role


def edit(role, **values):
    save(Update(role, values, versions(role)), by=ada)


def stored(role):
    return Role.all_objects.get(pk=role.pk)


def default(name):
    return Role.all_objects.get(default_key=name)


def roles_in_requirements():
    """§15's table of default Roles, and the sentences around it, as DEFAULT_ROLES."""
    rows, section = requirements_table("Default Roles")
    without = re.search(r"except (\w+) and (\w+) also includes `Staff`", section).groups()
    found, above = {}, set()
    for name, _, cell in rows:
        name = name.strip("*")
        if cell.startswith("Every tag above except"):
            left_out, added = cell.split(", plus ")
            tags = (above - set(names_in(left_out))) | set(names_in(added))
        else:
            tags = set(names_in(cell))
            above |= tags
        found[name] = tags | (set() if name in without else {"Staff"})
    return found


class DefaultRoleTests(BunnyTestCase):
    def test_default_roles_match_the_requirements(self):
        self.assertEqual(DEFAULT_ROLES, roles_in_requirements())
        self.assertEqual(len(DEFAULT_ROLES), 9)
        self.assertEqual(len(DEFAULT_ROLES["Director"]), 34)

    def test_every_default_role_but_two_includes_staff(self):
        without = {name for name, tags in DEFAULT_ROLES.items() if "Staff" not in tags}
        self.assertEqual(without, {"Medical", "Treasurer"})

    def test_installing_makes_the_nine(self):
        install_default_roles(SYSTEM)
        self.assertEqual(
            {role.name: (set(role.tags), role.default_key) for role in Role.objects.all()},
            {name: (set(tags), name) for name, tags in DEFAULT_ROLES.items()},
        )

    def test_installing_defaults_again_leaves_edited_roles_alone(self):
        install_default_roles(SYSTEM)
        plot, door = default("Plot"), default("Check-in")
        edit(plot, name="Writers", tags=["Committer"])
        save(Delete(door), by=ada)
        before = Change.objects.count()
        install_default_roles(SYSTEM)
        self.assertEqual(Change.objects.count(), before)
        self.assertEqual((stored(plot).name, stored(plot).tags), ("Writers", ["Committer"]))
        self.assertTrue(stored(door).deleted)

    def test_installing_skips_a_name_a_campaigns_own_role_already_uses(self):
        own = make_role("PLOT", "LetterReader")
        install_default_roles(SYSTEM)
        self.assertEqual(Role.objects.count(), 9)
        self.assertFalse(Role.all_objects.filter(default_key="Plot").exists())
        self.assertEqual(stored(own).tags, ["LetterReader"])

    def test_a_deleted_role_does_not_keep_its_name_from_a_default(self):
        save(Delete(make_role("Plot")), by=ada)
        install_default_roles(SYSTEM)
        self.assertEqual(default("Plot").name, "Plot")

    def test_putting_back_an_edited_default(self):
        install_default_roles(SYSTEM)
        plot = default("Plot")
        edit(plot, name="Writers", tags=["Committer"])
        put_back_default(plot, ada)
        self.assertEqual(
            (stored(plot).name, set(stored(plot).tags)), ("Plot", DEFAULT_ROLES["Plot"])
        )
        self.assertEqual(plot.name, "Plot")  # the caller's object is brought up to date

    def test_putting_back_restores_a_deleted_default(self):
        install_default_roles(SYSTEM)
        plot = default("Plot")
        edit(plot, tags=[])
        save(Delete(plot), by=ada)
        put_back_default(plot, ada)
        self.assertFalse(stored(plot).deleted)
        self.assertEqual(set(stored(plot).tags), DEFAULT_ROLES["Plot"])
        self.assertFalse(plot.deleted)

    def test_putting_back_takes_effect_over_a_deletion_dated_a_little_ahead(self):
        install_default_roles(SYSTEM)
        plot = default("Plot")
        ahead = timezone.now() + datetime.timedelta(seconds=20)
        save(Delete(plot), by=ada, made_at=ahead)
        put_back_default(plot, ada)
        self.assertFalse(stored(plot).deleted)

    def test_putting_back_a_default_whose_name_was_taken_says_so(self):
        install_default_roles(SYSTEM)
        plot = default("Plot")
        save(Delete(plot), by=ada)
        make_role("Plot")
        with self.assertRaisesMessage(Refusal, "already has this name"):
            put_back_default(plot, ada)
        self.assertTrue(stored(plot).deleted)

    def test_a_campaigns_own_role_cannot_be_put_back(self):
        own = make_role("Cooks", "KitchenReader")
        with self.assertRaisesMessage(Refusal, "didn't come with"):
            put_back_default(own, ada)


class RoleRuleTests(BunnyTestCase):
    def assert_refused(self, message, *ops):
        before = (list(Role.all_objects.values()), Change.objects.count())
        with self.assertRaisesMessage(Refusal, message):
            save(*ops, by=SYSTEM)
        self.assertEqual((list(Role.all_objects.values()), Change.objects.count()), before)

    def test_a_role_can_never_include_root(self):
        role = make_role("Plot", "Committer")
        sneaked = Role(name="Sneaked", tags=["root"])
        for ops in (
            (Create(Role(name="All", tags=["Staff", "root"])),),
            (Update(role, {"tags": ["root"]}, versions(role)),),
            (Create(sneaked), Delete(sneaked)),  # so that it could be restored later
        ):
            with self.subTest(ops):
                self.assert_refused("can never include root", *ops)

    def test_unknown_tags_are_refused(self):
        role = make_role("Plot", "Committer")
        for ops in (
            (Create(Role(name="Other", tags=["Wizard"])),),
            (Update(role, {"tags": ["committer"]}, versions(role)),),
        ):
            with self.subTest(ops):
                self.assert_refused("list of tags", *ops)

    def test_tags_must_be_a_list_of_names(self):
        for tags in ("Staff", {"Staff": True}, [["Staff"]], [1]):
            with self.subTest(tags=tags):
                self.assert_refused("list of tag names", Create(Role(name="Odd", tags=tags)))

    def test_two_roles_cannot_share_a_name(self):
        make_role("Éclaireurs")
        other = make_role("Plot")
        for ops in (
            (Create(Role(name="éCLAIREURS")),),
            (Create(Role(name="E\u0301claireurs")),),  # the same letter, typed as two
            (Update(other, {"name": "ÉCLAIREURS"}, versions(other)),),
            (Create(Role(name="Twice")), Create(Role(name="twice"))),
        ):
            with self.subTest(ops):
                self.assert_refused("already has this name", *ops)

    def test_a_role_can_change_the_capitals_of_its_own_name(self):
        role = make_role("plot")
        edit(role, name="Plot")
        self.assertEqual(stored(role).name, "Plot")

    def test_a_deleted_roles_name_can_be_used_and_restoring_it_then_says_why_not(self):
        old = make_role("Plot")
        save(Delete(old), by=ada)
        make_role("plot")
        self.assert_refused("already has this name", Restore(old))
        self.assertTrue(stored(old).deleted)
        # Restoring under another name, in one action, is fine.
        save(Restore(old), Update(old, {"name": "Old plot"}, versions(old)), by=ada)
        self.assertEqual(stored(old).name, "Old plot")

    def test_a_role_needs_a_name_with_no_space_at_either_end(self):
        for name, message in (("", "needs a name"), ("   ", "needs a name"), ("Plot ", "space")):
            with self.subTest(name=name):
                self.assert_refused(message, Create(Role(name=name)))

    def test_a_name_has_nothing_hidden_in_it(self):
        for name, message in (
            ("Pl\not", "control characters"),
            ("Pl\rot", "control characters"),  # not quietly stored as a line break
            ("Plot\t", "control characters"),
            ("Pl\u2028ot", "control characters"),
            ("Pl\u2029ot", "control characters"),
            ("\u202etolP", "direction of writing"),
            ("\u200b", "can be seen"),
            ("\u3164", "can be seen"),
        ):
            with self.subTest(ascii(name)):
                self.assert_refused(message, Create(Role(name=name)))

    def test_names_that_differ_only_in_hidden_characters_are_the_same_name(self):
        make_role("Event lead")
        for name in (
            "Event lead\u200b",  # a zero-width space
            "Event\u00ad lead",  # a soft hyphen
            "Event lead\ufe0f",  # a mark that shows nothing by itself
            "Event lead\u3164",  # a letter that shows as a blank
            "Event lead \u200b",
            "\u200fEvent lead",
            "Event\u00a0lead",  # a space that doesn't break
        ):
            with self.subTest(ascii(name)):
                self.assert_refused("already has this name", Create(Role(name=name)))

    def test_names_that_differ_only_in_runs_of_spaces_are_the_same_name(self):
        make_role("Event lead")
        make_role("Cooks  crew")  # two spaces
        for name in (
            "Event  lead",
            "Event   lead",
            "Event \u00a0lead",  # one of each kind of space
            "Event \u200b lead",  # a hidden character between two
            "Event\u3000lead",  # a wide space
            "Event\u3164lead",  # a letter that shows as a blank
            "Event\u2800lead",  # a symbol that does
            "Cooks crew",
        ):
            with self.subTest(ascii(name)):
                self.assert_refused("already has this name", Create(Role(name=name)))
        make_role("Eventlead")  # no space at all is another name

    def test_hidden_characters_a_name_is_spelled_with_are_kept(self):
        name = "Cooks \U0001f469\u200d\U0001f373"  # with a zero-width joiner
        self.assertEqual(stored(make_role(name)).name, name)

    def test_emptying_a_roles_tags_is_allowed(self):
        role = make_role("Plot", "Committer")
        save(Purge(role, ("tags",)), by=SYSTEM)
        self.assertEqual(stored(role).tags, [])

    def test_a_default_key_is_one_of_the_defaults(self):
        for key in ("Wizard", "plot"):
            with self.subTest(key):
                self.assert_refused("no default Role", Create(Role(name="Mine", default_key=key)))

    def test_a_campaigns_own_role_cannot_stand_in_for_a_default(self):
        director = sorted(DEFAULT_ROLES["Director"])
        for role in (
            Role(name="Mine", default_key="Director"),
            Role(name="Mine", tags=director, default_key="Director"),
            Role(name="Director", tags=["Staff"], default_key="Director"),
        ):
            with self.subTest(name=role.name, tags=len(role.tags)):
                self.assert_refused("as it ships", Create(role))
        install_default_roles(SYSTEM)
        self.assertEqual(set(default("Director").tags), DEFAULT_ROLES["Director"])

    def test_a_default_key_never_changes(self):
        install_default_roles(SYSTEM)
        plot, own = default("Plot"), make_role("Mine")
        for op in (
            Update(plot, {"default_key": ""}, versions(plot)),
            Update(plot, {"default_key": "Medical"}, versions(plot)),
            Update(own, {"default_key": "Plot"}, versions(own)),
            Purge(plot, ("default_key",)),
        ):
            with self.subTest(op):
                self.assert_refused("can't be changed", op)

    def test_only_one_live_role_is_each_default(self):
        install_default_roles(SYSTEM)
        second = Role(name="Plot", tags=sorted(DEFAULT_ROLES["Plot"]), default_key="Plot")
        edit(default("Plot"), name="Writers")
        self.assert_refused("already a Role for this default", Create(second))

    def test_restoring_a_default_over_a_newer_one_says_why_not(self):
        install_default_roles(SYSTEM)
        old = default("Plot")
        edit(old, name="Writers")
        save(Delete(old), by=ada)
        newer = Role(name="Plot", tags=sorted(DEFAULT_ROLES["Plot"]), default_key="Plot")
        save(Create(newer), by=ada)
        self.assert_refused("already a Role for this default", Restore(old))
        with self.assertRaisesMessage(Refusal, "already a Role for this default"):
            put_back_default(old, ada)
        self.assertTrue(stored(old).deleted)

    def test_changes_to_roles_are_always_logged(self):
        role = make_role("Plot")
        self.assertTrue(all(Change.objects.values_list("always_logged", flat=True)))
        self.assertEqual(Change.objects.first().record_id, role.pk)


# Run on its own, in a new Python, so that nothing but start-up can have imported the checks.
ONLY_CORE_SAVE = """
import django
django.setup()
from django.apps import apps
from django.core.management import call_command
from core.save import SYSTEM, Actor, Create, Refusal, save

call_command("migrate", verbosity=0)
Role, Grant = apps.get_model("core", "Role"), apps.get_model("core", "Grant")
person = apps.get_model("people", "Person")()
save(Create(person), by=SYSTEM)
for record, by in (
    (Role(name="All", tags=["root"]), SYSTEM),
    (Grant(person_id=person.pk, tag="nonsense"), SYSTEM),
    (Grant(person_id=person.pk, tag="root"), Actor(person.pk)),
):
    try:
        save(Create(record), by=by)
    except Refusal:
        print("refused")
    else:
        print("saved")
"""


class StartUpTests(BunnyTestCase):
    def test_the_rules_hold_for_a_caller_who_imports_only_core_save(self):
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run(
                [sys.executable, "-c", ONLY_CORE_SAVE],
                cwd=settings.BASE_DIR,
                env={
                    **os.environ,
                    "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings",
                    "BUNNY_DATA_DIR": folder,
                },
                capture_output=True,
                text=True,
            )
        self.assertEqual((done.stdout, done.stderr), ("refused\n" * 3, ""))
