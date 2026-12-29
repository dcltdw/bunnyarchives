"""`manage.py start_setup`."""

from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.test import Client

from core.save import SYSTEM
from first_run.management.commands import start_setup
from first_run.models import SetupState
from first_run.tests.helpers import ADA, BEA, HOLDERS, SITE, NewSiteTestCase, code_in
from people import second_step
from people.models import Person


class StartSetupTests(NewSiteTestCase):
    def test_it_prints_a_code_and_where_to_type_it(self):
        out = StringIO()
        call_command("start_setup", stdout=out)
        said = out.getvalue()
        self.assertIsNotNone(code_in(said))
        self.assertIn("/setup/", said)
        self.assertIn("24 hours", said)
        self.assertIn("once", said)

    def test_each_code_is_new(self):
        self.assertEqual(len({self.start_setup() for _ in range(5)}), 5)
        self.assertEqual(SetupState.all_objects.count(), 1)

    def test_start_setup_again_replaces_the_code(self):
        old = self.start_setup()
        inside = self.wizard(Client())  # the second code, already in use
        new = self.start_setup()
        self.assertContains(self.enter(old), "That is not the code")
        # Whoever was let in by an earlier code is out, part way through or not.
        self.assertRedirects(inside.get(SITE), "/setup/", fetch_redirect_response=False)
        response = inside.post(HOLDERS, {"name": "Eve", "email": "eve@example.org"})
        self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertFalse(Person.all_objects.exists())
        self.assertRedirects(self.enter(new), SITE, fetch_redirect_response=False)

    def test_a_bad_file_still_shuts_out_whoever_was_let_in(self):
        inside = self.wizard(Client())
        self.setup_file("root-min = 1")
        with self.assertRaisesMessage(CommandError, "earlier one has stopped working"):
            call_command("start_setup", stdout=StringIO())
        self.assertRedirects(inside.get(SITE), "/setup/", fetch_redirect_response=False)

    def test_a_bad_file_still_stops_a_code_that_has_not_been_used(self):
        code = self.start_setup()
        self.setup_file("root-min = 1")
        with self.assertRaises(CommandError):
            call_command("start_setup", stdout=StringIO())
        self.setup_file("root-min = 2")
        self.assertContains(self.enter(code), "no code that works now")

    def test_on_a_site_that_is_set_up_it_refuses(self):
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.add_waiver()
        self.set_edition()
        before = SetupState.objects.get()
        self.setup_file("this is not TOML")  # which isn't read on a site that is set up
        with self.assertRaisesMessage(CommandError, "already been set up"):
            call_command("start_setup", stdout=StringIO())
        self.assertEqual(SetupState.objects.get().code_hash, before.code_hash)

    def test_it_says_which_database_folder_before_anything_can_go_wrong(self):
        # As a wrong BUNNY_DATA_DIR would otherwise show only as some error from the database.
        out = StringIO()
        with mock.patch.object(start_setup, "finish_if_ready", side_effect=DatabaseError("x")):
            with self.assertRaises(DatabaseError):
                call_command("start_setup", stdout=out)
        self.assertIn(f"Database folder: {settings.DATA_DIR}", out.getvalue())

    def test_it_still_refuses_after_an_authenticator_reset(self):
        ada = self.root_holder(ADA)
        self.root_holder(BEA)
        self.add_waiver()
        self.set_edition()
        second_step.reset(ada, by=SYSTEM)
        with self.assertRaisesMessage(CommandError, "already been set up"):
            call_command("start_setup", stdout=StringIO())

    def test_it_opens_a_site_that_has_all_it_needs_already(self):
        # As a development database might, with everything given from the shell.
        from first_run import setup

        setup_finishes = setup.finish_if_ready
        setup.finish_if_ready = lambda: False  # as if there had been no wizard at the time
        try:
            self.root_holder(ADA)
            self.root_holder(BEA)
            self.add_waiver()
            self.set_edition()
        finally:
            setup.finish_if_ready = setup_finishes
        self.assertTrue(setup.is_locked())
        with self.assertRaisesMessage(CommandError, "already been set up"):
            call_command("start_setup", stdout=StringIO())
        self.assertFalse(setup.is_locked())
