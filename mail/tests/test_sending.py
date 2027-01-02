"""Sending what waits, through a stand-in. Nothing here reaches the network."""

import datetime
import os
import tempfile
import threading
from email.header import decode_header, make_header
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from core import ops
from core.save import SYSTEM
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from mail import queue, sending
from mail.models import Email
from mail.tests.helpers import (
    ADA,
    BEA,
    SECRET,
    SENDER,
    Sending,
    now_stored,
    put,
    refused_by_ses,
    secret_email,
)
from operations import closed
from operations.tests.test_removals import Elsewhere

MINUTE = datetime.timedelta(minutes=1)
SECOND = datetime.timedelta(seconds=1)
DAYS_3 = datetime.timedelta(days=3)
WAITED = "It waited more than 3 days, so it was not sent."
RESTORED = (
    "The site was restored from a backup, so this was not sent. It may have been sent before."
)


class SendingCase(Sending, BunnyTestCase):
    pass


class SendTests(SendingCase):
    def test_nothing_is_sent_until_it_is_set_up(self):
        email = secret_email()
        for mail, sender in (("", ""), ("", SENDER), ("ses:us-east-2", "")):
            with self.subTest(mail=mail, sender=sender), self.settings(MAIL=mail):
                self.from_address(sender)
                self.assertFalse(sending.is_set_up())
                self.assertEqual(sending.send_due(), (0, 1))
        self.assertEqual(
            (self.ses.tries, now_stored(email).tries, now_stored(email).being_sent_since),
            (0, 0, None),
        )
        self.made_for.assert_not_called()
        self.from_address()
        self.assertTrue(sending.is_set_up())
        self.assertEqual(sending.send_due(), (1, 0))

    def test_it_is_sent_as_text_from_the_address_set(self):
        self.from_address()
        secret_email(subject="Your way in")
        self.assertEqual(sending.send_due(), (1, 0))
        self.assertEqual(
            self.ses.sent,
            [
                {
                    "FromEmailAddress": f'"bunnyarchives" <{SENDER}>',
                    "Destination": {"ToAddresses": [ADA]},
                    "Content": {
                        "Simple": {
                            "Subject": {"Data": "Your way in", "Charset": "UTF-8"},
                            "Body": {
                                "Text": {"Data": f"Open {SECRET} to go on.", "Charset": "UTF-8"}
                            },
                        }
                    },
                }
            ],
        )
        self.made_for.assert_called_once_with("us-east-2")

    def test_the_name_it_is_from_is_the_one_set_or_the_sites(self):
        self.from_address()
        for setting, value, shown in (
            ("site-name", "The Long Game", f'"The Long Game" <{SENDER}>'),
            ("email-name", 'Ada "A" \\ Bea, Ltd.', f'"Ada \\"A\\" \\\\ Bea, Ltd." <{SENDER}>'),
            # Only plain letters may be written as they are: SES takes others encoded.
            ("email-name", "Caf\u00e9", f"=?utf-8?b?Q2Fmw6k=?= <{SENDER}>"),
        ):
            with self.subTest(value):
                ops.change(setting, value, by=SYSTEM)
                put()
                sending.send_due()
                self.assertEqual(self.ses.sent[-1]["FromEmailAddress"], shown)

    def test_a_long_name_that_isnt_plain_letters_is_encoded_in_short_words(self):
        self.from_address()
        accented = "\u00c9t\u00e9 \u00e0 l'\u00c9tang, soci\u00e9t\u00e9 des archivistes " * 2
        # "Very long name", in Cyrillic
        cyrillic = "\u041e\u0447\u0435\u043d\u044c \u0434\u043b\u0438\u043d\u043d\u043e\u0435 " * 5
        for name in (accented[:60].strip(), cyrillic[:60].strip()):
            with self.subTest(name):
                ops.change("email-name", name, by=SYSTEM)
                put()
                sending.send_due()
                given = self.ses.sent[-1]["FromEmailAddress"]
                self.assertTrue(given.endswith(f" <{SENDER}>"), given)
                self.assertNotRegex(given, r"[\r\n]|  ")
                words = given.removesuffix(f" <{SENDER}>").split(" ")
                self.assertGreater(len(words), 1)
                for word in words:
                    self.assertRegex(word, r"^=\?utf-8\?[bq]\?\S+\?=$")
                    self.assertLessEqual(len(word), 75)  # RFC 2047
                self.assertEqual(str(make_header(decode_header(" ".join(words)))), name)

    def test_a_domain_that_isnt_plain_letters_is_sent_in_punycode(self):
        self.from_address()
        email = put("ada@ex\u00e4mple.org")
        self.assertEqual(sending.send_due(), (1, 0))
        self.assertEqual(
            self.ses.sent[0]["Destination"], {"ToAddresses": ["ada@xn--exmple-cua.org"]}
        )
        self.assertEqual(now_stored(email).to, "ada@ex\u00e4mple.org")  # as it was given

    def test_a_domain_that_cant_be_written_in_punycode_is_given_up_at_once(self):
        self.from_address()
        for domain in (
            "\u00fc" * 60 + ".org",  # too long once encoded
            # These would be turned into other letters, which is another domain.
            "fa\u00df.example.org",
            "\u03bf\u03b4\u03cc\u03c2.example.org",
            # Wide punctuation would become plain: here, a second address, and someone else's.
            "example.org\uff0cbea\uff20example.com",
        ):
            with self.subTest(domain):
                email = secret_email(f"ada@{domain}")
                with self.assertLogs("mail", "WARNING") as logged:
                    self.assertEqual(sending.send_due(), (0, 0))
                found = now_stored(email)
                self.assertEqual((found.tries, found.link, found.sent_at), (1, "", None))
                self.assertIsNotNone(found.given_up_at)
                self.assertEqual(
                    found.trouble, "The address's domain name can't be used to send to."
                )
                self.assertNotIn(domain, "\n".join(logged.output))
        self.assertEqual(self.ses.tries, 0)

    def test_one_never_tried_that_has_waited_more_than_3_days_is_not_sent(self):
        self.from_address()
        email = secret_email()
        late = email.made_at + DAYS_3 + SECOND
        self.assertEqual(sending.send_due(late), (0, 0))
        found = now_stored(email)
        self.assertEqual(
            (found.given_up_at, found.sent_at, found.tries, found.link, found.trouble),
            (late, None, 0, "", WAITED),
        )
        self.assertEqual(self.ses.tries, 0)

    def test_one_never_tried_that_has_waited_not_quite_3_days_is_sent(self):
        self.from_address()
        just_under, on_the_day = put(), put(BEA)
        Email.objects.filter(pk=on_the_day.pk).update(made_at=just_under.made_at - SECOND)
        self.assertEqual(sending.send_due(just_under.made_at + DAYS_3 - SECOND), (2, 0))

    def test_one_already_tried_is_not_given_up_just_for_its_age(self):
        self.from_address()
        tried, cut_off = put(), put(BEA)  # the second was taken, and nothing came of it
        now = tried.made_at + 2 * DAYS_3
        Email.objects.filter(pk=tried.pk).update(tries=1)
        Email.objects.filter(pk=cut_off.pk).update(being_sent_since=tried.made_at)
        self.assertEqual(sending.send_due(now), (2, 0))

    def test_the_link_is_forgotten_once_sent_or_given_up(self):
        self.from_address()
        sent = secret_email()
        sending.send_due()
        self.assertEqual(now_stored(sent).link, "")
        self.ses.trouble = refused_by_ses("BadRequestException")
        refused = secret_email()
        sending.send_due()
        self.assertEqual(now_stored(refused).link, "")
        useless = secret_email(useless_after=timezone.now())
        sending.send_due()
        self.assertEqual(now_stored(useless).link, "")
        self.ses.trouble = refused_by_ses("TooManyRequestsException")
        kept = secret_email()
        sending.send_due()
        self.assertEqual(now_stored(kept).link, SECRET)  # still to be sent
        sending.send_due(timezone.now() + datetime.timedelta(days=3))
        self.assertEqual(now_stored(kept).link, "")

    def test_trouble_is_tried_again_later(self):
        self.from_address()
        self.ses.trouble = refused_by_ses("TooManyRequestsException")
        email = secret_email()
        made = email.made_at
        when = made
        for tries, minutes in enumerate((1, 5, 15, 60, 360, 360), start=1):
            with self.subTest(tries=tries):
                self.assertEqual(sending.send_due(when), (0, 1))
                found = now_stored(email)
                self.assertEqual(
                    (found.tries, found.next_try_at - when, found.being_sent_since),
                    (tries, minutes * MINUTE, None),
                )
                self.assertEqual(found.trouble, "It wasn't sent (TooManyRequestsException).")
                sending.send_due(found.next_try_at - SECOND)
                self.assertEqual(self.ses.tries, tries)  # not yet
                when = found.next_try_at
        end = made + datetime.timedelta(days=3)
        sending.send_due(end - MINUTE)
        self.assertEqual(now_stored(email).next_try_at, end)  # not six hours past it
        self.assertIsNone(now_stored(email).given_up_at)
        self.assertEqual(sending.send_due(end), (0, 0))
        found = now_stored(email)
        self.assertEqual((found.given_up_at, found.sent_at), (end, None))
        self.assertEqual(found.trouble, "It wasn't sent (TooManyRequestsException).")

    def test_one_that_gets_through_in_the_end_is_sent_once(self):
        self.from_address()
        self.ses.trouble = OSError("made up")
        email = put()
        sending.send_due(email.made_at)
        self.assertEqual(now_stored(email).trouble, "It wasn't sent (OSError).")
        self.ses.trouble = None
        self.assertEqual(sending.send_due(email.made_at + MINUTE), (1, 0))
        self.assertEqual(sending.send_due(email.made_at + 99 * MINUTE), (0, 0))
        found = now_stored(email)
        self.assertEqual(
            (found.sent_at, found.tries, found.trouble, len(self.ses.sent)),
            (email.made_at + MINUTE, 2, "", 1),
        )

    def test_one_that_is_useless_by_now_is_given_up(self):
        self.from_address()
        now = timezone.now() + MINUTE
        useless = secret_email(useless_after=now)
        of_use = put(BEA, useless_after=now + SECOND)
        self.assertEqual(sending.send_due(now), (1, 0))
        found = now_stored(useless)
        self.assertEqual((found.given_up_at, found.tries, found.link), (now, 0, ""))
        self.assertEqual(found.trouble, "It was no use by the time it could be sent.")
        self.assertEqual(now_stored(of_use).sent_at, now)

    def test_one_being_sent_is_left_to_its_sender_though_it_is_useless_by_now(self):
        self.from_address()
        now = timezone.now()
        email = secret_email(useless_after=now + MINUTE)
        Email.objects.update(being_sent_since=now)
        self.assertEqual(sending.send_due(now + 2 * MINUTE), (0, 1))
        self.assertIsNone(now_stored(email).given_up_at)

    def test_one_taken_over_while_it_was_being_sent_is_left_to_whoever_has_it(self):
        self.from_address()
        email = put()
        theirs = timezone.now() + MINUTE  # another sender's mark, made while this one sends
        self.ses.meanwhile = lambda: Email.objects.update(being_sent_since=theirs)
        self.ses.trouble = refused_by_ses("TooManyRequestsException")
        self.assertEqual(sending.send_due(), (0, 1))
        stored = now_stored(email)
        self.assertEqual((stored.being_sent_since, stored.tries, stored.trouble), (theirs, 0, ""))

    def test_the_next_try_of_one_soon_useless_is_not_put_off_past_that(self):
        self.from_address()
        self.ses.trouble = OSError("made up")
        email = put()
        Email.objects.update(useless_after=email.made_at + 30 * SECOND)
        sending.send_due(email.made_at)
        self.assertEqual(now_stored(email).next_try_at, email.made_at + 30 * SECOND)

    def test_an_address_ses_refuses_is_given_up_at_once(self):
        self.from_address()
        self.ses.trouble = refused_by_ses("BadRequestException", f"Bad address {ADA}")
        email = put()
        now = timezone.now()
        self.assertEqual(sending.send_due(now), (0, 0))
        found = now_stored(email)
        self.assertEqual((found.given_up_at, found.tries), (now, 1))
        # SES says this of the sender's details too, so nobody is blamed.
        self.assertEqual(found.trouble, "The sending service refused it as it was written.")

    def test_other_refusals_are_tried_again(self):
        # Such as while the account may only send to addresses it has checked, or before the
        # server has been given permission: the address is not at fault.
        self.from_address()
        for code in (
            "MessageRejected",
            "MailFromDomainNotVerifiedException",
            "AccessDeniedException",
            "SendingPausedException",
        ):
            with self.subTest(code):
                self.ses.trouble = refused_by_ses(code)
                email = put()
                sending.send_due()
                self.assertIsNone(now_stored(email).given_up_at)

    def test_one_cut_off_while_sending_is_tried_again_after_10_minutes(self):
        self.from_address()
        email = put()
        now = timezone.now()
        self.ses.trouble = KeyboardInterrupt()  # the program is stopped part way
        with self.assertRaises(KeyboardInterrupt):
            sending.send_due(now)
        self.assertEqual(now_stored(email).being_sent_since, now)
        self.ses.trouble = None
        self.assertEqual(sending.send_due(now + 10 * MINUTE - SECOND), (0, 1))
        self.assertEqual(self.ses.tries, 1)
        self.assertEqual(sending.send_due(now + 10 * MINUTE), (1, 0))
        self.assertIsNone(now_stored(email).being_sent_since)

    def test_the_oldest_due_goes_first(self):
        self.from_address()
        first, second = put(subject="first"), put(subject="second")
        Email.objects.filter(pk=second.pk).update(next_try_at=first.made_at - MINUTE)
        sending.send_due()
        subjects = [each["Content"]["Simple"]["Subject"]["Data"] for each in self.ses.sent]
        self.assertEqual(subjects, ["second", "first"])

    def test_a_run_stops_after_a_while_and_the_next_goes_on(self):
        self.from_address()
        for _ in range(3):
            put()
        clock = [0]
        self.ses.meanwhile = lambda: clock.__setitem__(0, clock[0] + sending.RUN_SECONDS)
        with mock.patch.object(sending.time, "monotonic", lambda: clock[0]):
            self.assertEqual(sending.send_due(), (1, 2))
            self.assertEqual(sending.send_due(), (1, 1))

    def test_no_error_or_log_line_holds_the_address_the_body_or_the_link(self):
        self.from_address()
        told = f"Refused: to {ADA}, body Open {SECRET} to go on., about A subject"
        for trouble in (
            refused_by_ses("TooManyRequestsException", told),
            refused_by_ses("BadRequestException", told),
            ValueError(told),
        ):
            with self.subTest(trouble=type(trouble).__name__):
                Email.objects.all().delete()
                self.ses.trouble = trouble
                email = secret_email()
                with self.assertLogs("mail", "WARNING") as logged:
                    sending.send_due()
                said = "\n".join(logged.output) + now_stored(email).trouble
                self.assertIn(str(email.pk), said)
                for private in (ADA, "go on", SECRET, "A subject"):
                    self.assertNotIn(private, said)
                self.assertFalse([record for record in logged.records if record.exc_info])

    def test_nothing_is_sent_while_the_site_is_closed_after_a_restore(self):
        self.from_address()
        email = put()
        with tempfile.TemporaryDirectory() as folder, self.settings(DATA_DIR=Path(folder)):
            closed.close()
            self.assertEqual(sending.send_due(), (0, 1))
            self.assertEqual((self.ses.tries, now_stored(email).tries), (0, 0))
            closed.open_site()
            self.assertEqual(sending.send_due(), (1, 0))

    def test_a_practice_server_sends_nothing(self):
        self.from_address()
        put()
        with mock.patch.dict(os.environ, BUNNY_PRACTICE="1"):
            self.assertEqual(sending.send_due(), (0, 1))
        self.made_for.assert_not_called()
        with mock.patch.dict(os.environ, BUNNY_PRACTICE="0"):
            self.assertEqual(sending.send_due(), (1, 0))

    def test_print_prints_it_and_asks_nothing_of_aws(self):
        self.from_address()
        secret_email()
        with self.settings(MAIL="print"), mock.patch("sys.stdout", new=StringIO()) as printed:
            self.assertEqual(sending.send_due(), (1, 0))
        for part in (SENDER, ADA, "A subject", f"Open {SECRET} to go on."):
            self.assertIn(part, printed.getvalue())
        self.made_for.assert_not_called()


