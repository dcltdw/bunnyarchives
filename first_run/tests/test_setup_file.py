"""BUNNY_SETUP_FILE: the wizard's answers, written in advance."""

import os
import subprocess
import sys
from io import StringIO

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import override_settings

from core import ops, policies
from first_run.models import SetupState
from first_run.tests.helpers import (
    ADA,
    BEA,
    EDITION,
    HOLDERS,
    LIMITS,
    SITE,
    WAIVERS,
    NewSiteTestCase,
)
from people.models import Person

GOOD = """
site-name = "Stoneharbor"
time-zone = "Europe/London"
root-min = 3
root-max = 5
rulebook-edition = "Third edition"

[[waiver]]
name = "General waiver"
version = "2027"

[[waiver]]
name = "Weapons waiver"
version = "1"

[[root-holder]]
name = "Ada Example"
email = "ada@example.org"

[[root-holder]]
name = "Bea Example"
email = "bea@example.org"
"""

# What is wrong with a file, and words the refusal has to say.
BAD = {
    "root-min = 1": "minimum must be ≥ 2",
    "root-min = 5": "maximum can't be less than the minimum",
    'root-min = "3"': "root-min",
    "root-min = true": "root-min has to be a whole number",
    "root-max = true": "root-max has to be a whole number",
    "root-min = 2.5": "root-min",
    'site-name = ""': "site-name",
    'site-name = " padded "': "site-name",
    "site-name = 3": "site-name",
    'time-zone = "Mars/Olympus"': "time-zone",
    'rulebook-edition = ""': "rulebook-edition",
    'root_min = 3': "root_min",
    'waiver = "General"': "waiver",
    '[[waiver]]\nname = "General"': "waiver",
    '[[waiver]]\nname = "General"\nversion = 1': "waiver",
    '[[waiver]]\nname = "A"\nversion = "1"\n[[waiver]]\nname = "a"\nversion = "2"': "waiver",
    '[[root-holder]]\nname = "Ada"': "root-holder",
    '[[root-holder]]\nname = "Ada"\nemail = "not an address"': "root-holder",
    '[[root-holder]]\nname = ""\nemail = "ada@example.org"': "root-holder",
    (
        '[[root-holder]]\nname = "A"\nemail = "ada@example.org"\n'
        '[[root-holder]]\nname = "B"\nemail = "ADA@example.org "'
    ): "root-holder",
    "root-max = 2\n" + "".join(
        f'[[root-holder]]\nname = "P{n}"\nemail = "p{n}@example.org"\n' for n in range(3)
    ): "root-holder",
    "this is not TOML": "TOML",
    "root-max = 1000000": "root-max can be 999999 at the most",
    "root-min = 1000000\nroot-max = 1000001": "root-min can be 999999 at the most",
    "root-max = " + "9" * 5000: "can't be read",
    "x = " + "[" * 100_000 + "]" * 100_000: "too deep",
}


class BadFileTests(NewSiteTestCase):
    def test_a_bad_setup_file_is_refused_with_the_reason(self):
        for text, reason in BAD.items():
            with self.subTest(text):
                self.setup_file(text)
                with self.assertRaisesMessage(CommandError, reason):
                    call_command("start_setup", stdout=StringIO())
        self.assertEqual(SetupState.all_objects.count(), 0)  # no code was made

    def test_a_name_in_the_file_is_never_printed_raw(self):
        self.setup_file('"\\u001b[2Jwiped" = 1')
        with self.assertRaises(CommandError) as raised:
            call_command("start_setup", stdout=StringIO())
        self.assertNotIn("\x1b", str(raised.exception))
        self.assertIn("wiped", str(raised.exception))

    def test_a_file_that_isnt_there_is_refused(self):
        with override_settings(SETUP_FILE="/nowhere/setup.toml"):
            with self.assertRaisesMessage(CommandError, "setup file"):
                call_command("start_setup", stdout=StringIO())

    def test_the_wizard_says_so_if_the_file_goes_bad_part_way(self):
        path = self.setup_file("root-min = 2")
        self.wizard()
        path.write_text("root-min = 1")
        response = self.client.post(SITE, {"site_name": "New", "time_zone": "UTC"})
        self.assertContains(response, "minimum must be ≥ 2")
        self.assertEqual(ops.get("site-name"), "bunnyarchives")

    def test_nothing_of_the_file_is_shown_before_the_code(self):
        self.setup_file("root-min = 1")
        response = self.client.get("/setup/")
        self.assertNotContains(response, "minimum")


class GoodFileTests(NewSiteTestCase):
    def test_it_fills_in_the_answers_and_saves_none_of_them(self):
        self.setup_file(GOOD)
        self.wizard()
        site = self.client.get(SITE)
        self.assertContains(site, 'value="Stoneharbor"')
        self.assertContains(site, '<option value="Europe/London" selected>')
        limits = self.client.get(LIMITS)
        self.assertContains(limits, 'name="min" value="3"')
        self.assertContains(limits, 'name="max" value="5"')
        self.assertContains(limits, "from the setup file")
        self.assertContains(self.client.get(EDITION), 'value="Third edition"')
        self.assertContains(self.client.get(WAIVERS), 'value="General waiver"')
        self.assertContains(self.client.get(HOLDERS), 'value="ada@example.org"')
        self.assertEqual(ops.get("site-name"), "bunnyarchives")
        self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})
        self.assertIsNone(policies.get("rulebook-edition"))
        self.assertEqual(policies.get("required-waivers"), [])
        self.assertFalse(Person.all_objects.exists())

    def test_the_largest_number_it_takes_the_wizard_takes_too(self):
        self.setup_file("root-max = 999999")
        self.wizard()
        response = self.client.post(LIMITS, {"min": "2", "max": "999999"})
        self.assertRedirects(response, EDITION, fetch_redirect_response=False)

    def test_it_offers_the_next_waiver_and_root_holder_it_names(self):
        self.setup_file(GOOD)
        self.wizard()
        self.client.post(WAIVERS, {"name": "General waiver", "version": "2027"})
        self.assertContains(self.client.get(WAIVERS), 'value="Weapons waiver"')
        self.add_holder("Ada Example", ADA)
        response = self.client.get(HOLDERS)
        self.assertContains(response, f'value="{BEA}"')
        self.assertNotContains(response, f'value="{ADA}"')

    def test_what_has_been_saved_is_shown_instead(self):
        self.setup_file(GOOD)
        self.wizard()
        self.client.post(SITE, {"site_name": "Elsewhere", "time_zone": "UTC"})
        response = self.client.get(SITE)
        self.assertContains(response, 'value="Elsewhere"')
        self.assertNotContains(response, "Stoneharbor")

    def test_the_example_file_is_good_and_names_nobody_real(self):
        path = settings.BASE_DIR / "docs" / "setup-file.example.toml"
        text = path.read_text(encoding="utf-8")
        with override_settings(SETUP_FILE=str(path)):
            self.wizard()
            holders = self.client.get(HOLDERS)
        self.assertContains(holders, "@example.org")
        for line in text.splitlines():
            if "@" in line:
                self.assertIn("@example.org", line)

    def test_the_setting_comes_from_the_environment(self):
        code = (
            "import django; django.setup()\n"
            "from django.conf import settings\n"
            "print(settings.SETUP_FILE)\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings",
                "BUNNY_SETUP_FILE": "/somewhere/setup.toml",
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.stdout.strip(), "/somewhere/setup.toml", done.stderr)
