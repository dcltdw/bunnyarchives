"""What the tests of email share. Nothing here reaches the network."""

import logging
from unittest import mock

from botocore.exceptions import ClientError
from django.test import override_settings

from core import ops
from core.save import SYSTEM
from mail import queue, sending
from mail.models import Email

ADA, BEA = "ada@example.org", "bea@example.org"
SENDER = "post@example.org"
KIND = "test_mail"
SECRET = "https://bunny.example.test/use/made-up-secret-word"

queue.add_kind(KIND, "A test email")


def put(to=ADA, subject="A subject", body="A body", **more):
    return queue.put(KIND, to, subject, body, **more)


def secret_email(to=ADA, **more):
    return put(to, body=f"Open {queue.LINK} to go on.", link=SECRET, **more)


def now_stored(email):
    return Email.objects.get(pk=email.pk)


def refused_by_ses(code, message="made up"):
    """What boto3 raises when SES says no."""
    return ClientError({"Error": {"Code": code, "Message": message}}, "SendEmail")


class StandInSes:
    """In place of boto3's sesv2 client: it keeps what it was asked to send."""

    def __init__(self):
        self.sent = []
        self.tries = 0
        self.trouble = None  # raised instead of sending, while it is set
        self.meanwhile = lambda: None  # run while a message is being sent

    def send_email(self, **message):
        self.tries += 1
        self.meanwhile()
        if self.trouble:
            raise self.trouble
        self.sent.append(message)
        return {"MessageId": "made-up"}


class Sending:
    """Sending is set up, through a stand-in. A test fails if boto3 is asked for a real client."""

    def setUp(self):
        super().setUp()
        self.ses = StandInSes()
        self.enterContext(
            override_settings(MAIL="ses:us-east-2", SITE_ADDRESS="bunny.example.test")
        )
        # Expected warnings aren't printed. assertLogs still sees them.
        quiet, logger = logging.NullHandler(), logging.getLogger("mail")
        logger.addHandler(quiet)
        self.addCleanup(logger.removeHandler, quiet)
        self.made_for = mock.patch.object(sending, "_client", return_value=self.ses).start()
        self.addCleanup(mock.patch.stopall)
        for name in ("boto3.client", "boto3.session.Session"):
            real = mock.patch(name).start()
            self.addCleanup(real.assert_not_called)

    def from_address(self, value=SENDER):
        ops.change("email-address", value, by=SYSTEM)
