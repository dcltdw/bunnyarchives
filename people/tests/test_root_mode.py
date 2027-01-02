"""Root mode: switching it on with the password, and every way it ends."""

import datetime
import re
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client, override_settings
from django.urls import URLResolver, get_resolver
from django.utils import timezone

import core.views.home
import people.root_mode
import people.views.password
import people.views.root_mode
from characters import sheets
from characters.models import Character, Skill
from core import access, logo
from core.access import HoldsRoot
from core.grants import give, take_away
from core.merge import save_or_keep
from core.models import AwaitingMerge, Change, Role, RootLogEntry
from core.save import SYSTEM, Actor, Create, Delete, Restore, Update, save, versions
from core.testing import BunnyTestCase
from events.models import Event
from files import store
from mail.models import Email
from people.models import FailedSignIn, Person
from people.sign_in import end_sign_ins, set_password
from people.tests.helpers import (
    RIGHT,
    WRONG,
    at,
    make_person,
    open_sign_up,
    meanwhile,
    ours,
    same_browser,
    weaker,
)
from people.tests.test_second_step import CodeClock
from writing.models import Document

ADA, BEA, CAT, DAN = "ada@example.org", "bea@example.org", "cat@example.org", "dan@example.org"
ENTER, LEAVE = "/root-mode/", "/root-mode/leave/"
BANNER = "Root mode is on."
MARK = "[Root mode] "
NOT_CURRENT = "That is not your current password."
LOCKED = "Too many wrong tries. Wait 15 minutes"


def minutes(count):
    return datetime.timedelta(minutes=count)


class RootModeTestCase(CodeClock, BunnyTestCase):
    """Ada, Bea and Cat hold root, so one of them can lose it. Ada has an authenticator."""

    def setUp(self):
        self.start_clock()
        self.ada = make_person(ADA, name="Ada")
        self.bea = make_person(BEA, name="Bea")
        self.cat = make_person(CAT, name="Cat")
        self.grants = [
            give(person.pk, tag="root", by=SYSTEM) for person in (self.ada, self.bea, self.cat)
        ]
        self.secret = self.enrol()

    def signed_in(self, client=None):
        """A browser that has entered Ada's password and a code."""
        self.clock += 30
        client = self.device(client=client)
        response = self.send(client, self.code(self.secret))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return client

    def enter(self, client, password=RIGHT, ip="192.0.2.1"):
        return client.post(ENTER, {"password": password}, REMOTE_ADDR=ip)

    def in_root(self):
        """A browser in root mode, and the moment it went in."""
        client = self.signed_in()
        started = timezone.now()
        with at(started):
            self.assertRedirects(self.enter(client), "/", fetch_redirect_response=False)
        return client, started

    def root_mode(self, client, **headers):
        """Whether the next page finds this browser in root mode."""
        return client.get("/", headers=headers).wsgi_request.viewer.root_mode

    def noted(self):
        """The lines of the root log that are about root mode itself, oldest first."""
        entries = RootLogEntry.objects.exclude(what="change").order_by("seq")
        return [(entry.what, entry.actor_id) for entry in entries]

    def assert_entered_and_left(self, person=None):
        person = person or self.ada
        self.assertEqual(self.noted(), [("entered", person.pk), ("left", person.pk)])


