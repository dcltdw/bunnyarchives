"""Every page says who may see it, and the pages that show what was decided."""

import re
from unittest import mock

import pyotp
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import URLResolver, get_resolver

from core import access
from core.access import NeedsTags, SignedIn, Viewer, declare
from core.grants import give, take_away
from core.merge import save_or_keep
from core.middleware import Permissions
from core.models import AwaitingMerge, Change
from core.pages import mark_of, page, public_page
from core.records import Part, PartKind
from core.save import SYSTEM, Actor, Create, Delete, Update, save, versions
from core.testing import BunnyTestCase
from core.tests import pages
from core.tests.models import Note

PASSWORD = "correct horse battery"
TOKEN = re.compile(rb'name="csrfmiddlewaretoken" value="\w+"')


def is_marked(view):
    return mark_of(view) is not None


def every_route(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from every_route(pattern.url_patterns)
        else:
            yield pattern


def make_user(email, **values):
    """An account that can sign in. core's tests can't import people."""
    person = get_user_model()(email=email, password=make_password(PASSWORD), **values)
    save(Create(person), by=SYSTEM)
    return person


class SiteRoutesTests(SimpleTestCase):
    """The real site's pages."""

    routes = list(every_route(get_resolver("bunnyarchives.urls").url_patterns))

    def test_every_page_asks(self):
        for route in self.routes:
            with self.subTest(route.name):
                self.assertTrue(is_marked(route.callback))

    def test_every_action_a_page_asks_about_is_declared(self):
        for route in self.routes:
            mark = mark_of(route.callback)
            if mark and mark.action:
                with self.subTest(route.name):
                    self.assertIn(mark.action, access._declared)

    def test_only_these_pages_are_open_to_everyone(self):
        # Adding one is a decision, so it is written down here as well.
        names = {route.name for route in self.routes if getattr(mark_of(route.callback), "why", None)}
        # The setup wizard's need no account: the code from the server is what lets someone
        # in, and first_run's tests hold each of them to asking for it.
        wizard = {
            "setup",
            "setup_site",
            "setup_limits",
            "setup_edition",
            "setup_waivers",
            "setup_root_holders",
            "setup_temporary_password",
            "setup_done",
            "setup_close",
        }
        links = {"sign_up_link", "confirm_email"}  # opened from an email, by anyone who has one
        self.assertEqual(names, {"home", "sign_in", "sign_up", "sign_out", "up"} | links | wizard)


class MarkingTests(SimpleTestCase):
    def view(self, request):
        return HttpResponse()

    def test_a_mistake_fails_at_once(self):
        def view(request):
            return HttpResponse()

        for why, mistake in {
            "nothing to ask": lambda: page(),
            "an empty action": lambda: page(""),
            "both": lambda: page("a.b", per_record=True),
            "without brackets": lambda: page(view),
            "no reason": lambda: public_page(""),
            "a blank reason": lambda: public_page("  "),
            "a reason left out": lambda: public_page(view),
        }.items():
            with self.subTest(why), self.assertRaises(ValueError):
                mistake()

    def test_a_page_is_marked_only_once(self):
        for first, second in (
            (page("a.b"), public_page("open")),
            (public_page("open"), page("a.b")),
        ):

            def view(request):
                return HttpResponse()

            marked = first(view)
            with self.assertRaises(ValueError):
                second(marked)


@override_settings(ROOT_URLCONF="core.tests.pages")
class PageTestCase(BunnyTestCase):
    def setUp(self):
        pages.ran.clear()
        self.ada = make_user("ada@example.org", name="Ada")
        self.bea = make_user("bea@example.org", name="Bea")

    def sign_in(self, person=None, client=None):
        client = client or self.client
        response = client.post("/sign-in/", {"email": (person or self.ada).email, "password": PASSWORD})
        self.assertEqual(response.status_code, 302)
        return client

    def enter_code(self):
        """For a holder of a tag that needs one. Through the site's own pages, as core's tests
        can't import people.
        """
        secret = self.client.get("/code/set-up/").context["setup"].secret
        response = self.client.post("/code/set-up/", {"code": pyotp.TOTP(secret).now()})
        self.assertEqual(response.status_code, 302)

    def assert_refused(self, response, *, status=403):
        self.assertNotIn(pages.SECRET.encode(), response.content)
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response["Cache-Control"])
        # Refusals are ours too, with the same protections as any page.
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        self.assertEqual(response["X-Frame-Options"], "DENY")


