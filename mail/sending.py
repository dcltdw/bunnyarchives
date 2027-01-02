"""Sending what waits in the queue. "manage.py send_mail" does it, which the server runs each
minute.

BUNNY_MAIL says where email goes (bunnyarchives/settings.py). Nothing is sent until it is set
and the server settings have an address for email to come from.

An email is taken in one transaction, sent outside any, and the result written in another:
nobody's saving waits for SES, and two senders at once don't both send one. A sender that is
stopped part way leaves it taken, and after 10 minutes it is sent again. So an email can
arrive twice, and is not lost that way.

One that has waited more than 3 days before it was ever tried, as while sending is off, is
given up instead: what was news then shouldn't arrive when email is switched on.

No log line or `trouble` holds an address, a subject, a body or a link, and no error's text is
put in either, as AWS's can quote what it was given: its kind is enough.
"""

import functools
import logging
import re
import time
from collections.abc import Callable
from datetime import timedelta
from email.header import Header

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.encoding import punycode
from django.views.decorators.debug import sensitive_variables

from core import ops
from mail import queue
from mail.models import Email

RUN_SECONDS = 30  # one run stops after this: it holds up an update while it runs
# How long after each failed try the next is. The last one stands for all that follow.
LATER = tuple(timedelta(minutes=minutes) for minutes in (1, 5, 15, 60, 360))
GIVE_UP_AFTER = timedelta(days=3)  # from when it was made, whether it was tried or not
SECONDS_TO_CONNECT = 5
SECONDS_TO_ANSWER = 15

_WAITED = "It waited more than 3 days, so it was not sent."
# SES says the same of the sender's details as of the recipient's, so neither is blamed.
_REFUSED = "The sending service refused it as it was written."
_BAD_DOMAIN = "The address's domain name can't be used to send to."
# Punycode, as Python makes it, turns these into other letters or drops them: another domain.
_ALTERED = frozenset("\u00df\u1e9e\u03c2\u200c\u200d")
_PLAIN_DOMAIN = re.compile(r"[A-Za-z0-9.-]+")

log = logging.getLogger(__name__)

# Says whether email may be sent just now. See `set_send_check`.
_may_send: Callable[[], bool] = lambda: True


class Undeliverable(Exception):
    """This email can never be delivered as it is, such as one that SES refuses.

    Any words it is given are shown to staff in place of the usual ones, so they hold nothing
    private.
    """


def set_send_check(check: Callable[[], bool]) -> None:
    """Have `check()` asked before anything is sent. operations says whether the site is one
    that may send just now, and mail can't import it.
    """
    global _may_send
    _may_send = check


def is_set_up() -> bool:
    """Whether the server has somewhere to send email, and the site an address it comes from."""
    return bool(settings.MAIL) and bool(ops.get("email-address"))


def can_send() -> bool:
    """Whether email queued now would be sent: it is set up, and this is a site that may send,
    which a practice server isn't. Where it wouldn't be, nobody is asked to open a link.
    """
    return is_set_up() and _may_send()


def address(path: str) -> str:
    """The full address of a page of this site, for an email. `path` begins with "/".

    It is the server's own, never taken from a request: whoever sends a request chooses what
    it says, and could have a secret link lead to themselves. Without BUNNY_SITE_ADDRESS,
    which every server has, it is a developer's own computer.
    """
    if settings.SITE_ADDRESS:
        return f"https://{settings.SITE_ADDRESS}{path}"
    return f"http://localhost:8000{path}"


def send_due(now=None) -> tuple[int, int]:
    """Send what is due, oldest first. Returns how many were sent, and how many still wait."""
    clock = (lambda: now) if now else timezone.now
    sent = 0
    if is_set_up():
        # Made when first wanted, and once for the run.
        transport = functools.cache(_transport)
        stop_at = time.monotonic() + RUN_SECONDS
        while time.monotonic() < stop_at and _may_send():
            if (email := _take(clock())) is None:
                break
            sent += _try(email, transport, clock)
    return sent, queue.waiting().count()


def _take(now) -> Email | None:
    """The next email to send, marked as taken. Those that are no use any more, or have waited
    too long, are given up.

    The transaction takes the write lock as it starts (settings), so a second sender reads
    this one's mark, never the email as it was before.
    """
    with transaction.atomic():
        # Not one that another sender is sending, even to give it up.
        free = queue.not_being_sent(now)
        queue.give_up_useless(now)
        # Never tried, and not even taken: one that was may have gone.
        stale = free.filter(tries=0, being_sent_since=None, made_at__lt=now - GIVE_UP_AFTER)
        queue.give_up(stale, _WAITED, now)
        email = free.filter(next_try_at__lte=now).order_by("next_try_at", "made_at").first()
        if email:
            email.being_sent_since = now
            Email.objects.filter(pk=email.pk).update(being_sent_since=now)
    return email