class EnteringTests(RootModeTestCase):
    def test_entering_needs_the_password_and_an_active_root_tag(self):
        client = self.signed_in()
        self.assertFalse(self.root_mode(client))
        for password in (WRONG, ""):
            response = self.enter(client, password)
            self.assertContains(response, NOT_CURRENT)
            self.assertFalse(self.root_mode(client))
        self.assertEqual(self.noted(), [])

        self.assertRedirects(self.enter(client), "/", fetch_redirect_response=False)
        self.assertTrue(self.root_mode(client))
        self.assertEqual(self.noted(), [("entered", self.ada.pk)])

    def test_someone_without_a_root_tag_cannot(self):
        dan = make_person(DAN)
        for tag in ("Staff", "TagAdmin", "RootLogReader"):
            give(dan.pk, tag=tag, by=SYSTEM)
        client = self.device(DAN)
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), "/code/set-up/")
        for response in (client.get(ENTER), self.enter(client)):
            self.assertContains(response, "It takes the tag root.", status_code=403)
        self.assertFalse(self.root_mode(client))
        self.assertEqual(self.noted(), [])

    def test_nor_someone_who_has_not_entered_a_code(self):
        client = self.device()
        for response in (client.get(ENTER), self.enter(client)):
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"].split("?")[0], "/code/")
        self.assertEqual(self.noted(), [])

    def test_nor_someone_signed_out(self):
        for response in (Client().get(ENTER), self.enter(Client())):
            self.assertRedirects(
                response, "/sign-in/?next=/root-mode/", fetch_redirect_response=False
            )

    def test_wrong_passwords_count_towards_the_lock(self):
        client = self.signed_in()
        for _ in range(5):
            self.assertContains(self.enter(client, WRONG), NOT_CURRENT)
        self.assertContains(self.enter(client), LOCKED)
        self.assertFalse(self.root_mode(client))
        # The one count: signing in is locked too.
        form = {"email": ADA, "password": RIGHT}
        self.assertContains(Client().post("/sign-in/", form, REMOTE_ADDR="192.0.2.1"), LOCKED)

    def test_wrong_ones_made_elsewhere_count_here(self):
        client = self.signed_in()
        for _ in range(3):
            Client().post("/sign-in/", {"email": ADA, "password": WRONG}, REMOTE_ADDR="192.0.2.1")
        for _ in range(2):
            self.enter(client, WRONG)
        self.assertContains(self.enter(client), LOCKED)

    def test_the_right_one_adds_nothing_to_the_count(self):
        client = self.signed_in()
        self.enter(client)
        self.assertFalse(FailedSignIn.objects.exists())

    def test_only_a_form_with_its_token_switches_it(self):
        client = self.signed_in()
        self.assertEqual(client.get(ENTER, {"password": RIGHT}).status_code, 200)
        self.assertFalse(self.root_mode(client))
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = client.cookies
        self.assertContains(self.enter(strict), "CSRF", status_code=403)
        self.assertFalse(self.root_mode(client))

        client, _ = self.in_root()
        strict.cookies = client.cookies
        self.assertContains(strict.post(LEAVE), "CSRF", status_code=403)
        self.assertRedirects(client.get(LEAVE), "/", fetch_redirect_response=False)
        self.assertTrue(self.root_mode(client))  # a link changes nothing
        page = strict.get("/").content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="(\w+)"', page).group(1)
        self.assertEqual(strict.post(LEAVE, {"csrfmiddlewaretoken": token}).status_code, 302)

    def test_the_session_gets_a_new_key(self):
        client = self.signed_in()
        old = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.enter(client)
        new = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertNotEqual(old, new)
        self.assertFalse(Session.objects.filter(session_key=old).exists())
        copy = Client()
        copy.cookies[settings.SESSION_COOKIE_NAME] = old
        self.assertIsNone(self.person_in(copy))

    def test_entering_again_while_in_it_writes_nothing(self):
        client, _ = self.in_root()
        self.assertRedirects(client.get(ENTER), "/", fetch_redirect_response=False)
        self.assertRedirects(self.enter(client, WRONG), "/", fetch_redirect_response=False)
        self.assertEqual(self.noted(), [("entered", self.ada.pk)])

    def test_it_is_this_sign_in_only(self):
        first, _ = self.in_root()
        second = self.signed_in()
        self.assertTrue(self.root_mode(first))
        self.assertFalse(self.root_mode(second))

    def test_the_header_offers_it_to_those_who_may(self):
        link = '<a href="/root-mode/">Switch to root mode</a>'
        client = self.device()
        self.assertNotContains(client.get("/code/"), link)  # no code yet
        client = self.signed_in()
        self.assertContains(client.get("/"), link)
        self.enter(client)
        self.assertNotContains(client.get("/"), link)

    def test_only_entering_goes_by_merely_holding_root(self):
        def uses(rule):
            rules = getattr(rule, "rules", ())
            return isinstance(rule, HoldsRoot) or any(map(uses, rules))

        self.assertEqual(
            [action for action, (rule, _) in access._declared.items() if uses(rule)],
            ["person.enter_root_mode"],
        )