class SecondStepTagsTests(BunnyTestCase):
    """core on its own, with nothing else in front of it to turn anyone away."""

    def viewer(self, **marks):
        request = RequestFactory().get("/")
        request.user = make_user("cat@example.org")
        for tag in ("root", "TagAdmin", "MedicalReader", "CheckIn"):
            give(request.user.pk, tag=tag, by=SYSTEM)
        for name, value in marks.items():
            setattr(request, name, value)
        Permissions(lambda request: HttpResponse())(request)
        return request.viewer

    def test_tags_that_need_a_code_do_not_count_until_one_is_entered(self):
        viewer = self.viewer()
        self.assertEqual(viewer.held, {"root", "TagAdmin", "MedicalReader", "CheckIn"})
        self.assertEqual(viewer.active, {"CheckIn"})

    def test_they_count_once_the_request_says_a_code_was_entered(self):
        viewer = self.viewer(entered_code=True)
        self.assertEqual(viewer.active, viewer.held)

    def test_only_a_plain_yes_counts(self):
        self.assertEqual(self.viewer(entered_code="no").active, {"CheckIn"})


class MiddlewareTests(PageTestCase):
    def test_unmarked_page_is_refused(self):
        self.sign_in()
        with self.assertLogs("django.request", "ERROR") as logged:
            response = self.client.get("/test/unmarked/")
        self.assert_refused(response)
        self.assertEqual(pages.ran, [])  # before it ran
        self.assertIn("unmarked", logged.output[0])

    def test_unmarked_page_is_refused_to_someone_signed_out(self):
        with self.assertLogs("django.request", "ERROR"):
            response = self.client.get("/test/unmarked/")
        self.assertEqual((response.status_code, pages.ran), (403, []))
        self.assertNotContains(response, pages.SECRET, status_code=403)

    def test_per_record_page_that_never_asks_is_refused(self):
        self.sign_in()
        for address in ("/test/never-asks/", "/test/busy/", "/test/not-found/"):
            with self.subTest(address), self.assertLogs("django.request", "ERROR") as logged:
                self.assert_refused(self.client.get(address))
                self.assertIn("never asked", logged.output[0])

    def test_a_decorator_outside_page_cannot_answer_for_it(self):
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        for address in ("/test/answered-outside/", "/test/answered-outside-per-record/"):
            with self.subTest(address), self.assertLogs("django.request", "ERROR"):
                self.assert_refused(self.client.get(address))

    def test_a_cached_page_is_not_served_to_whoever_asks_next(self):
        cache.clear()
        self.addCleanup(cache.clear)
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertContains(self.client.get("/test/cached/"), pages.SECRET)
        with self.assertLogs("django.request", "ERROR"):
            response = Client().get("/test/cached/")
        self.assertNotIn(pages.SECRET.encode(), response.content)
        self.assertEqual(response.status_code, 403)

    def test_no_error_before_asking_has_a_status_of_its_own(self):
        # Raised only for a record that exists, or only for one that doesn't, it would tell.
        self.sign_in()
        for which in pages.EARLY:
            with self.subTest(which), self.assertLogs("django", "ERROR"):
                self.assert_refused(self.client.get(f"/test/early/{which}/"))

    def test_the_same_error_after_asking_stands(self):
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertEqual(self.client.get("/test/after-asking/").status_code, 400)

    def test_a_page_that_carries_on_after_being_refused_is_refused(self):
        self.sign_in()
        response = self.client.get("/test/carries-on/")
        self.assert_refused(response)
        self.assertContains(response, "use the test page", status_code=403)

    def test_a_page_that_breaks_is_still_an_error(self):
        client = Client(raise_request_exception=False)
        self.sign_in(client=client)
        with self.assertLogs("django.request", "ERROR") as logged:
            response = client.get("/test/breaks/")
        self.assertEqual(response.status_code, 500)
        self.assertIn("the page broke", str(logged.records[0].exc_info[1]))

    def test_a_page_that_is_not_there_is_left_alone(self):
        self.sign_in()
        self.assertEqual(self.client.get("/no-such-page/").status_code, 404)

    def test_a_form_without_its_token_is_refused_as_before(self):
        client = self.sign_in()
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = client.cookies
        response = strict.post("/test/never-asks/")
        self.assertContains(response, "CSRF", status_code=403)

    def test_a_temporary_password_still_leads_to_changing_it(self):
        make_user("cat@example.org", must_change_password=True)
        self.client.post("/sign-in/", {"email": "cat@example.org", "password": PASSWORD})
        for address in ("/test/never-asks/", "/test/unmarked/", "/awaiting-merge/"):
            with self.subTest(address):
                self.assertRedirects(
                    self.client.get(address), "/change-password/", fetch_redirect_response=False
                )
        self.assertEqual(pages.ran, [])

    def test_every_request_has_a_viewer(self):
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        viewer = self.client.get("/").wsgi_request.viewer
        self.assertEqual((viewer.person_id, viewer.held, viewer.active), (None, frozenset(), frozenset()))
        self.sign_in()
        viewer = self.client.get("/").wsgi_request.viewer
        self.assertEqual(
            (viewer.person_id, viewer.held, viewer.active, viewer.root_mode),
            (self.ada.pk, {"CheckIn"}, {"CheckIn"}, False),
        )

    def test_someone_signed_out_by_the_limits_is_nobody(self):
        self.sign_in()
        save(Update(self.ada, {"sign_in_stamp": "another"}), by=SYSTEM)
        response = self.client.get("/awaiting-merge/")
        self.assertIsNone(response.wsgi_request.viewer.person_id)
        self.assertRedirects(
            response, "/sign-in/?next=/awaiting-merge/", fetch_redirect_response=False
        )

    async def test_it_holds_when_served_as_uvicorn_serves_it(self):
        client = self.async_client
        form = {"email": "ada@example.org", "password": PASSWORD}
        self.assertEqual((await client.post("/sign-in/", form)).status_code, 302)
        self.assertEqual((await client.get("/awaiting-merge/")).status_code, 200)
        self.assertEqual((await client.get("/test/tagged/")).status_code, 403)
        with self.assertLogs("django.request", "ERROR"):
            for address in ("/test/unmarked/", "/test/never-asks/", "/test/not-found/"):
                response = await client.get(address)
                self.assertEqual(response.status_code, 403, address)
                self.assertNotIn(pages.SECRET.encode(), response.content)
        self.assertEqual(pages.ran, [])

    def test_holding_root_allows_nothing_by_itself(self):
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.sign_in()
        self.enter_code()
        self.assertEqual(self.client.get("/test/tagged/").status_code, 403)

    def test_tags_are_read_fresh_on_every_page(self):
        grant = give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertEqual(self.client.post("/test/tagged/").status_code, 200)
        take_away(grant, by=SYSTEM)
        self.assert_refused(self.client.post("/test/tagged/"))
        self.assertEqual(pages.ran, ["tagged"])  # once

    def test_signed_out_goes_to_sign_in_and_comes_back(self):
        response = self.client.get("/awaiting-merge/")
        self.assertRedirects(
            response, "/sign-in/?next=/awaiting-merge/", fetch_redirect_response=False
        )
        self.assertIn("no-store", response["Cache-Control"])
        response = self.client.post(
            "/sign-in/", {"email": "ada@example.org", "password": PASSWORD, "next": "/awaiting-merge/"}
        )
        self.assertRedirects(response, "/awaiting-merge/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/awaiting-merge/").status_code, 200)