@sensitive_variables()
def _try(email, transport, clock) -> bool:
    """Send this one, and write what came of it. True if it was sent."""
    never = False
    try:
        transport()(email)
        failed = ""
    except Undeliverable as error:
        failed, never = str(error) or _REFUSED, True
    except Exception as error:
        failed = f"It wasn't sent ({_kind_of(error)})."
    now = clock()
    # Only while it is still this sender's: it may have been held or removed meanwhile.
    mine = Email.objects.filter(pk=email.pk, being_sent_since=email.being_sent_since)
    tries = email.tries + 1
    if not failed:
        mine.update(sent_at=now, tries=tries, link="", trouble="", being_sent_since=None)
        return True
    log.warning("Email %s: %s", email.pk, failed)
    end = email.made_at + GIVE_UP_AFTER
    if never or now >= end:
        queue.give_up(mine, failed, now, tries=tries)
    else:
        later = now + LATER[min(tries, len(LATER)) - 1]
        useless = email.useless_after or end
        mine.update(
            tries=tries,
            trouble=failed,
            being_sent_since=None,
            next_try_at=min(later, end, useless),
        )
    return False


def _kind_of(error) -> str:
    """What went wrong, without the error's words: the code AWS gave, or the kind of error."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return code or type(error).__name__


def _transport():
    """What sends one Email, as BUNNY_MAIL says."""
    if settings.MAIL == "print":
        return _print
    return functools.partial(_send_by_ses, _client(settings.MAIL.removeprefix("ses:")))


def _client(region: str):
    """SES, signed in as the server itself. boto3 is slow to load, so not before it is used."""
    import boto3
    from botocore.config import Config

    config = Config(
        connect_timeout=SECONDS_TO_CONNECT,
        read_timeout=SECONDS_TO_ANSWER,
        # No second try: the queue tries again, and one here could send an email twice.
        retries={"total_max_attempts": 1},
    )
    return boto3.session.Session().client("sesv2", region_name=region, config=config)


@sensitive_variables()
def _text(email) -> str:
    return email.body.replace(queue.LINK, email.link) if email.link else email.body


@sensitive_variables()
def _from() -> str:
    """Who an email is from: the name in quotes, or encoded if it isn't plain letters."""
    name = ops.get("email-name") or ops.get("site-name")
    if name.isascii():
        quoted = name.replace("\\", "\\\\").replace('"', '\\"')
        shown = f'"{quoted}"'
    else:
        # In words of at most 75 characters (RFC 2047), with a space between them and no line
        # break: an empty linesep leaves the space that would have begun each further line.
        shown = Header(name, "utf-8").encode(maxlinelen=75, linesep="")
    return f"{shown} <{ops.get('email-address')}>"


@sensitive_variables()
def as_sent(to: str) -> str:
    """The address as SES takes it: a domain that isn't plain ASCII in Punycode."""
    local, _, domain = to.rpartition("@")
    if domain.isascii():
        return to
    if _ALTERED.isdisjoint(domain):
        try:
            encoded = punycode(domain)
        except UnicodeError:
            encoded = ""  # such as a part that is too long once encoded
        # Wide punctuation comes out plain, and could name a second address.
        if _PLAIN_DOMAIN.fullmatch(encoded):
            return f"{local}@{encoded}"
    raise Undeliverable(_BAD_DOMAIN)


@sensitive_variables()
def _send_by_ses(client, email) -> None:
    to = as_sent(email.to)
    try:
        client.send_email(
            FromEmailAddress=_from(),
            Destination={"ToAddresses": [to]},
            Content={
                "Simple": {
                    "Subject": {"Data": email.subject, "Charset": "UTF-8"},
                    "Body": {"Text": {"Data": _text(email), "Charset": "UTF-8"}},
                }
            },
        )
    except Exception as error:
        # What SES says to a request it can't read, such as one with a malformed address,
        # the sender's or the recipient's. Its other refusals are about the account, and pass
        # once that is put right.
        if _kind_of(error) == "BadRequestException":
            raise Undeliverable from None
        raise


@sensitive_variables()
def _print(email) -> None:
    """For a developer's own computer (BUNNY_DEBUG), in place of sending."""
    print(f"From: {_from()}\nTo: {email.to}\nSubject: {email.subject}\n\n{_text(email)}\n")
