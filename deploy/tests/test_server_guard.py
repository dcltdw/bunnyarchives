"""test_server.sh breaks things on purpose, so it must never run on a machine that matters."""

import os
import subprocess

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = settings.BASE_DIR / "deploy" / "tests" / "test_server.sh"


class GuardTests(SimpleTestCase):
    def test_it_does_nothing_unless_told_the_machine_is_to_be_thrown_away(self):
        environment = {k: v for k, v in os.environ.items() if k != "BUNNY_THROWAWAY"}
        for values in ({}, {"BUNNY_THROWAWAY": ""}, {"BUNNY_THROWAWAY": "0"}, {"BUNNY_THROWAWAY": "yes"}):
            with self.subTest(values):
                done = subprocess.run(
                    ["bash", str(SCRIPT)],
                    env={**environment, **values},
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                self.assertIn("BUNNY_THROWAWAY=1", done.stderr)