class ForbiddenPageTests(PageTestCase):
    def test_forbidden_page_lists_own_tags_and_what_is_needed(self):
        for tag in ("Staff", "Committer"):
            give(self.ada.pk, tag=tag, by=SYSTEM)
        give(self.bea.pk, tag="BanManager", by=SYSTEM)
        self.sign_in()
        response = self.client.get("/test/tagged/")
        self.assert_refused(response)
        self.assertTemplateUsed(response, "forbidden.html")
        html = response.content.decode()
        self.assertIn("<h1>Not allowed</h1>", html)
        self.assertInHTML("<ul><li>Committer</li><li>Staff</li></ul>", html)
        self.assertIn(
            "You may not use the test page. It takes the tag CheckIn. You don&#x27;t hold CheckIn.",
            html,
        )
        self.assertNotIn("BanManager", html)  # someone else's

    def test_someone_with_no_tags_is_told_so(self):
        self.sign_in()
        self.assertContains(self.client.get("/test/tagged/"), "You hold no tags.", status_code=403)

    def test_any_page_can_show_which_permissions_mattered(self):
        def panel(response):
            html = response.content.decode()
            found = re.findall(r'<details class="why">.*?</details>', html, re.DOTALL)
            self.assertEqual(len(found), 1, html)
            self.assertIn("<summary>", found[0])
            return found[0]

        front = panel(self.client.get("/"))
        self.assertIn("Why can I see this?", front)
        self.assertIn("Anyone can see this page", front)
        self.assertIn("Why can I see this?", panel(self.client.get("/sign-in/")))
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertIn(
            "You may use the test page, because you hold CheckIn.",
            panel(found := self.client.get("/test/tagged/")),
        )
        self.assertInHTML("<li>CheckIn: you hold it</li>", panel(found))
        self.assertIn("because you are signed in", panel(self.client.get("/awaiting-merge/")))
        self.assertIn("because you are signed in", panel(self.client.get("/change-password/")))

    def test_a_tag_held_but_not_in_force_is_not_called_unheld(self):
        self.sign_in()
        waiting = Viewer(self.ada.pk, frozenset({"CheckIn"}), frozenset())
        with mock.patch("core.middleware._viewer", return_value=waiting):
            response = self.client.get("/test/tagged/")
        self.assertContains(response, "<li>CheckIn</li>", status_code=403)  # theirs
        self.assertNotContains(response, "hold CheckIn.</p>", status_code=403)
        self.assertNotContains(response, "you don't hold it", status_code=403)
        self.assertContains(response, "You hold CheckIn, but can&#x27;t use it now.", status_code=403)
        self.assertContains(
            response, "<li>CheckIn: you hold it, but can't use it now</li>", status_code=403
        )

    def test_the_refusal_says_why_at_its_foot_too(self):
        self.sign_in()
        response = self.client.get("/test/tagged/")
        self.assertContains(response, "Why can't I see this?", status_code=403)
        self.assertContains(response, "<li>CheckIn: you don't hold it</li>", status_code=403)


