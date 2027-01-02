"""The pages of the email queue, and the note on Roles about the new tag."""

import datetime

from django.utils import timezone

from core.grants import give
from core.models import Role
from core.roles import DEFAULT_ROLES, SUGGESTED, install_default_roles
from core.save import SYSTEM, Create, Delete, Update, save, versions
from core.testing import BunnyTestCase
from mail import queue
from mail.models import Email
from mail.tests.helpers import ADA, BEA, SECRET, Sending, put, secret_email
from people.tests.helpers import RIGHT, make_person
from people.tests.test_second_step import CodeClock

LIST = "/email/"
CAT = "cat@example.org"
NOT_SET_UP = "isn't set up yet"


def reading(email):
    return f"{LIST}{email.pk}/"


def hours(count):
    return datetime.timedelta(hours=count)


class PageCase(BunnyTestCase):
    def sign_in(self, *tags):
        """Sign in as Cat, who holds these tags."""
        cat = make_person(CAT, name="Cat")
        for tag in tags:
            give(cat.pk, tag=tag, by=SYSTEM)
        self.client.post("/sign-in/", {"email": CAT, "password": RIGHT})
        return cat


class ListTests(PageCase):
    def three(self):
        ada = make_person(ADA, name="Ada")
        now = timezone.now()
        sent = put(ada, subject="Private subject one", body="Private body one")
        given_up = put(BEA, subject="Private subject two", body="Private body two")
        waiting = secret_email("dan@example.org", subject="Private subject three")
        Email.objects.filter(pk=sent.pk).update(sent_at=now)
        Email.objects.filter(pk=given_up.pk).update(
            given_up_at=now, trouble="The sending service refused it as it was written."
        )
        Email.objects.filter(pk=waiting.pk).update(made_at=now - hours(3))
        return ada

    def test_staff_see_who_what_and_how_long_but_no_subject_or_body(self):
        self.three()
        self.sign_in("Staff")
        response = self.client.get(LIST)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode().replace("\xa0", " ")
        for who in ("Ada", ADA, BEA, "dan@example.org"):
            self.assertIn(who, html)
        self.assertIn("A test email", html)
        self.assertIn("3 hours", html)
        self.assertIn("The sending service refused it as it was written.", html)
        # Waiting first, then given up, then sent.
        self.assertLess(html.index("dan@example.org"), html.index(BEA))
        self.assertLess(html.index(BEA), html.index(ADA))
        for private in ("Private subject", "Private body", "go on", SECRET, queue.LINK):
            self.assertNotIn(private, html)
        self.assertNotIn(reading(Email.objects.first()), html)  # Cat can't read them

    def test_the_longest_waiting_is_first_and_the_latest_done_is_first(self):
        now = timezone.now()
        for number, who in enumerate((ADA, BEA, CAT + ".test")):
            waiting = put("w." + who)
            done = put("s." + who)
            Email.objects.filter(pk=waiting.pk).update(made_at=now - hours(3 - number))
            Email.objects.filter(pk=done.pk).update(sent_at=now - hours(3 - number))
        self.sign_in("Staff")
        html = self.client.get(LIST).content.decode()
        order = [
            *(f"w.{who}" for who in (ADA, BEA, CAT + ".test")),
            *(f"s.{who}" for who in (CAT + ".test", BEA, ADA)),
        ]
        self.assertEqual(sorted(order, key=html.index), order)

    def test_the_list_takes_staff(self):
        self.assertRedirects(
            self.client.get(LIST), f"/sign-in/?next={LIST}", fetch_redirect_response=False
        )
        self.sign_in("EmailReader")
        self.assertEqual(self.client.get(LIST).status_code, 403)

    def test_with_nothing_queued_it_says_so(self):
        self.sign_in("Staff")
        self.assertContains(self.client.get(LIST), "No email is waiting.")


class ClosedDuringSetupTests(PageCase):
    set_up_site = False

    def test_both_pages_are_closed(self):
        email = put()
        self.sign_in("Staff", "EmailReader")
        for page in (LIST, reading(email)):
            with self.subTest(page):
                closed = "This page stays closed until the site has been set up."
                self.assertContains(self.client.get(page), closed, status_code=403)


