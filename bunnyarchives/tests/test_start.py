"""Starting the site as uvicorn does."""

import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase


class StartTests(SimpleTestCase):
    def test_a_bad_declaration_stops_the_start(self):
        # Declaring this first makes the page's own declaration the second one, which is a
        # mistake. Nothing has asked for a page when it has to be found.
        code = (
            "import django; django.setup()\n"
            "from core.access import SignedIn, declare\n"
            "declare('awaiting_merge.list', SignedIn(), 'do this')\n"
            "import bunnyarchives.asgi\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"},
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(done.returncode, 0, "it started")
        self.assertIn("awaiting_merge.list is declared twice.", done.stderr)