class LeavingTests(RootModeTestCase):
    def test_leaving_ends_it(self):
        client, _ = self.in_root()
        old = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertRedirects(client.post(LEAVE), "/", fetch_redirect_response=False)
        self.assertFalse(self.root_mode(client))
        self.assertIsNotNone(self.person_in(client))  # still signed in
        self.assert_entered_and_left()
        # A page still loading with the old key can't save the old session over the new one.
        self.assertFalse(Session.objects.filter(session_key=old).exists())

    def test_leaving_when_not_in_it_writes_nothing(self):
        client = self.signed_in()
        self.assertRedirects(client.post(LEAVE), "/", fetch_redirect_response=False)
        self.assertEqual(self.noted(), [])

    def test_root_mode_ends_after_an_hour_without_activity(self):
        client, started = self.in_root()
        with at(started + minutes(59)):
            self.assertTrue(self.root_mode(client))
        with at(started + minutes(59) + minutes(59)):  # an hour from the last page, not the first
            self.assertTrue(self.root_mode(client))
        with at(started + minutes(59) + minutes(59) + minutes(61)):
            self.assertFalse(self.root_mode(client))
            self.assertIsNotNone(self.person_in(client))  # still signed in
        self.assert_entered_and_left()

    def test_sixty_one_minutes_after_entering_it_is_off(self):
        client, started = self.in_root()
        with at(started + minutes(61)):
            self.assertFalse(self.root_mode(client))
        with at(started + minutes(62)):
            self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()  # once

    def test_putting_the_clock_back_ends_it(self):
        client, started = self.in_root()
        with at(started - datetime.timedelta(seconds=20)):  # as a clock is set right
            self.assertTrue(self.root_mode(client))
        with at(started - minutes(5)):
            self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()

    def test_a_background_request_is_not_activity(self):
        client, started = self.in_root()
        background = {"X-Bunny-Background": "1"}
        for later in (30, 59):
            with at(started + minutes(later)):
                self.assertTrue(self.root_mode(client, **background))
        with at(started + minutes(61)):
            self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()

    def test_losing_the_root_tag_ends_root_mode_at_once(self):
        client, _ = self.in_root()
        take_away(self.grants[0], by=SYSTEM)
        self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.assertFalse(self.root_mode(client))  # getting it back doesn't revive it
        self.assertContains(client.get("/"), "Switch to root mode")

    def test_nor_if_it_is_back_before_the_next_page(self):
        client, _ = self.in_root()
        take_away(self.grants[0], by=SYSTEM)
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()

    def test_nor_if_the_grant_is_deleted_and_restored(self):
        client, _ = self.in_root()
        save(Delete(self.grants[0]), by=SYSTEM)
        save(Restore(self.grants[0]), by=SYSTEM)
        self.assertFalse(self.root_mode(client))
        self.assert_entered_and_left()

    def test_signing_out_and_timing_out_are_logged_as_left(self):
        client, _ = self.in_root()
        client.post("/sign-out/")
        self.assert_entered_and_left()
        self.assertFalse(self.root_mode(self.signed_in(client)))

        client, started = self.in_root()
        with at(started + minutes(61)):
            client.get("/")
        self.assertEqual([what for what, _ in self.noted()], ["entered", "left"] * 2)

    def test_so_is_a_sign_in_that_has_lasted_too_long(self):
        client, started = self.in_root()
        with override_settings(SIGN_IN_LASTS=minutes(5)), at(started + minutes(6)):
            self.assertIsNone(self.person_in(client))
        self.assert_entered_and_left()

    def test_so_is_being_signed_out_everywhere(self):
        client, _ = self.in_root()
        end_sign_ins(self.ada, by=SYSTEM)
        self.assertIsNone(self.person_in(client))
        self.assert_entered_and_left()

    def test_so_is_a_password_set_elsewhere(self):
        # Django empties the session itself, as soon as it looks at who is signed in.
        client, _ = self.in_root()
        set_password(self.ada, "set by someone else", by=SYSTEM)
        self.assertIsNone(self.person_in(client))
        self.assert_entered_and_left()

    def test_so_is_deleting_the_account_and_restoring_it_revives_nothing(self):
        client, _ = self.in_root()
        save(Delete(self.ada), by=SYSTEM)
        self.assertIsNone(self.person_in(client))
        self.assert_entered_and_left()
        save(Restore(self.ada), by=SYSTEM)
        self.assertFalse(self.root_mode(client))

    def test_signing_in_again_ends_it(self):
        client, _ = self.in_root()
        old = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.device(client=client)
        self.assert_entered_and_left()
        self.assertFalse(self.root_mode(client))
        self.clock += 30
        self.send(client, self.code(self.secret))
        self.assertFalse(self.root_mode(client))
        copy = Client()
        copy.cookies[settings.SESSION_COOKIE_NAME] = old
        self.assertFalse(self.root_mode(copy))

    def test_someone_else_signing_in_on_the_browser_ends_it(self):
        client, _ = self.in_root()
        self.device(BEA, client=client)
        self.assert_entered_and_left()
        secret = self.shown_secret(client)
        self.send(client, self.code(secret), "/code/set-up/")
        self.assertFalse(self.root_mode(client))  # Bea holds root, but never switched
        self.assert_entered_and_left()