class SetUpTests(Sending, PageCase):
    def test_it_says_if_sending_is_not_set_up(self):
        self.sign_in("Staff")
        self.assertContains(self.client.get(LIST), NOT_SET_UP)
        self.from_address()
        self.assertNotContains(self.client.get(LIST), NOT_SET_UP)
        with self.settings(MAIL=""):
            self.assertContains(self.client.get(LIST), NOT_SET_UP)
        self.assertEqual(self.ses.tries, 0)  # looking at the page sends nothing


class ReadTests(CodeClock, PageCase):
    def test_reading_one_takes_emailreader(self):
        email = put(subject="The subject", body="First line.\n<b>second</b>")
        nowhere = f"{LIST}00000000-0000-0000-0000-000000000000/"
        cat = self.sign_in("Staff")
        for page in (reading(email), nowhere):  # the same answer, there or not
            with self.subTest(page):
                response = self.client.get(page)
                self.assertContains(response, "EmailReader", status_code=403)
                self.assertNotIn("The subject", response.content.decode())
        give(cat.pk, tag="EmailReader", by=SYSTEM)
        response = self.client.get(reading(email))
        for shown in ("The subject", "First line.", "&lt;b&gt;second&lt;/b&gt;", ADA):
            self.assertContains(response, shown)
        self.assertEqual(self.client.get(nowhere).status_code, 404)
        self.assertContains(self.client.get(LIST), reading(email))

    def test_the_link_is_never_shown(self):
        email = secret_email(subject="Your way in")
        done_with = secret_email(subject="An older way in")
        Email.objects.filter(pk=done_with.pk).update(sent_at=timezone.now(), link="")
        self.sign_in("EmailReader", "Staff")
        for page in (reading(email), reading(done_with)):
            response = self.client.get(page)
            self.assertContains(response, "Open [a private link] to go on.")
            self.assertNotIn(SECRET, response.content.decode())
            self.assertNotIn("made-up-secret-word", response.content.decode())
        self.assertNotIn(SECRET, self.client.get(LIST).content.decode())

    def test_not_even_in_root_mode(self):
        email = secret_email()
        self.start_clock()
        ada = make_person(ADA, name="Ada")
        give(ada.pk, tag="root", by=SYSTEM)
        self.ada = ada
        secret = self.enrol()
        self.clock += 30
        client = self.device()
        self.send(client, self.code(secret))
        client.post("/root-mode/", {"password": RIGHT})
        response = client.get(reading(email))
        self.assertTrue(response.wsgi_request.viewer.root_mode)
        self.assertContains(response, "Open [a private link] to go on.")
        self.assertNotIn(SECRET, response.content.decode())
        self.assertContains(client.get(LIST), reading(email))


class NewTagTests(CodeClock, PageCase):
    NOTE = "EmailReader</strong> is new"

    def tag_admin(self):
        """A browser signed in as someone with TagAdmin, which takes a code."""
        self.start_clock()
        self.ada = make_person(ADA, name="Ada")
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        secret = self.enrol()
        self.clock += 30
        client = self.device()
        self.send(client, self.code(secret))
        return client

    def test_a_new_tag_that_no_role_has_is_suggested(self):
        # As a site set up before the update: its Director Role lacks the tag.
        install_default_roles(SYSTEM)
        director = Role.objects.get(default_key="Director")
        without = sorted(set(director.tags) - {"EmailReader"})
        save(Update(director, {"tags": without}, versions(director)), by=SYSTEM)
        client = self.tag_admin()
        self.assertContains(client.get("/roles/"), self.NOTE)
        self.assertContains(client.get("/roles/"), "suggested for the Director Role")
        other = Role(name="Readers", tags=["EmailReader"])
        save(Create(other), by=SYSTEM)
        self.assertNotContains(client.get("/roles/"), self.NOTE)
        save(Delete(other), by=SYSTEM)  # a deleted Role gives nobody anything
        self.assertContains(client.get("/roles/"), self.NOTE)

    def test_a_new_site_has_nothing_suggested(self):
        install_default_roles(SYSTEM)
        client = self.tag_admin()
        response = client.get("/roles/")
        self.assertContains(response, "Director")
        self.assertNotContains(response, "is new")

    def test_what_is_suggested_is_what_new_sites_get(self):
        self.assertEqual(SUGGESTED, {"EmailReader": "Director"})
        for tag, role in SUGGESTED.items():
            self.assertIn(tag, DEFAULT_ROLES[role])
