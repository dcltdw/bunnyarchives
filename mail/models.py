"""mail's table: the emails that wait to be sent, and those of the last 30 days.

An email is not a record, so nothing of it goes into the change log, which keeps what it is
given for years. It holds someone's address, and `link` may hold a secret that lets someone
in: both are in the encrypted database only, and no printout of an email says either.
"""

import uuid

from django.db import models


class Email(models.Model):
    """One email. Written by mail.queue and mail.sending."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person_id = models.UUIDField(null=True)  # None: sent to an address, not to an account
    to = models.CharField(max_length=254)
    kind = models.CharField(max_length=40)  # see mail.queue.add_kind
    subject = models.CharField(max_length=200)
    body = models.TextField()  # with mail.queue.LINK where the secret goes
    link = models.TextField(blank=True)  # the secret, "" if none, and once it is done with
    made_at = models.DateTimeField()
    useless_after = models.DateTimeField(null=True)  # not sent from then on
    tries = models.PositiveIntegerField(default=0)
    next_try_at = models.DateTimeField()
    being_sent_since = models.DateTimeField(null=True)  # a sender has taken it
    sent_at = models.DateTimeField(null=True)
    given_up_at = models.DateTimeField(null=True)
    trouble = models.CharField(max_length=200, blank=True)  # why it hasn't been sent

    def __str__(self):
        # Never an address or a subject: this ends up in error messages and logs.
        return f"email {self.pk}"
