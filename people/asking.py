"""Limits on asking for email: sign-ups, links sent again, and forgotten passwords (§7a).

Ten an hour from one internet address, of all kinds together, and three an hour of each kind
for one email address, which is counted the same whether it has an account or not. Each kind is
counted by itself so that someone who signs up with another's address can't use up the links
that confirm it or reset its password. Beyond the first limit the visitor is told to
wait. Beyond the second nothing is sent and, so that nobody can tell what others have asked
for, the page says what it always says.

Counted before the work is done, in its own transaction, so that requests made at the same
moment can't all get through. Nothing is kept longer than the hour, but for what the daily tidy
has yet to clear, and of neither address more than a keyed hash.
"""

from datetime import timedelta
from enum import Enum, auto

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from mail import sending
from people import failures
from people.models import MAX_EMAIL_LENGTH, Asked, tidy_email

HERE_LIMIT = 10  # from one internet address
EMAIL_LIMIT = 3  # of one kind, for one email address
WINDOW = timedelta(hours=1)


class Answer(Enum):
    YES = auto()
    TOO_MANY_HERE = auto()  # say so, and to wait
    QUIETLY_NO = auto()  # send nothing, and say what is always said


def may_ask(email: str, ip: str, purpose: str) -> Answer:
    """Whether an email may be sent for this address, asked from this internet address, and
    count it if so. The address is as it was typed, and `purpose` is the kind of link asked
    for (people.links). Call it outside any transaction, as failures.count_try is, and before
    any work that takes long.
    """
    with transaction.atomic():  # takes the database's write lock as it starts
        now = timezone.now()
        Asked.objects.filter(at__lte=now - WINDOW).delete()
        here = _counted_as("here", failures.address(ip))
        if _recent(here, now).count() >= HERE_LIMIT:
            return Answer.TOO_MANY_HERE
        Asked.objects.create(what=here, at=now)
        them = _for_email(email, purpose)
        if _recent(them, now).count() >= EMAIL_LIMIT:
            return Answer.QUIETLY_NO
        Asked.objects.create(what=them, at=now)
        return Answer.YES


def take_back(email: str, purpose: str) -> None:
    """Take back what may_ask has just counted for this email address, when nothing was sent
    after all, as a form with something wrong in it. It still counts for the internet address.
    """
    newest = Asked.objects.filter(what=_for_email(email, purpose)).order_by("-at").first()
    if newest:
        newest.delete()


def forget_old(now) -> int:
    """Delete counts too old to count towards anything. The daily tidy does this."""
    return Asked.objects.filter(at__lte=now - WINDOW).delete()[0]


def _recent(what: str, now):
    # One dated ahead, as after the clock was wrong, counts for nothing (see failures).
    return Asked.objects.filter(what=what, at__gt=now - WINDOW, at__lte=now + failures.AHEAD)


def _counted_as(kind: str, value: str) -> str:
    return salted_hmac(f"people.asking.{kind}", value, algorithm="sha256").hexdigest()


def _for_email(email: str, purpose: str) -> str:
    # An address longer than any account's isn't worth tidying, and matches nothing.
    address = tidy_email(email) if len(email) <= MAX_EMAIL_LENGTH else ""
    try:
        # With its domain as it is sent to, which look-alike letters come out the same as.
        address = sending.as_sent(address).lower()
    except sending.Undeliverable:
        pass  # nothing can be sent to it, however often it is asked for
    return _counted_as(f"email {purpose}", address)
