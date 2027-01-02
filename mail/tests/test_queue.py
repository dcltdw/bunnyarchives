"""The email queue: what goes into it, what leaves it, and the email about a refused edit."""

import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core import ops, tidy
from core.merge import Refused, save_or_keep, settle
from core.models import Role
from core.names import check_name
from core.save import SYSTEM, Actor, Create, Delete, Purge, Update, save, versions
from core.testing import BunnyTestCase
from mail import queue, sending
from mail.models import Email
from mail.tests.helpers import ADA, BEA, KIND, SECRET, now_stored, put, secret_email
from people.models import Person
from people.tests.helpers import make_person

SECOND = datetime.timedelta(seconds=1)


def a_role():
    role = Role(name="Writers", tags=["Committer"])
    save(Create(role), by=SYSTEM)
    return role


class PutTests(BunnyTestCase):
    def test_an_email_is_queued_with_the_change_it_is_about_or_not_at_all(self):
        ada = make_person(ADA)
        with self.assertRaisesMessage(RuntimeError, "stop"), transaction.atomic():
            a_role()
            put(ada)
            raise RuntimeError("stop")
        self.assertEqual((Role.objects.count(), Email.objects.count()), (0, 0))
        with transaction.atomic():
            a_role()
            put(ada)
        self.assertEqual((Role.objects.count(), Email.objects.count()), (1, 1))

    def test_it_holds_what_was_given_and_waits(self):
        ada = make_person(ADA)
        before = timezone.now()
        later = before + datetime.timedelta(hours=1)
        email = now_stored(secret_email(ada, useless_after=later))
        self.assertEqual(
            (email.person_id, email.to, email.kind, email.subject, email.body, email.link),
            (ada.pk, ADA, KIND, "A subject", f"Open {queue.LINK} to go on.", SECRET),
        )
        self.assertTrue(before <= email.made_at <= timezone.now())
        self.assertEqual(
            (email.useless_after, email.next_try_at, email.tries), (later, email.made_at, 0)
        )
        self.assertEqual(
            (email.being_sent_since, email.sent_at, email.given_up_at, email.trouble),
            (None, None, None, ""),
        )
        to_an_address = put(BEA)
        self.assertEqual((to_an_address.person_id, to_an_address.to), (None, BEA))
        self.assertEqual(to_an_address.link, "")

    def test_someone_deleted_or_with_no_email_gets_none(self):
        nameless = make_person("", name="No address")
        gone = make_person(ADA)
        as_it_was = Person.objects.get(pk=gone.pk)  # read before they were deleted
        save(Delete(gone), by=SYSTEM)
        for to in (nameless, gone, as_it_was, Person(email=BEA), ""):
            with self.subTest(to=to):
                self.assertIsNone(put(to))
        self.assertEqual(Email.objects.count(), 0)

    def test_a_subject_or_address_with_a_line_break_is_refused(self):
        for bad in ("two\nlines", "two\r\nlines", "at the end\n", "a\u2028b", "a\x0bb"):
            for values in ({"subject": bad}, {"to": bad}):
                with self.subTest(values=values):
                    with self.assertRaises(ValueError) as refused:
                        put(**values)
                    self.assertNotIn(bad, str(refused.exception))
        self.assertEqual(Email.objects.count(), 0)

    def test_a_secret_needs_a_place_in_the_body(self):
        with self.assertRaises(ValueError) as refused:
            put(body="No place for it.", link=SECRET)
        self.assertNotIn(SECRET, str(refused.exception))
        self.assertEqual(Email.objects.count(), 0)

    def test_a_place_for_a_secret_needs_the_secret(self):
        with self.assertRaises(ValueError):
            put(body=f"Open {queue.LINK} to go on.")  # it would be sent just like that
        self.assertEqual(Email.objects.count(), 0)

    def test_text_that_isnt_one_address_is_refused(self):
        for bad in (
            "ada@example.org, bea@example.org",
            "ada@example.org;bea@example.org",
            "Ada <ada@example.org>",
            "ada@example.org ",
            "not-an-address",
            "ada@",
        ):
            with self.subTest(bad):
                with self.assertRaises(ValueError) as refused:
                    put(bad)
                error = refused.exception
                self.assertNotIn("ada", str(error))
                # Nothing hangs on it that quotes the address, as Django's own complaint does.
                self.assertEqual((error.__cause__, error.__context__), (None, None))
        self.assertEqual(Email.objects.count(), 0)
        self.assertIsNotNone(put("ada@ex\u00e4mple.org"))  # the site takes this, so it goes

    def test_each_kind_of_email_is_added_once(self):
        queue.add_kind(KIND, "A test email")  # the same again is fine
        with self.assertRaisesMessage(ValueError, KIND):
            queue.add_kind(KIND, "Something else")
        self.assertEqual(queue.kind_label(KIND), "A test email")
        with self.assertRaisesMessage(ValueError, "no-such-kind"):
            queue.put("no-such-kind", ADA, "A subject", "A body")

    def test_neither_its_name_nor_its_printout_says_who_or_what(self):
        email = secret_email()
        for text in (str(email), repr(email)):
            self.assertIn(str(email.pk), text)
            for private in (ADA, "A subject", "go on", SECRET):
                self.assertNotIn(private, text)