class CommandTests(SendingCase):
    def run_it(self):
        out = StringIO()
        call_command("send_mail", stdout=out)
        return out.getvalue()

    def test_it_says_what_it_did_and_is_quiet_when_there_is_nothing_to_say(self):
        self.assertEqual(self.run_it(), "")
        put()
        self.assertEqual(self.run_it(), "")  # not set up: not a line a minute about it
        self.from_address()
        self.assertEqual(self.run_it(), "Sent 1. 0 still waiting.\n")
        self.ses.trouble = OSError("made up")
        put()
        with self.assertLogs("mail", "WARNING"):
            self.assertEqual(self.run_it(), "Sent 0. 1 still waiting.\n")


class AfterARestoreTests(Sending, Elsewhere, BunnyTestCase):
    def setUp(self):
        super().setUp()
        data = self.folder / "data"
        data.mkdir()
        self.enterContext(override_settings(DATA_DIR=data))
        self.to_folder()

    def repeat(self):
        call_command("repeat_removals", stdout=StringIO(), stderr=StringIO())

    def test_after_a_restore_nothing_that_was_waiting_is_sent(self):
        self.from_address()
        email = secret_email()
        closed.begin_restore(timezone.now())
        self.repeat()
        found = now_stored(email)
        self.assertEqual((found.trouble, found.link, found.sent_at), (RESTORED, "", None))
        self.assertIsNotNone(found.given_up_at)
        closed.open_site()
        self.assertEqual(sending.send_due(), (0, 0))
        self.assertEqual(self.ses.tries, 0)

    def test_run_at_any_other_time_it_holds_nothing(self):
        email = put()
        self.repeat()
        self.assertIsNone(now_stored(email).given_up_at)