class AwaitingMergeTestCase(PageTestCase):
    """Ada and Bea each have an edit of a note that someone else changed first."""

    MINE = "shared line\nwhat Ada typed"
    STORED = "shared line\nwhat is stored now"

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(access._declared))
        self.note = Note(title="A", body="first")
        save(Create(self.note), by=SYSTEM)
        old = versions(self.note)
        save(Update(self.note, {"body": self.STORED}, old), by=SYSTEM)
        self.mine = self.refused(self.ada, self.MINE, old)
        self.hers = self.refused(self.bea, "what Bea typed", old)

    def refused(self, person, body, old):
        edit = Update(self.note, {"body": body}, old)
        (kept,) = save_or_keep(edit, by=Actor(person.pk)).awaiting
        return kept

    def address(self, item, what=""):
        return f"/awaiting-merge/{item.pk}/{what}"

    def shown(self, item=None):
        """The page for an edit, without what differs for every request."""
        response = self.client.get(self.address(item or self.mine))
        self.assertEqual(response.status_code, 200)
        return TOKEN.sub(b"TOKEN", response.content)

    def diff_lines(self, html):
        """What the page's table of lines shows: (the word, the text)."""
        return re.findall(
            r'<tr class="\w+"><th scope="row">(\w+)</th><td class="line">(.*?)</td></tr>',
            html.decode(),
            re.DOTALL,
        )

    def waiting(self):
        return set(AwaitingMerge.objects.filter(settled=False).values_list("pk", flat=True))