class OverlapTests(RootModeTestCase):
    """Two requests of one sign-in at once: what one ends, the other mustn't bring back."""

    def marked_sessions(self):
        """How many stored sessions say they are in root mode."""
        return sum("root_mode" in each.get_decoded() for each in Session.objects.all())

    def assert_over(self, *clients):
        for client in clients:
            self.assertFalse(self.root_mode(client))
        self.assertEqual(self.marked_sessions(), 0)

    def change_password(self, client):
        new = "a quite different one"
        form = {"current_password": RIGHT, "new_password": new, "new_password_again": new}
        return client.post("/change-password/", form)

    def test_a_page_still_loading_cannot_bring_back_an_expired_root_mode(self):
        client, started = self.in_root()
        other = same_browser(client)

        def an_hour_is_up():
            with at(started + minutes(61)):
                other.get(LEAVE)  # a link: it only has the mark looked at

        with at(started + minutes(59)), meanwhile(core.views.home, "render", an_hour_is_up):
            client.get("/")
        with at(started + minutes(62)):
            self.assert_over(client, other)
        self.assert_entered_and_left()

    def test_nor_one_that_ended_when_the_tag_was_lost(self):
        client, _ = self.in_root()
        other = same_browser(client)

        def lose_it():
            take_away(self.grants[0], by=SYSTEM)
            other.get(LEAVE)

        with meanwhile(core.views.home, "render", lose_it):
            client.get("/")
        give(self.ada.pk, tag="root", by=SYSTEM)
        self.assert_over(client, other)
        self.assert_entered_and_left()

    def test_nor_can_a_password_change_that_was_still_being_checked(self):
        client, _ = self.in_root()
        other = same_browser(client)
        leave = lambda: other.post(LEAVE)
        with meanwhile(people.views.password, "try_password", leave):
            self.change_password(client)
        self.assert_over(client, other)
        self.assert_entered_and_left()

    def test_nor_when_that_check_made_the_stored_hash_again(self):
        with weaker:
            set_password(self.ada, RIGHT, by=SYSTEM)
            client, _ = self.in_root()
        other = same_browser(client)
        leave = lambda: other.post(LEAVE)
        with ours, meanwhile(people.views.password, "try_password", leave):
            self.assertLess(self.change_password(client).status_code, 500)
            self.assert_over(client, other)
        self.assert_entered_and_left()

    def test_nor_can_it_bring_back_a_sign_in_that_was_signed_out(self):
        client = self.signed_in()
        other = same_browser(client)
        sign_out = lambda: other.post("/sign-out/")
        with meanwhile(people.views.password, "try_password", sign_out):
            self.change_password(client)
        self.assertIsNone(self.person_in(client))
        self.assertIsNone(self.person_in(other))

    def test_the_log_names_who_a_save_was_made_for_beside_who_was_in_root_mode(self):
        # Someone else signs in on the same browser, and their old hash is made again.
        with weaker:
            set_password(self.bea, RIGHT, by=SYSTEM)
        client, _ = self.in_root()
        with ours:
            client.post("/sign-in/", {"email": "bea@example.org", "password": RIGHT})
        (line,) = RootLogEntry.objects.filter(record_id=self.bea.pk, part="password")
        self.assertEqual((line.actor_id, line.change_actor_id), (self.ada.pk, self.bea.pk))

    def test_no_end_is_written_while_the_session_goes_on_in_root_mode(self):
        # A password change gets there first, and carries root mode to the new session.
        client, _ = self.in_root()
        other = same_browser(client)
        change = lambda: self.change_password(other)
        with meanwhile(people.root_mode, "end", change):
            client.post(LEAVE)
        self.assertEqual(self.noted(), [("entered", self.ada.pk)])
        self.assertTrue(self.root_mode(other))
        other.post(LEAVE)
        self.assert_entered_and_left()

    def test_two_pages_that_notice_the_end_at_once_write_it_once(self):
        client, started = self.in_root()
        other = same_browser(client)
        with at(started + minutes(61)):
            with meanwhile(people.root_mode, "end", lambda: other.get(LEAVE)):
                client.get("/")
            self.assert_over(client, other)
        self.assert_entered_and_left()

    def test_a_double_click_switches_root_mode_on_once(self):
        client = self.signed_in()
        other = same_browser(client)
        second_click = lambda: self.enter(other)
        with meanwhile(people.views.root_mode, "try_password", second_click):
            response = self.enter(client)
        self.assertEqual(self.noted(), [("entered", self.ada.pk)])
        self.assertEqual(self.marked_sessions(), 1)
        self.assertTrue(self.root_mode(other))
        # The one that came too late sets no cookie, so it can't undo the other's.
        self.assertRedirects(response, ENTER, fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_signing_out_while_the_password_is_checked_stays_signed_out(self):
        client = self.signed_in()
        other = same_browser(client)
        sign_out = lambda: other.post("/sign-out/")
        with meanwhile(people.views.root_mode, "try_password", sign_out):
            self.enter(client)
        self.assertIsNone(self.person_in(client))
        self.assertEqual((self.noted(), self.marked_sessions()), ([], 0))


class LookTests(RootModeTestCase):
    def routes(self, patterns):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from self.routes(pattern.url_patterns)
            else:
                yield pattern

    def pages(self, client):
        """Every page of the site that shows one to this browser: {route name: its HTML}."""
        ids = {
            "item_id": AwaitingMerge.objects.get().pk,
            "role_id": Role.objects.get().pk,
            "person_id": self.ada.pk,
            "grant_id": self.grants[0].pk,
            "key": "audit-retention",
            "email_id": Email.objects.get().pk,  # the one about the edit that wasn't saved
            "event_id": Event.objects.get().pk,
            "skill_id": Skill.objects.get().pk,
            "character_id": Character.objects.get().pk,
            "document_id": Document.objects.get().pk,
            "secret": "made-up",  # the page for a link that doesn't work is a page too
        }
        shown = {}
        for route in self.routes(get_resolver("bunnyarchives.urls").url_patterns):
            path = "/" + str(route.pattern)
            for name in route.pattern.converters:
                for kind in ("uuid", "slug", "str"):
                    path = path.replace(f"<{kind}:{name}>", str(ids[name]))
            html = client.get(path).content.decode()
            if "<html" in html:
                shown[route.name] = html
        return shown

    def test_every_page_looks_different_in_root_mode(self):
        open_sign_up(self)
        role = Role(name="A", tags=[])
        save(Create(role), by=SYSTEM)
        old = versions(role)
        save(Update(role, {"name": "B"}, old), by=SYSTEM)
        save_or_keep(Update(role, {"name": "C"}, old), by=Actor(self.bea.pk))
        starts = datetime.datetime(2035, 3, 3, 15, tzinfo=datetime.UTC)
        ends = starts + datetime.timedelta(hours=8)
        save(Create(Event(name="Made Up Night", starts_at=starts, ends_at=ends)), by=SYSTEM)
        save(Create(Skill(name="Made Up Art")), by=SYSTEM)
        made = Character(owner=self.ada, name="Made Up Person")
        sheets.create(made, by=SYSTEM)
        # Submitted, so that the page to answer it is there.
        sheets.submit(made, sheets.submission(made), by=SYSTEM)
        # With a PDF, so that its address sends the file, which is no page.
        letter = Document(owner_id=self.ada.pk, title="Made Up Letter")
        letter.file_id = store.keep(b"%PDF-1.4 made up")
        save(Create(letter), by=SYSTEM)
        every = {
            "home",
            "sign_in",
            "sign_up",
            "sign_up_link",
            "confirm_email",
            "change_password",
            "awaiting_list",
            "awaiting_item",
            "root_log",
            "role_list",
            "new_role",
            "edit_role",
            "access_list",
            "person_access",
            "people_list",
            "add_account",
            "temporary_password",
            "reset_sign_in",
            "correct_email",
            "policy_list",
            "edit_policy",
            "server_settings",
            "email_list",
            "read_email",
            # publish_event and delete_event take only a button's press.
            "event_list",
            "show_event",
            "new_event",
            "edit_event",
            # The steps a skill takes are buttons' presses too.
            "skill_list",
            "show_skill",
            "new_skill",
            "edit_skill",
            "add_skill_list",
            # submit_character and delete_character take only a button's press.
            "character_list",
            "show_character",
            "new_character",
            "edit_character",
            "character_skills",
            "staff_notes",
            "character_approval",
            # The buttons that move a character or hand it over show no page of their own.
            "npc_list",
            "new_npc",
            "print_character",
            # The steps a document takes are buttons' presses, and its PDF is a file.
            "document_list",
            "show_document",
            "new_document",
            "edit_document",
            "issue_document",
            "replace_document",
            # The setup wizard's: on a site that is set up, each is the "not found" page.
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

        client = self.signed_in()
        for name, html in self.pages(client).items():
            with self.subTest(name, root_mode=False):
                self.assertNotIn(BANNER, html)
                self.assertNotIn(MARK, html)

        self.enter(client)
        shown = self.pages(client)
        self.assertEqual(set(shown), every)
        for name, html in shown.items():
            with self.subTest(name):
                self.assertIn(BANNER, html)
                self.assertRegex(html, r"<title>\[Root mode\] [^<]+</title>")
                self.assertRegex(
                    html,
                    r'<form method="post" action="/root-mode/leave/">\s*'
                    r'<input type="hidden" name="csrfmiddlewaretoken" value="\w+">\s*'
                    r'<button type="submit">Leave root mode</button>',
                )


    def test_the_pages_for_what_went_wrong_say_so_too(self):
        client, _ = self.in_root()
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = client.cookies
        for name, response, status in (
            ("no such page", client.get("/no-such-page/"), 404),
            ("no such record", client.get(f"/awaiting-merge/{uuid.uuid4()}/"), 404),
            ("no token", strict.post(LEAVE), 403),
        ):
            with self.subTest(name):
                html = response.content.decode()
                self.assertEqual(response.status_code, status)
                self.assertIn(BANNER, html)
                self.assertRegex(html, r"<title>\[Root mode\] [^<]+</title>")

    def test_those_pages_tell_someone_signed_out_nothing(self):
        strict = Client(enforce_csrf_checks=True)
        for name, response, status, says in (
            ("no such page", Client().get("/nowhere/typed-by-them/"), 404, "Not found"),
            ("no token", strict.post("/sign-in/", {"email": "typed-by-them"}), 403, "CSRF"),
        ):
            with self.subTest(name):
                html = response.content.decode()
                self.assertEqual(response.status_code, status)
                self.assertIn(says, html)
                self.assertIn('<a href="/sign-in/">Sign in</a>', html)
                for unwanted in (BANNER, MARK, "Signed in as", "typed-by-them", "Why can I"):
                    self.assertNotIn(unwanted, html)


class DoingThingsTests(RootModeTestCase):
    def setUp(self):
        super().setUp()
        role = Role(name="A", tags=[])
        save(Create(role), by=SYSTEM)
        old = versions(role)
        save(Update(role, {"name": "B"}, old), by=SYSTEM)
        edit = Update(role, {"name": "what Bea typed"}, old)
        (self.hers,) = save_or_keep(edit, by=Actor(self.bea.pk)).awaiting

    def address(self, what=""):
        return f"/awaiting-merge/{self.hers.pk}/{what}"

    def test_it_allows_what_was_refused_and_logs_it(self):
        client = self.signed_in()
        self.assertEqual(client.get(self.address()).status_code, 403)
        self.enter(client)
        self.assertContains(client.get(self.address()), "what Bea typed")
        self.assertEqual(client.post(self.address("settle/")).status_code, 302)
        line = Change.objects.filter(record_id=self.hers.pk, part="settled").last()
        self.assertEqual((line.actor_id, line.root_mode), (self.ada.pk, True))
        self.assertTrue(RootLogEntry.objects.filter(change_id=line.id).exists())

    def test_the_logo_may_be_changed_and_the_change_is_logged(self):
        client = self.signed_in()
        default = {"default": "1"}
        logo.change(b"a made-up logo", by=SYSTEM)
        self.assertEqual(client.post("/server-settings/logo/", default).status_code, 403)
        self.enter(client)
        self.assertRedirects(
            client.post("/server-settings/logo/", default),
            "/server-settings/",
            fetch_redirect_response=False,
        )
        self.assertIsNone(logo.version())
        entry = RootLogEntry.objects.get(record_kind="site_logo", part="picture")
        self.assertEqual((entry.actor_id, entry.before, entry.after), (self.ada.pk, None, None))

    def test_someone_elses_edit_is_not_called_yours(self):
        client, _ = self.in_root()
        for settled in (False, True):
            with self.subTest(settled=settled):
                if settled:
                    client.post(self.address("settle/"))
                html = client.get(self.address()).content.decode()
                main = html[html.index("<main>") : html.index("</main>")]
                self.assertIn("This is someone else's edit.", main)
                self.assertIn('<th scope="row">theirs</th>', main)
                for wrong in ("yours", "You have dealt", "you left", "your list", "you still"):
                    self.assertNotIn(wrong, main.replace('class="yours"', ""))
        self.assertIn("Its owner has dealt with this, or it was settled for them.", main)

    def test_your_own_is_still_yours(self):
        role = Role.objects.get()
        old = {"name": None}
        (mine,) = save_or_keep(
            Update(role, {"name": "what Ada typed"}, old), by=Actor(self.ada.pk)
        ).awaiting
        client, _ = self.in_root()
        response = client.get(f"/awaiting-merge/{mine.pk}/")
        self.assertContains(response, '<th scope="row">yours</th>')
        self.assertNotContains(response, "someone else's edit")

    def test_root_mode_does_not_show_deleted_records(self):
        save(Delete(self.hers), by=SYSTEM)
        client, _ = self.in_root()
        response = client.get(self.address())
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"what Bea typed", response.content)
        self.assertEqual(client.post(self.address("settle/")).status_code, 404)

    def test_changing_your_password_is_logged_and_keeps_root_mode(self):
        client, _ = self.in_root()
        new = "a quite different one"
        form = {"current_password": RIGHT, "new_password": new, "new_password_again": new}
        self.assertEqual(client.post("/change-password/", form).status_code, 302)
        self.assertTrue(self.root_mode(client))
        entry = RootLogEntry.objects.get(what="change", part="password")
        self.assertEqual((entry.actor_id, entry.before, entry.after), (self.ada.pk, None, None))
        line = Change.objects.get(id=entry.change_id)
        self.assertTrue(line.root_mode)
        for value in (RIGHT, "a quite different one", Person.objects.get(pk=self.ada.pk).password):
            self.assertNotIn(value, repr(list(RootLogEntry.objects.values())))

    def test_nothing_is_root_once_the_page_has_been_sent(self):
        client, _ = self.in_root()
        client.get("/")
        role = Role.objects.get()
        done = save(Update(role, {"name": "D"}, versions(role)), by=Actor(self.ada.pk))
        self.assertEqual({change.root_mode for change in done.changes}, {False})

    async def test_it_holds_when_served_as_uvicorn_serves_it(self):
        client = self.async_client
        self.clock += 30
        await client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        await client.post("/code/", {"code": self.code(self.secret)})
        self.assertEqual((await client.post(ENTER, {"password": RIGHT})).status_code, 302)
        self.assertContains(await client.get("/"), BANNER)
        self.assertEqual((await client.post(self.address("settle/"))).status_code, 302)

        def after():
            entry = RootLogEntry.objects.get(record_id=self.hers.pk, part="settled")
            self.assertEqual(entry.actor_id, self.ada.pk)
            role = Role.objects.get()
            done = save(Update(role, {"name": "D"}, versions(role)), by=Actor(self.ada.pk))
            self.assertEqual({change.root_mode for change in done.changes}, {False})

        await sync_to_async(after)()
        self.assertEqual((await client.post(LEAVE)).status_code, 302)
        self.assertNotContains(await client.get("/"), BANNER)