class OldAndHeldTests(BunnyTestCase):
    def three(self, when):
        """One sent and one given up `when`, and one still waiting since long before."""
        sent, given_up, waiting = put(subject="sent"), put(subject="given up"), secret_email()
        Email.objects.filter(pk=sent.pk).update(sent_at=when)
        Email.objects.filter(pk=given_up.pk).update(given_up_at=when)
        long_ago = when - datetime.timedelta(days=400)
        Email.objects.filter(pk=waiting.pk).update(made_at=long_ago, next_try_at=long_ago)
        return sent, given_up, waiting

    def test_old_ones_are_deleted(self):
        when = timezone.now()
        *_, waiting = self.three(when)
        self.assertEqual(queue.KEEP, datetime.timedelta(days=30))
        self.assertEqual(queue.forget_old(when + queue.KEEP - SECOND), 0)
        self.assertEqual(Email.objects.count(), 3)
        self.assertEqual(queue.forget_old(when + queue.KEEP), 2)
        self.assertEqual(queue.forget_old(when + 100 * queue.KEEP), 0)
        self.assertEqual([email.pk for email in Email.objects.all()], [waiting.pk])

    def test_the_daily_tidy_deletes_them(self):
        when = timezone.now()
        self.three(when)
        self.assertIn(("Old emails", 2), tidy.run(now=when + queue.KEEP))
        self.assertEqual(Email.objects.count(), 1)

    def test_the_daily_tidy_gives_up_those_past_their_use(self):
        # Sending may be off, and nothing else then gets rid of a link that has run out.
        now = timezone.now()
        useless = secret_email(useless_after=now)
        of_use = secret_email(useless_after=now + SECOND)
        no_limit = secret_email()
        being_sent, let_go = secret_email(useless_after=now), secret_email(useless_after=now)
        Email.objects.filter(pk=being_sent.pk).update(being_sent_since=now)
        long_ago = now - datetime.timedelta(minutes=10)  # cut off, so nobody has it now
        Email.objects.filter(pk=let_go.pk).update(being_sent_since=long_ago)
        self.assertIn(("Emails past their use", 2), tidy.run(now=now))
        for email in (useless, let_go):
            found = now_stored(email)
            self.assertEqual(
                (found.given_up_at, found.link, found.trouble),
                (now, "", "It was no use by the time it could be sent."),
            )
        for email in (of_use, no_limit, being_sent):
            found = now_stored(email)
            self.assertEqual((found.given_up_at, found.link), (None, SECRET))

    def test_holding_gives_up_everything_that_waits_and_nothing_else(self):
        when = timezone.now()
        sent, given_up, waiting = self.three(when)
        Email.objects.filter(pk=waiting.pk).update(being_sent_since=when)
        before = [
            list(Email.objects.filter(pk=each.pk).values()) for each in (sent, given_up)
        ]
        self.assertEqual(queue.hold_all("Held for a made-up reason."), 1)
        held = now_stored(waiting)
        self.assertGreaterEqual(held.given_up_at, when)
        self.assertEqual(
            (held.trouble, held.link, held.being_sent_since, held.sent_at),
            ("Held for a made-up reason.", "", None, None),
        )
        self.assertEqual(
            [list(Email.objects.filter(pk=each.pk).values()) for each in (sent, given_up)],
            before,
        )
        self.assertEqual(queue.hold_all("Again."), 0)


