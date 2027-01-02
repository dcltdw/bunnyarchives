"""The setup wizard."""

import datetime
import logging
import sys
from contextlib import contextmanager
from unittest import mock

from django.core.signals import got_request_exception
from django.db import connection
from django.test import Client, override_settings
from django.urls import get_resolver
from django.utils import timezone
from django.views.debug import ExceptionReporter

from core import ops, policies
from core.models import Change, Role
from core.save import SYSTEM, Delete, Refusal, save
from core.tests.test_pages import every_route
from first_run import views
from first_run.models import SetupState
from first_run.setup import is_locked
from first_run.tests.helpers import (
    ADA,
    BEA,
    CAT,
    CLOSE,
    DONE,
    EDITION,
    HOLDERS,
    LIMITS,
    PASSWORD,
    SITE,
    STEPS,
    WAIVERS,
    NewSiteTestCase,
    reissue,
    shown_password,
    undone_afterwards,
)
from people import sign_in, temporary
from people.models import Authenticator, Person
from people.tests.helpers import at, meanwhile, same_browser

NOBODY = "00000000-0000-4000-8000-000000000000"


def everything_written():
    """Every value the change log holds."""
    return str(list(Change.objects.values_list("before", "after")))


class GateTests(NewSiteTestCase):
    posts = {
        SITE: {"site_name": "Taken", "time_zone": "UTC"},
        LIMITS: {"min": "3", "max": "3"},
        EDITION: {"edition": "Taken"},
        WAIVERS: {"name": "Taken", "version": "1"},
        HOLDERS: {"name": "Eve", "email": "eve@example.org"},
        DONE: {},
    }

    def assert_shut_out(self, client, holder):
        posts = self.posts | {reissue(holder): {"seen": ""}}
        for address, data in posts.items():
            with self.subTest(address):
                for response in (client.get(address), client.post(address, data)):
                    self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertEqual(ops.get("site-name"), "bunnyarchives")
        self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})
        self.assertIsNone(policies.get("rulebook-edition"))
        self.assertEqual(policies.get("required-waivers"), [])
        self.assertEqual(list(Person.all_objects.values_list("pk", flat=True)), [holder.pk])
        self.assertEqual(Person.all_objects.get().password, holder.password)

    def test_every_page_of_the_wizard_is_listed_here(self):
        routes = every_route(get_resolver("first_run.urls").url_patterns)
        # And the code, the new password, and closing.
        self.assertEqual(len(list(routes)), len(STEPS) + 3)

    def test_the_wizard_needs_the_code(self):
        holder = self.root_holder(ADA, app=False)
        holder.refresh_from_db()
        self.assert_shut_out(self.client, holder)
        code = self.start_setup()
        self.assert_shut_out(self.client, holder)  # one being there lets nobody in
        for number in range(5):
            response = self.enter(f"aaaa-aaaa-aaaa-aaa{number + 2}")
            self.assertContains(response, "That is not the code")
        response = self.enter(code)  # the right one, too late
        self.assertContains(response, "no code that works now")
        self.assert_shut_out(self.client, holder)

    def test_a_later_code_once_used_shuts_out_the_earlier_browser(self):
        holder = self.root_holder(ADA, app=False)
        holder.refresh_from_db()
        self.wizard()
        later = self.wizard(Client())  # start_setup again, and typed somewhere else
        self.assert_shut_out(self.client, holder)
        self.assertEqual(later.get(SITE).status_code, 200)

    def test_four_wrong_tries_still_leave_one(self):
        code = self.start_setup()
        for _ in range(4):
            self.enter("aaaa-aaaa-aaaa-aaaa")
        self.assertRedirects(self.enter(code), SITE, fetch_redirect_response=False)

    def test_an_empty_box_is_not_a_try(self):
        code = self.start_setup()
        for _ in range(8):
            self.enter("  ")
        self.assertRedirects(self.enter(code), SITE, fetch_redirect_response=False)

    def test_signing_out_of_the_same_browser_closes_the_wizard_there(self):
        self.wizard()
        password = self.add_holder("Ada", ADA)
        self.client.post("/sign-in/", {"email": ADA, "password": password})
        self.assertIn("_auth_user_id", self.client.session)
        self.assertIn("setup_entered", self.client.session)  # still the same person's browser
        self.client.post("/sign-out/")
        self.assertRedirects(self.client.get(SITE), "/setup/", fetch_redirect_response=False)

    def test_a_session_that_has_run_out_is_shut_out(self):
        holder = self.root_holder(ADA, app=False)
        holder.refresh_from_db()
        start = timezone.now()
        with at(start):
            self.wizard()
        with at(start + datetime.timedelta(hours=24, seconds=1)):
            self.assert_shut_out(self.client, holder)

    def test_the_code_is_never_in_an_address_or_sent_back(self):
        code = self.start_setup()
        response = self.client.get("/setup/", {"code": code})
        self.assertNotContains(response, code)
        self.assertNotIn("setup_entered", self.client.session)
        self.assertContains(response, '<form method="post" action="/setup/">')
        for wrong in (code + "x", "zzzz-zzzz"):
            response = self.enter(wrong)
            self.assertNotContains(response, wrong)
        response = self.enter(code)
        self.assertNotIn(code, response["Location"])
        self.assertNotIn(code, str(dict(self.client.session)))

    def test_the_code_form_is_checked_as_every_form_is(self):
        code = self.start_setup()
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post("/setup/", {"code": code}).status_code, 403)
        self.assertNotIn("setup_entered", client.session)

    def test_the_right_code_sent_again_by_the_same_browser_leads_on(self):
        code = self.start_setup()
        self.assertRedirects(self.enter(code), SITE, fetch_redirect_response=False)
        self.assertRedirects(self.enter(code), SITE, fetch_redirect_response=False)
        self.assertContains(self.enter(code, Client()), "no code that works now")

    def test_every_page_of_the_wizard_can_close_it(self):
        self.wizard()
        for address in STEPS:
            with self.subTest(address):
                self.assertContains(self.client.get(address), 'action="/setup/close/"')
        response = self.client.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertContains(response, 'action="/setup/close/"')
        self.assertNotContains(Client().get("/setup/"), 'action="/setup/close/"')

    def test_closing_it_ends_this_browsers_access(self):
        self.wizard()
        self.client.post(SITE, {"site_name": "Stoneharbor", "time_zone": "UTC"})
        other = same_browser(self.client)
        response = self.client.get(CLOSE)  # a link closes nothing
        self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertEqual(self.client.get(SITE).status_code, 200)
        self.assertContains(self.client.post(CLOSE), "closed on this browser")
        for client in (self.client, other):
            self.assertRedirects(client.get(SITE), "/setup/", fetch_redirect_response=False)
            response = client.post(SITE, {"site_name": "Taken", "time_zone": "UTC"})
            self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertEqual(ops.get("site-name"), "Stoneharbor")

    def test_closing_it_is_checked_as_every_form_is(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(CLOSE).status_code, 403)

    def test_once_in_the_code_page_leads_on(self):
        self.wizard()
        self.assertRedirects(self.client.get("/setup/"), SITE, fetch_redirect_response=False)

    def test_no_page_of_it_is_stored_by_the_browser(self):
        self.assertIn("no-store", self.client.get("/setup/")["Cache-Control"])
        self.wizard()
        for address in STEPS:
            with self.subTest(address):
                response = self.client.get(address)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertContains(response, "Anyone can see this page")