class TwoSendersTests(Sending, BunnyTransactionTestCase):
    """Each in a thread, with its own connection to the one database, as two runs would be."""

    def in_a_thread(self, do):
        failed = []

        def run():
            try:
                do()
            except Exception as error:
                failed.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        return thread, failed

    def test_two_senders_at_once_send_it_once(self):
        self.from_address()
        email = put()
        sending_now, go_on, found = threading.Event(), threading.Event(), []

        def wait():
            sending_now.set()
            go_on.wait(30)

        self.ses.meanwhile = wait
        first, first_failed = self.in_a_thread(lambda: found.append(sending.send_due()))
        self.assertTrue(sending_now.wait(30), "the first never started to send")
        second, second_failed = self.in_a_thread(lambda: found.append(sending.send_due()))
        second.join(30)
        go_on.set()
        first.join(30)
        self.assertEqual((first_failed, second_failed), ([], []))
        self.assertEqual(found, [(0, 1), (1, 0)])  # the second left it to the first
        self.assertEqual((self.ses.tries, now_stored(email).tries), (1, 1))

    def test_many_are_shared_between_them_with_none_sent_twice(self):
        self.from_address()
        for number in range(30):
            put(subject=str(number))
        both = threading.Barrier(2, timeout=30)

        def send():
            both.wait()
            sending.send_due()

        threads = [self.in_a_thread(send) for _ in range(2)]
        for thread, _ in threads:
            thread.join(60)
        self.assertEqual([failed for _, failed in threads], [[], []])
        subjects = [each["Content"]["Simple"]["Subject"]["Data"] for each in self.ses.sent]
        self.assertEqual(sorted(subjects, key=int), [str(number) for number in range(30)])
        self.assertFalse(Email.objects.filter(sent_at=None).exists())


class RealClientTests(SimpleTestCase):
    def test_it_is_ses_in_the_region_named_with_the_servers_own_sign_in(self):
        with mock.patch("boto3.session.Session") as session:
            made = sending._client("us-east-2")
        client = session.return_value.client
        self.assertIs(made, client.return_value)
        session.assert_called_once_with()  # no keys of anyone's
        (service,), asked = client.call_args
        self.assertEqual((service, asked["region_name"]), ("sesv2", "us-east-2"))
        self.assertEqual(set(asked), {"region_name", "config"})
        # The queue does the trying again: a second try inside one call could send it twice.
        self.assertEqual(asked["config"].retries, {"total_max_attempts": 1})
        self.assertTrue(asked["config"].connect_timeout <= 10)
        self.assertTrue(asked["config"].read_timeout <= 30)