class RemovedTests(BunnyTestCase):
    """What the queue holds about someone goes when they are deleted or erased."""

    def held(self):
        return sorted(Email.objects.values_list("subject", flat=True))

    def test_deleting_someone_takes_their_emails(self):
        ada, bea = make_person(ADA), make_person(BEA)
        put(ada, subject="by person")
        put("Ada@Example.org", subject="by address")
        put(bea, subject="another's")
        sent = put(ada, subject="already sent")
        Email.objects.filter(pk=sent.pk).update(sent_at=timezone.now())
        save(Delete(ada), by=SYSTEM)
        self.assertEqual(self.held(), ["another's"])

    def test_those_sent_to_an_address_they_no_longer_have_go_too(self):
        ada = make_person(ADA)
        put(ada, subject="to the old address")
        save(Update(ada, {"email": "ada.new@example.org"}, versions(ada)), by=SYSTEM)
        self.assertEqual(self.held(), ["to the old address"])  # a change is no removal
        save(Delete(ada), by=SYSTEM)
        self.assertEqual(self.held(), [])

    def test_erasing_their_details_takes_what_was_queued_since(self):
        ada = make_person(ADA)
        save(Delete(ada), by=SYSTEM)
        put(ADA, subject="your account was deleted")  # to the address: they get no other
        put(BEA, subject="another's")
        self.assertEqual(self.held(), ["another's", "your account was deleted"])
        save(Purge(ada, ("name", "email")), by=SYSTEM)
        self.assertEqual(self.held(), ["another's"])

    def test_erasing_takes_what_is_queued_under_their_account_whatever_the_address(self):
        ada = make_person(ADA)
        put(ada, subject="theirs")
        Email.objects.update(to="old@example.org")
        save(Purge(ada, ("email",)), by=SYSTEM)
        self.assertEqual(self.held(), [])

    def test_deleting_something_else_leaves_them(self):
        put(ADA)
        save(Delete(a_role()), by=SYSTEM)
        self.assertEqual(Email.objects.count(), 1)


class RefusedEditTests(BunnyTestCase):
    def refuse_an_edit(self, owner):
        """`owner` changes a Role's name and tags, which someone else changed meanwhile."""
        role = a_role()
        seen = versions(role)
        theirs = {"name": "Poets", "tags": ["LetterReader"]}
        save(Update(role, theirs, versions(role)), by=SYSTEM)
        typed = {"name": "Dramatists", "tags": ["DocumentIssuer"]}
        done = save_or_keep(Update(role, typed, seen), by=Actor(owner.pk))
        self.assertIsInstance(done, Refused)
        self.assertEqual(len(done.awaiting), 2)
        return done

    def test_a_refused_edit_emails_its_owner_once(self):
        ada = make_person(ADA, name="Ada")
        with self.settings(SITE_ADDRESS="bunny.example.test"):
            self.refuse_an_edit(ada)
        (email,) = Email.objects.all()
        self.assertEqual(
            (email.person_id, email.to, email.kind, email.link),
            (ada.pk, ADA, "edit-refused", ""),
        )
        self.assertIn("https://bunny.example.test/awaiting-merge/", email.body)
        self.assertEqual(queue.kind_label(email.kind), "An edit wasn't saved")
        for private in ("Writers", "Poets", "Dramatists", "DocumentIssuer", "Committer"):
            self.assertNotIn(private, email.subject + email.body)

    def test_settling_it_sends_nothing_more(self):
        ada = make_person(ADA)
        done = self.refuse_an_edit(ada)
        settle(done.awaiting[0], by=Actor(ada.pk))
        self.assertEqual(Email.objects.count(), 1)

    def test_no_name_can_be_taken_for_the_links_place(self):
        # Else a site or a player named for it would make queueing their emails fail.
        with self.assertRaises(ValidationError):
            check_name(f"The {queue.LINK} Game")

    def test_an_owner_with_no_email_gets_none_and_the_edit_is_still_kept(self):
        self.refuse_an_edit(make_person("", name="No address"))
        self.assertEqual(Email.objects.count(), 0)

    def test_the_address_is_the_servers_own(self):
        with self.settings(SITE_ADDRESS="bunny.example.test", ALLOWED_HOSTS=["other.test"]):
            self.assertEqual(sending.address("/a/b/"), "https://bunny.example.test/a/b/")
        with self.settings(SITE_ADDRESS=""):  # a developer's own computer
            self.assertEqual(sending.address("/a/b/"), "http://localhost:8000/a/b/")
