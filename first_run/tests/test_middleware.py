"""While a site is locked, every page is closed unless it is marked for setup."""

from django.test import Client, override_settings
from django.urls import get_resolver

from core.grants import give
from core.pages import mark_of, page, public_page
from core.save import SYSTEM
from core.tests import pages
from core.tests.test_pages import every_route
from first_run.tests.helpers import ADA, BEA, PASSWORD, NewSiteTestCase
from people.models import Person
from people.sign_up import Closed, sign_up
from people.tests.helpers import open_sign_up

BANNER = "This site isn't open yet."
CLOSED = "<h1>Not open yet</h1>"
# What someone who has signed in gets instead, so that it doesn't look as if that failed.
SIGNED_IN = "<h1>You are signed in</h1>"

# Adding one opens it on a site that nobody has finished setting up, so it is a decision, and
# is written down here as well.
OPEN_DURING_SETUP = {
    "setup",
    "setup_site",
    "setup_limits",
    "setup_edition",
    "setup_waivers",
    "setup_root_holders",
    "setup_temporary_password",
    "setup_done",
    "setup_close",
    "up",
    "sign_in",
    "sign_out",
    "confirm_email",  # of an account that a root holder added while setting up
    "correct_email",
    "change_password",
    "enter_code",
    "set_up_code",
    "root_mode",
    "leave_root_mode",
    "role_list",
    "new_role",
    "edit_role",
    "delete_role",
    "put_back_role",
    "access_list",
    "person_access",
    "give_access",
    "take_away_access",
    "remove_access",
    "people_list",
    "add_account",
    "temporary_password",
    "reset_sign_in",
    "policy_list",
    "edit_policy",
    "server_settings",
    "change_logo",
}


class MarkTests(NewSiteTestCase):
    def test_only_these_pages_are_open_during_setup(self):
        routes = every_route(get_resolver("bunnyarchives.urls").url_patterns)
        names = {
            route.name
            for route in routes
            if getattr(mark_of(route.callback), "during_setup", False)
        }
        self.assertEqual(names, OPEN_DURING_SETUP)

    def test_a_page_is_closed_unless_it_says_otherwise(self):
        def view(request):
            pass

        self.assertIs(mark_of(page("a.b")(view)).during_setup, False)

        def other(request):
            pass

        self.assertIs(mark_of(public_page("why", during_setup=True)(other)).during_setup, True)


class ClosedTests(NewSiteTestCase):
    def assert_not_open(self, response, closed=CLOSED):
        self.assertContains(response, closed, status_code=403)
        self.assertContains(response, BANNER, status_code=403)
        self.assertIn("no-store", response["Cache-Control"])

    def signed_in(self, email=BEA):
        self.person(email)
        client = Client()
        client.post("/sign-in/", {"email": email, "password": PASSWORD})
        return client

    def test_pages_are_closed_unless_marked_for_setup(self):
        for address in ("/", "/sign-up/", "/root-log/", "/awaiting-merge/"):
            with self.subTest(address):
                self.assert_not_open(self.client.get(address))
        client = self.signed_in()
        for address in ("/", "/sign-up/", "/root-log/", "/awaiting-merge/"):
            with self.subTest("signed in", address=address):
                self.assert_not_open(client.get(address), SIGNED_IN)
        with self.subTest("a page marked for setup"):
            self.assertEqual(self.client.get("/sign-in/").status_code, 200)

    @override_settings(ROOT_URLCONF="core.tests.pages")
    def test_a_new_page_is_closed_without_anyone_saying_so(self):
        pages.ran.clear()
        client = self.signed_in()
        for address in ("/test/unmarked/", "/test/tagged/", "/test/never-asks/"):
            with self.subTest(address):
                self.assert_not_open(client.get(address), SIGNED_IN)
                response = client.post(address)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(pages.SECRET.encode(), response.content)
        self.assertEqual(pages.ran, [])

    def test_the_screens_for_setting_up_are_open_to_those_who_may_use_them(self):
        client = self.signed_in()
        give(Person.objects.get(email=BEA).pk, tag="PolicyAdmin", by=SYSTEM)
        self.assertEqual(client.get("/policies/").status_code, 200)
        # Still asking who may: being open during setup lets nobody in.
        refused = client.get("/server-settings/")
        self.assertContains(refused, "<h1>Not allowed</h1>", status_code=403)
        response = self.client.get("/policies/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/sign-in/?next=/policies/")

    def test_new_site_is_locked_with_a_banner_on_every_page(self):
        client = self.signed_in()
        checking = Client(enforce_csrf_checks=True)
        responses = {
            "home": self.client.get("/"),
            "sign in": self.client.get("/sign-in/"),
            "sign up": self.client.get("/sign-up/"),
            "not found": self.client.get("/no-such-page/"),
            "a failed form check": checking.post("/sign-in/"),
            "the wizard": self.client.get("/setup/"),
            "not allowed": client.get("/policies/"),
            "change password": client.get("/change-password/"),
        }
        for what, response in responses.items():
            with self.subTest(what):
                content = response.content.decode()
                self.assertEqual(content.count(BANNER), 1)
                self.assertIn('class="setup-banner"', content)
                self.assertIn("waiver", content)
                self.assertIn("rulebook edition", content)
                self.assertIn("(0 so far)", content)
                self.assertIn('href="/setup/"', content)

    def test_a_new_root_holder_isnt_left_thinking_something_failed(self):
        self.wizard()
        temporary = self.add_holder("Ada", ADA)
        self.add_holder("Bea Example", BEA)
        client = self.sets_up_app(ADA, temporary)
        for what, switch in (("after setting up the app", False), ("in root mode", True)):
            with self.subTest(what):
                if switch:
                    response = client.post("/root-mode/", {"password": PASSWORD}, follow=True)
                else:
                    response = client.get("/")
                content = response.content.decode().split("<main>")[1]
                self.assertEqual(response.status_code, 403)
                self.assertIn("signed in", content)
                self.assertIn("(1 so far)", content)
                self.assertNotIn(BEA, response.content.decode())
                self.assertNotIn("Bea Example", response.content.decode())

    def test_the_header_offers_no_closed_page_during_setup(self):
        client = self.signed_in()
        give(Person.objects.get(email=BEA).pk, tag="RootLogReader", by=SYSTEM)
        response = client.get("/change-password/")
        self.assertNotContains(response, 'href="/awaiting-merge/"')
        self.assertNotContains(response, 'href="/root-log/"')

    def test_sign_up_is_closed_even_if_p30_is_on(self):
        open_sign_up(self)
        data = {
            "name": "Cat",
            "email": "cat@example.org",
            "password": PASSWORD,
            "password_again": PASSWORD,
        }
        self.assert_not_open(self.client.get("/sign-up/"))
        self.assert_not_open(self.client.post("/sign-up/", data))
        self.assert_not_open(self.client.get("/sign-up/made-up-secret/"))
        self.assertNotContains(self.client.get("/sign-in/"), "/sign-up/")
        with self.assertRaises(Closed):
            sign_up("Cat", "cat@example.org", PASSWORD)
        self.assertFalse(Person.all_objects.exists())


class OpenTests(NewSiteTestCase):
    def test_once_open_there_is_no_banner_and_pages_are_open(self):
        self.root_holder(ADA)
        self.root_holder(BEA)
        self.add_waiver()
        self.set_edition()
        response = self.client.get("/")
        self.assertContains(response, "<h1>Welcome</h1>")
        self.assertNotContains(response, BANNER)
        self.assertNotContains(response, "setup-banner")