class AwaitingMergeListTests(AwaitingMergeTestCase):
    def test_awaiting_merge_list_shows_only_mine(self):
        self.sign_in()
        response = self.client.get("/awaiting-merge/")
        self.assertContains(response, f'href="{self.address(self.mine)}"')
        self.assertNotContains(response, str(self.hers.pk))
        self.assert_refused(self.client.get(self.address(self.hers)))
        self.assert_refused(self.client.post(self.address(self.hers, "settle/")))
        self.assertEqual(self.waiting(), {self.mine.pk, self.hers.pk})

    def test_staff_cannot_see_or_settle_someone_elses(self):
        for tag in ("Staff", "TagAdmin", "AuditReader"):
            give(self.ada.pk, tag=tag, by=SYSTEM)
        self.sign_in()
        self.enter_code()
        response = self.client.get(self.address(self.hers))
        self.assert_refused(response)
        self.assertNotContains(response, "what Bea typed", status_code=403)
        self.assert_refused(self.client.post(self.address(self.hers, "settle/")))
        self.assertIn(self.hers.pk, self.waiting())

    def test_one_that_does_not_exist_gets_the_same_answer_as_someone_elses(self):
        self.sign_in()
        nowhere = f"/awaiting-merge/{self.note.pk}/"
        for ask, what in ((self.client.get, ""), (self.client.post, "settle/")):
            with self.subTest(what):
                missing, theirs = ask(nowhere + what), ask(self.address(self.hers, what))
                self.assert_refused(missing)
                self.assert_refused(theirs)
                self.assertEqual(
                    TOKEN.sub(b"", missing.content), TOKEN.sub(b"", theirs.content)
                )

    def test_a_deleted_one_is_gone(self):
        save(Delete(self.mine), by=SYSTEM)
        self.sign_in()
        self.assert_refused(self.client.get(self.address(self.mine)))
        self.assertNotContains(self.client.get("/awaiting-merge/"), str(self.mine.pk))

    def test_signed_out_sees_and_settles_nothing(self):
        for response in (
            self.client.get(self.address(self.mine)),
            self.client.post(self.address(self.mine, "settle/")),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/sign-in/?next=/awaiting-merge/"))
        self.assertIn(self.mine.pk, self.waiting())

    def test_the_header_leads_to_it(self):
        link = '<a href="/awaiting-merge/">My edits awaiting merge</a>'
        self.assertNotContains(self.client.get("/"), link)
        self.sign_in()
        self.assertContains(self.client.get("/"), link)

    def test_it_says_when_there_is_nothing(self):
        make_user("cat@example.org")
        self.client.post("/sign-in/", {"email": "cat@example.org", "password": PASSWORD})
        self.assertContains(self.client.get("/awaiting-merge/"), "Nothing is waiting for you.")


class AwaitingMergeItemTests(AwaitingMergeTestCase):
    def test_diff_hides_current_text_i_may_no_longer_read(self):
        declare("note.read", NeedsTags("CheckIn"), "read a note")
        grant = give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertEqual(
            self.diff_lines(self.shown()),
            [("same", "shared line"), ("current", "what is stored now"), ("yours", "what Ada typed")],
        )
        take_away(grant, by=SYSTEM)
        hidden = self.shown()
        # No line is marked as the same: that would say it is stored.
        self.assertEqual(
            self.diff_lines(hidden), [("yours", "shared line"), ("yours", "what Ada typed")]
        )
        self.assertNotIn(b"what is stored now", hidden)
        self.assertIn(b"What is stored now isn't shown", hidden)

    def test_what_is_hidden_makes_no_difference_to_the_page(self):
        declare("note.read", NeedsTags("CheckIn"), "read a note")
        self.sign_in()
        first = self.shown()
        for body in (self.MINE, "", "something else\nshared line\nmore", "what Ada typed"):
            with self.subTest(body):
                save(Update(self.note, {"body": body}, versions(self.note)), by=SYSTEM)
                self.assertEqual(self.shown(), first)
        save(Delete(self.note), by=SYSTEM)
        self.assertEqual(self.shown(), first)

    def test_with_no_rule_for_reading_nothing_stored_is_shown(self):
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        self.sign_in()
        self.assertNotIn(b"what is stored now", self.shown())

    def test_a_record_that_is_gone_has_nothing_to_compare_with(self):
        declare("note.read", NeedsTags("CheckIn"), "read a note")
        give(self.ada.pk, tag="CheckIn", by=SYSTEM)
        save(Delete(self.note), by=SYSTEM)
        self.sign_in()
        shown = self.shown()
        self.assertIn(b"There is nothing stored now to compare with.", shown)
        self.assertNotIn(b"what is stored now", shown)

    def test_typed_text_is_shown_as_text(self):
        typed = self.refused(self.ada, "<script>alert(1)</script>\n  indented", {"body": None})
        self.sign_in()
        shown = self.shown(typed)
        self.assertNotIn(b"<script>", shown)
        self.assertEqual(
            self.diff_lines(shown),
            [("yours", "&lt;script&gt;alert(1)&lt;/script&gt;"), ("yours", "  indented")],
        )

    def test_settle_is_a_button_that_sends_a_form(self):
        self.sign_in()
        action = self.address(self.mine, "settle/")
        html = self.shown().decode()
        self.assertRegex(
            html,
            rf'<form method="post" action="{action}">\s*<input type="hidden" TOKEN>\s*'
            r'<p><button type="submit">Settle</button></p>\s*</form>',
        )
        # A link changes nothing.
        self.assertRedirects(
            self.client.get(action), self.address(self.mine), fetch_redirect_response=False
        )
        self.assertIn(self.mine.pk, self.waiting())
        self.assertRedirects(
            self.client.post(action), "/awaiting-merge/", fetch_redirect_response=False
        )
        self.assertEqual(self.waiting(), {self.hers.pk})
        self.assertNotContains(self.client.get("/awaiting-merge/"), str(self.mine.pk))
        after = self.shown().decode()
        self.assertIn("You have dealt with this.", after)
        self.assertNotIn(action, after)

    def test_settle_needs_the_token_that_stops_other_sites_sending_it(self):
        self.sign_in()
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = self.client.cookies
        action = self.address(self.mine, "settle/")
        self.assertContains(strict.post(action), "CSRF", status_code=403)
        self.assertIn(self.mine.pk, self.waiting())
        page_with_form = strict.get(self.address(self.mine)).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="(\w+)"', page_with_form).group(1)
        self.assertEqual(strict.post(action, {"csrfmiddlewaretoken": token}).status_code, 302)
        self.assertNotIn(self.mine.pk, self.waiting())


class AwaitingMergeInRootModeTests(AwaitingMergeTestCase):
    """The viewer is made to be in root mode. Switching it on is people's, and tested there."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        root = Viewer(self.ada.pk, frozenset({"root"}), frozenset({"root"}), root_mode=True)
        self.enterContext(mock.patch("core.middleware._viewer", return_value=root))
        self.enter_code()

    def test_it_may_see_and_settle_someone_elses_but_the_list_is_still_your_own(self):
        self.assertContains(self.client.get(self.address(self.hers)), "what Bea typed")
        self.assertNotContains(self.client.get("/awaiting-merge/"), str(self.hers.pk))
        self.assertEqual(self.client.post(self.address(self.hers, "settle/")).status_code, 302)
        self.assertEqual(self.waiting(), {self.mine.pk})
        line = Change.objects.filter(record_id=self.hers.pk, part="settled").last()
        self.assertEqual((line.actor_id, line.root_mode), (self.ada.pk, True))

    def test_one_that_does_not_exist_is_not_found(self):
        nowhere = f"/awaiting-merge/{self.note.pk}/"
        self.assertEqual(self.client.get(nowhere).status_code, 404)
        self.assertEqual(self.client.post(nowhere + "settle/").status_code, 404)


class MedicalAndContactTests(AwaitingMergeTestCase):
    """Being allowed to read a record is not enough for its medical or contact parts."""

    def kept(self, record, part, stored, typed):
        """Ada's edit of one part, refused because `stored` got there first."""
        old = versions(record)
        save(Update(record, {part: stored}, old), by=SYSTEM)
        edit = Update(record, {part: typed}, old)
        (item,) = save_or_keep(edit, by=Actor(self.ada.pk)).awaiting
        return item

    def allergy(self):
        note = Note(title="B")
        save(Create(note), by=SYSTEM)
        return self.kept(note, "allergy", "stored-allergy", "typed-allergy")

    def assert_hidden(self, item, stored):
        shown = self.shown(item)
        self.assertNotIn(stored.encode(), shown)
        self.assertEqual([word for word, _ in self.diff_lines(shown)], ["yours"])
        self.assertIn(b"What is stored now isn't shown", shown)

    def check(self, item, stored, extra):
        """`extra` is the action needed on top of <kind>.read."""
        read = f"{item.record_kind}.read"
        # The site's own rules for people give way to the test's (setUp puts them back).
        for action in (read, f"{read}_{extra}"):
            access._declared.pop(action, None)
        declare(read, NeedsTags("Staff"), "read this")
        staff = give(self.ada.pk, tag="Staff", by=SYSTEM)
        self.sign_in()
        self.assert_hidden(item, stored)  # nobody has a rule for it
        declare(f"{read}_{extra}", NeedsTags("MedicalReader"), f"read its {extra} parts")
        self.assert_hidden(item, stored)  # the rule says no
        give(self.ada.pk, tag="MedicalReader", by=SYSTEM)
        self.enter_code()
        self.assertIn(("current", stored), self.diff_lines(self.shown(item)))
        take_away(staff, by=SYSTEM)
        self.assert_hidden(item, stored)  # reading the record is still needed

    def test_a_medical_part_needs_read_medical_too(self):
        self.check(self.allergy(), "stored-allergy", "medical")

    def test_a_contact_part_needs_read_contact_too(self):
        cat = make_user("cat@example.org")
        item = self.kept(cat, "email", "stored@example.org", "typed@example.org")
        self.check(item, "stored@example.org", "contact")

    def test_a_part_that_is_both_needs_both(self):
        item = self.allergy()
        both = Part(PartKind.CONTENT, medical=True, contact=True)
        declare("note.read", NeedsTags("Staff"), "read a note")
        give(self.ada.pk, tag="Staff", by=SYSTEM)
        self.sign_in()
        with mock.patch.dict(Note.parts, {"allergy": both}):
            for extra in ("medical", "contact"):
                with self.subTest(only=extra), mock.patch.dict(access._declared):
                    declare(f"note.read_{extra}", SignedIn(), "read this")
                    self.assert_hidden(item, "stored-allergy")
            declare("note.read_medical", SignedIn(), "read this")
            declare("note.read_contact", SignedIn(), "read this")
            self.assertIn(("current", "stored-allergy"), self.diff_lines(self.shown(item)))