class StepTests(NewSiteTestCase):
    def setUp(self):
        self.wizard()

    def test_each_step_saves_and_leads_to_the_next(self):
        for address, data, following in (
            (SITE, {"site_name": "Stoneharbor", "time_zone": "Europe/London"}, LIMITS),
            (LIMITS, {"min": "3", "max": "5"}, EDITION),
            (EDITION, {"edition": "Third"}, WAIVERS),
        ):
            with self.subTest(address):
                response = self.client.post(address, data)
                self.assertRedirects(response, following, fetch_redirect_response=False)
        self.assertEqual(ops.get("site-name"), "Stoneharbor")
        self.assertEqual(ops.get("time-zone"), "Europe/London")
        self.assertEqual(policies.get("root-holders"), {"min": 3, "max": 5})
        self.assertEqual(policies.get("rulebook-edition"), "Third")
        # In the program's name, not in anyone's.
        saved = Change.objects.filter(record_kind__in=("ops_parameter", "policy_value"))
        self.assertTrue(saved.exists())
        self.assertFalse(saved.exclude(actor_id=None).exists())

    def test_what_isnt_allowed_is_refused_with_the_reason(self):
        for address, data, reason in (
            (SITE, {"site_name": " x ", "time_zone": "UTC"}, "start or end with a space"),
            (SITE, {"site_name": "Stoneharbor", "time_zone": "Mars/Olympus"}, "time zone"),
            (LIMITS, {"min": "1", "max": "4"}, "minimum must be ≥ 2"),
            (LIMITS, {"min": "3", "max": "2"}, "maximum can&#x27;t be less"),
            (LIMITS, {"min": "two", "max": "4"}, "whole number"),
            (EDITION, {"edition": ""}, "edition"),
            (WAIVERS, {"name": "", "version": "1"}, "needs a name"),
            (HOLDERS, {"name": "Ada", "email": "not an address"}, "email"),
        ):
            with self.subTest(address, data=data):
                self.assertContains(self.client.post(address, data), reason)
        # One thing wrong on a page saves nothing from it.
        self.assertEqual(ops.get("site-name"), "bunnyarchives")
        self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})
        self.assertFalse(Person.all_objects.exists())

    def test_a_stale_tab_doesnt_undo_a_later_change(self):
        for address, data, later, read in (
            (
                SITE,
                {"site_name": "Older", "time_zone": "UTC"},
                lambda: ops.change("site-name", "Newer", by=SYSTEM),
                lambda: ops.get("site-name"),
            ),
            (
                LIMITS,
                {"min": "2", "max": "3"},
                lambda: policies.change("root-holders", {"min": 3, "max": 5}, by=SYSTEM),
                lambda: policies.get("root-holders"),
            ),
            (
                EDITION,
                {"edition": "Older"},
                lambda: policies.change("rulebook-edition", "Newer", by=SYSTEM),
                lambda: policies.get("rulebook-edition"),
            ),
        ):
            with self.subTest(address):
                seen = self.client.get(address).context["seen"]
                later()
                stands = read()
                response = self.client.post(address, data | seen)
                self.assertContains(response, "changed since")
                self.assertEqual(read(), stands)

    def test_sending_a_step_twice_is_not_an_error(self):
        data = {"site_name": "Stoneharbor", "time_zone": "UTC"}
        data |= self.client.get(SITE).context["seen"]
        self.client.post(SITE, data)
        self.assertRedirects(self.client.post(SITE, data), LIMITS, fetch_redirect_response=False)

    def test_the_header_shows_the_name_that_is_saved_not_the_one_typed(self):
        ops.change("site-name", "Saved name", by=SYSTEM)
        data = {"site_name": " Typed ", "time_zone": "UTC"}
        response = self.client.post(SITE, data | self.client.get(SITE).context["seen"])
        self.assertContains(response, 'value=" Typed "')
        self.assertContains(response, '<a href="/">Saved name</a>')

    def test_the_maximum_cant_be_below_the_holders_there_are(self):
        for number, email in enumerate((ADA, BEA, CAT)):
            self.add_holder(f"Person {number}", email)
        response = self.client.post(LIMITS, {"min": "2", "max": "2"})
        self.assertContains(response, "3 people hold root now")
        self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})

    def test_waivers_are_added_and_removed(self):
        self.client.post(WAIVERS, {"name": "General waiver", "version": "1"})
        self.client.post(WAIVERS, {"name": "General waiver", "version": "1"})  # sent twice
        self.client.post(WAIVERS, {"name": "Weapons waiver", "version": "3"})
        waivers = policies.get("required-waivers")
        self.assertEqual([each["name"] for each in waivers], ["General waiver", "Weapons waiver"])
        response = self.client.post(WAIVERS, {"name": "general waiver", "version": "2"})
        self.assertContains(response, "same name")
        self.client.post(WAIVERS, {"remove": waivers[0]["id"]})
        self.client.post(WAIVERS, {"remove": waivers[0]["id"]})
        self.assertEqual(policies.get("required-waivers"), [waivers[1]])

    def test_the_wizard_makes_accounts_with_temporary_passwords_shown_once(self):
        lines = []

        class Keep(logging.Handler):
            def emit(self, record):
                lines.append(self.format(record))

        keep = Keep(level=1)
        for name in ("", "django", "django.request", "django.db.backends", "people", "core"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.addHandler(keep)
            self.addCleanup(logger.removeHandler, keep)
            logger.setLevel(1)
        with override_settings(DEBUG=True):  # Django then logs every query with its values
            response = self.client.post(HOLDERS, {"name": "Ada", "email": " Ada@Example.org "})
        password = shown_password(response)
        self.assertIsNotNone(password)
        self.assertEqual(response.status_code, 200)  # not sent on to another address
        self.assertIn("no-store", response["Cache-Control"])
        ada = Person.objects.get()
        self.assertEqual((ada.name, ada.email), ("Ada", ADA))
        self.assertTrue(ada.must_change_password)
        self.assertTrue(ada.check_password(password))
        self.assertEqual(list(ada_tags(ada)), ["root"])
        for where in (
            "\n".join(lines),
            everything_written(),
            str(dict(response.headers)),
            str(response.cookies),
            str(dict(self.client.session)),
        ):
            self.assertNotIn(password, where)
        for address in (HOLDERS, DONE, "/setup/site/", "/sign-in/"):
            self.assertNotContains(self.client.get(address), password)
        self.assertFalse(Change.objects.exclude(actor_id=None).exists())

    def test_passwords_are_hashed_before_the_database_is_locked(self):
        outside = len(connection.savepoint_ids)  # the test's own transaction
        depths = []

        def noting(module):
            real = module.hash_password

            def noted(raw):
                depths.append(len(connection.savepoint_ids))
                return real(raw)

            return mock.patch.object(module, "hash_password", noted)

        with noting(temporary), noting(sign_in):
            self.add_holder("Ada", ADA)
            ada = Person.objects.get()
            seen = temporary.password_seen(ada)
            response = self.client.post(reissue(ada), {"seen": seen})
        self.assertIsNotNone(shown_password(response))
        self.assertEqual(depths, [outside, outside])

    def test_nothing_is_written_if_the_code_is_replaced_while_a_password_is_hashed(self):
        with meanwhile(temporary, "hash_password", self.start_setup):
            response = self.client.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertFalse(Person.all_objects.exists())
        self.wizard()
        self.add_holder("Ada", ADA)
        ada = Person.objects.get()
        seen = temporary.password_seen(ada)
        with meanwhile(sign_in, "hash_password", self.start_setup):
            response = self.client.post(reissue(ada), {"seen": seen})
        self.assertRedirects(response, "/setup/", fetch_redirect_response=False)
        self.assertEqual(Person.objects.get().password, ada.password)

    def test_an_intended_holder_with_an_account_is_told_the_way_round(self):
        self.person(BEA)
        response = self.client.post(HOLDERS, {"name": "Bea", "email": BEA})
        self.assertContains(response, "another email address")
        self.assertContains(response, "in root mode")
        self.add_holder("Ada", ADA)
        response = self.client.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertContains(response, "it holds root")
        self.assertNotContains(response, "in root mode")
        gone = self.person(CAT)
        save(Delete(gone), by=SYSTEM)
        response = self.client.post(HOLDERS, {"name": "Cat", "email": CAT})
        self.assertContains(response, "deleted account")

    def test_the_setup_files_holders_who_have_accounts_are_named(self):
        holders = "".join(
            f'[[root-holder]]\nname = "{name}"\nemail = "{email}"\n'
            for name, email in (("Bea", BEA), ("Cat", CAT), ("Ada", ADA))
        )
        self.setup_file(holders)
        self.person(BEA)
        self.add_holder("Ada", ADA)
        response = self.client.get(HOLDERS)
        self.assertContains(response, f'value="{CAT}"')  # offered
        told = [each["email"] for each in response.context["cannot_add"]]
        self.assertEqual(told, [BEA])  # not Ada, who has been added
        self.assertContains(response, "The setup file names Bea")
        self.assertContains(response, "another email address")

    def test_sending_the_form_again_makes_nothing_twice(self):
        self.add_holder("Ada", ADA)
        response = self.client.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertIsNone(shown_password(response))
        self.assertContains(response, "already an account")
        self.assertEqual(Person.all_objects.count(), 1)

    def test_an_account_that_is_there_already_isnt_given_root(self):
        bea = self.person(BEA)
        response = self.client.post(HOLDERS, {"name": "Bea", "email": BEA})
        self.assertContains(response, "already an account")
        self.assertEqual(list(ada_tags(bea)), [])

    def test_no_account_is_left_if_root_cant_be_given(self):
        with mock.patch.object(views.setup, "give", side_effect=Refusal("Not today.")):
            response = self.client.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertContains(response, "Not today.")
        self.assertFalse(Person.all_objects.exists())

    def test_no_more_holders_than_the_maximum(self):
        self.client.post(LIMITS, {"min": "2", "max": "2"})
        self.add_holder("Ada", ADA)
        self.add_holder("Bea", BEA)
        response = self.client.post(HOLDERS, {"name": "Cat", "email": CAT})
        self.assertContains(response, "No more than 2 people")
        self.assertEqual(Person.all_objects.count(), 2)
        self.assertNotContains(self.client.get(HOLDERS), 'name="email"')

    def test_a_lost_temporary_password_can_be_replaced(self):
        first = self.add_holder("Ada", ADA)
        ada = Person.objects.get()
        seen = self.client.get(HOLDERS).context["holders"][0]["seen"]
        response = self.client.post(reissue(ada), {"seen": seen})
        second = shown_password(response)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        ada.refresh_from_db()
        self.assertTrue(ada.check_password(second) and ada.must_change_password)
        # Sent again, as by a reload, it doesn't set a third.
        again = self.client.post(reissue(ada), {"seen": seen})
        self.assertIsNone(shown_password(again))
        self.assertContains(again, "has been changed since")
        ada.refresh_from_db()
        self.assertTrue(ada.check_password(second))

    def test_a_link_sets_no_password(self):
        self.add_holder("Ada", ADA)
        ada = Person.objects.get()
        response = self.client.get(reissue(ada))
        self.assertRedirects(response, HOLDERS, fetch_redirect_response=False)
        self.assertEqual(Person.objects.get().password, ada.password)

    def test_a_holders_own_password_is_checked_against_their_name_while_setting_up(self):
        temporary = self.add_holder("Quenby Zorblatt", ADA)
        holder = Client()
        holder.post("/sign-in/", {"email": ADA, "password": temporary})
        chosen = "zorblatt-quenby-2027"
        data = {"current_password": temporary, "new_password": chosen}
        response = holder.post("/change-password/", data | {"new_password_again": chosen})
        self.assertContains(response, "Without your name and email address in it")
        self.assertTrue(Person.objects.get().check_password(temporary))

    def test_only_a_holder_without_an_app_gets_a_new_password(self):
        ada = self.root_holder(ADA)  # has set up an app
        bea = self.person(BEA)  # holds nothing
        for person in (ada, bea):
            with self.subTest(person.email):
                before = Person.objects.get(pk=person.pk).password
                seen = temporary.password_seen(person)
                response = self.client.post(reissue(person), {"seen": seen})
                self.assertIsNone(shown_password(response))
                self.assertEqual(Person.objects.get(pk=person.pk).password, before)
        self.assertEqual(self.client.post(f"{HOLDERS}{NOBODY}/password/").status_code, 200)

    def test_an_error_report_shows_no_temporary_password(self):
        reports, made = [], []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        real = temporary.make_temporary_password

        def noted():
            made.append(real())
            return made[-1]

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        self.client.raise_request_exception = False
        for module, name in ((views.setup, "give"), (temporary, "save"), (views, "render")):
            with self.subTest(name):
                breaks = RuntimeError("broke")
                with (
                    mock.patch.object(temporary, "make_temporary_password", noted),
                    mock.patch.object(module, name, side_effect=breaks),
                    self.assertLogs("django.request", "ERROR"),
                ):
                    data = {"name": "Ada", "email": f"{name}@example.org"}
                    self.assertEqual(self.client.post(HOLDERS, data).status_code, 500)
                self.assertIn("RuntimeError", reports[-1])
                self.assertNotIn(made[-1], reports[-1])

    def test_an_error_report_shows_no_name_or_address_that_was_typed(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        self.client.raise_request_exception = False
        with (
            mock.patch.object(views.setup, "add_root_holder", side_effect=RuntimeError("x")),
            self.assertLogs("django.request", "ERROR"),
        ):
            data = {"name": "Unmistakable Name", "email": "unmistakable@example.org"}
            self.assertEqual(self.client.post(HOLDERS, data).status_code, 500)
        self.assertIn("RuntimeError", reports[0])
        self.assertNotIn("Unmistakable", reports[0])
        self.assertNotIn("unmistakable@", reports[0])

    def test_an_error_report_shows_no_setup_code(self):
        reports = []

        def report(sender, request, **kwargs):
            reporter = ExceptionReporter(request, *sys.exc_info())
            reports.append(reporter.get_traceback_text() + reporter.get_traceback_html())

        got_request_exception.connect(report)
        self.addCleanup(got_request_exception.disconnect, report)
        code = self.start_setup()
        hashed = SetupState.objects.get().code_hash
        client = Client(raise_request_exception=False)
        with (
            mock.patch.object(views.setup, "install_default_roles", side_effect=RuntimeError("x")),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.assertEqual(client.post("/setup/", {"code": code}).status_code, 500)
        self.assertIn("RuntimeError", reports[0])
        self.assertNotIn(code, reports[0])
        self.assertNotIn(code.replace("-", ""), reports[0])
        with (
            mock.patch.object(views.setup, "save", side_effect=RuntimeError("x")),
            self.assertLogs("django.request", "ERROR"),
        ):
            self.assertEqual(client.post("/setup/", {"code": code}).status_code, 500)
        self.assertNotIn(code, reports[1])
        self.assertNotIn(hashed, reports[1])  # nor its hash, which is a credential too

    def test_the_wizard_can_be_stopped_and_continued(self):
        self.client.post(SITE, {"site_name": "Stoneharbor", "time_zone": "UTC"})
        self.client.post(LIMITS, {"min": "3", "max": "5"})
        self.client.post(EDITION, {"edition": "Third"})
        self.client.post(WAIVERS, {"name": "General waiver", "version": "1"})
        self.add_holder("Ada", ADA)
        lines = Change.objects.exclude(record_kind="setup_state").count()

        later = self.wizard(Client())  # start_setup again, in another browser
        self.assertContains(later.get(SITE), 'value="Stoneharbor"')
        self.assertContains(later.get(LIMITS), 'name="min" value="3"')
        self.assertContains(later.get(EDITION), 'value="Third"')
        self.assertContains(later.get(WAIVERS), "General waiver")
        self.assertContains(later.get(HOLDERS), ADA)
        later.post(SITE, {"site_name": "Stoneharbor", "time_zone": "UTC"})
        later.post(LIMITS, {"min": "3", "max": "5"})
        later.post(EDITION, {"edition": "Third"})
        later.post(WAIVERS, {"name": "General waiver", "version": "1"})
        later.post(HOLDERS, {"name": "Ada", "email": ADA})
        self.assertEqual(Change.objects.exclude(record_kind="setup_state").count(), lines)
        self.assertEqual(Role.objects.count(), 9)
        self.assertEqual(len(policies.get("required-waivers")), 1)
        self.assertEqual(Person.all_objects.count(), 1)

    def test_the_done_page_says_what_is_still_needed(self):
        self.add_holder("Ada", ADA)
        response = self.client.get(DONE)
        self.assertContains(response, "Not yet")
        self.assertContains(response, ADA)
        self.assertContains(response, 'href="/sign-in/"')
        self.assertContains(response, "(0 so far)")


def ada_tags(person):
    from core.grants import tags_of

    return tags_of(person.pk)


class MeanwhileTests(NewSiteTestCase):
    """Whoever may write is asked again in the transaction that writes."""

    def lift(self):
        self.root_holder("first@example.org")
        self.root_holder("second@example.org")
        self.add_waiver()
        self.set_edition()

    def start_again(self):
        self.start_setup()

    def test_nothing_is_written_if_the_site_opens_or_the_code_is_replaced_meanwhile(self):
        self.wizard()
        password = self.add_holder("Ada", ADA)
        ada = Person.objects.get()
        writes = {
            SITE: {"site_name": "Taken", "time_zone": "UTC"},
            LIMITS: {"min": "3", "max": "3"},
            EDITION: {"edition": "Taken"},
            WAIVERS: {"name": "Taken", "version": "1"},
            HOLDERS: {"name": "Eve", "email": "eve@example.org"},
            reissue(ada): {"seen": temporary.password_seen(ada)},
        }
        for what, other, status in (
            ("start_setup was run again", self.start_again, 302),
            ("the site opened", self.lift, 404),
        ):
            for address, data in writes.items():
                with self.subTest(what, address=address), undone_afterwards():
                    self.wizard()
                    with meanwhile(views, "load_setup_file", other):
                        response = self.client.post(address, data)
                    self.assertEqual(response.status_code, status)
                    self.assertIsNone(shown_password(response))
                    self.assertEqual(ops.get("site-name"), "bunnyarchives")
                    self.assertEqual(policies.get("root-holders"), {"min": 2, "max": 4})
                    self.assertFalse(Person.all_objects.filter(email="eve@example.org").exists())
                    self.assertTrue(Person.objects.get(pk=ada.pk).check_password(password))
                    if what == "start_setup was run again":
                        self.assertIsNone(policies.get("rulebook-edition"))
                        self.assertEqual(policies.get("required-waivers"), [])
                    else:  # only what lifting it put there
                        self.assertEqual(policies.get("rulebook-edition"), "First edition")
                        names = [each["name"] for each in policies.get("required-waivers")]
                        self.assertEqual(names, ["General waiver"])


class OpensOnceWonTests(NewSiteTestCase):
    def test_the_lock_lifts_when_enough_root_holders_have_set_up_their_app(self):
        self.wizard()
        self.client.post(EDITION, {"edition": "First"})
        self.client.post(WAIVERS, {"name": "General waiver", "version": "1"})
        ada = self.add_holder("Ada", ADA)
        bea = self.add_holder("Bea", BEA)
        self.assertTrue(is_locked())
        first = self.sets_up_app(ADA, ada)
        self.assertTrue(is_locked())  # one is not enough
        self.assertContains(first.get("/change-password/"), "(1 so far)")
        second = self.sets_up_app(BEA, bea)
        self.assertFalse(is_locked())
        response = second.get("/")
        self.assertContains(response, "<h1>Welcome</h1>")
        self.assertNotContains(response, "open yet")
        self.assertEqual(Authenticator.objects.count(), 2)

    def test_setting_the_last_thing_in_the_wizard_says_the_site_is_open(self):
        self.wizard()
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.add_waiver()
        response = self.client.post(EDITION, {"edition": "First"})
        self.assertFalse(is_locked())
        self.assertContains(response, "The site is open")

    def test_afterwards_the_wizard_is_gone_and_the_file_is_ignored(self):
        self.setup_file('site-name = "Stoneharbor"')
        inside = self.wizard()
        ada = self.root_holder(ADA, app=False)
        self.root_holder(BEA)
        self.root_holder(CAT)
        self.add_waiver()
        self.set_edition()
        self.assertFalse(is_locked())
        self.setup_file("this is not TOML")
        for client in (inside, Client()):
            for address in ("/setup/", *STEPS, reissue(ada), CLOSE):
                with self.subTest(address):
                    self.assertEqual(client.get(address).status_code, 404)
                    data = {"code": "x", "name": "Eve", "email": "eve@example.org"}
                    self.assertEqual(client.post(address, data).status_code, 404)
        self.assertEqual(ops.get("site-name"), "bunnyarchives")
        self.assertFalse(Person.all_objects.filter(email="eve@example.org").exists())
        self.assertEqual(self.client.get("/").status_code, 200)
