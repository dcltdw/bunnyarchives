"""Counting wrong tries, for the lock on signing in.

Five in 15 minutes for one account from one internet address stop further tries. Both are
counted together, so a stranger can't lock someone out from somewhere else. The account is
counted by its email, known to us or not, so the lock doesn't say who has an account.

Wrong authenticator codes count towards those five too, and also towards ten in 15 minutes
for the account from all addresses together. Only someone who has the password gets as far
as a code, so a stranger can't use up the ten.

A try dated more than a minute ahead of the clock counts for nothing: usually the clock was
wrong when it was made, and without this it would keep its lock until that date. It may instead
be the clock that is wrong now, behind. Then recent locks are freed, and `tidy` may clear their
tries for good. That is accepted.

Each function takes the email as it was typed and the address as the server has it.
"""

import datetime
import ipaddress

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.crypto import salted_hmac

from people.models import FailedSignIn, tidy_email

LIMIT = 5
CODE_LIMIT = 10  # wrong codes for one account, whatever the address
WINDOW = datetime.timedelta(minutes=15)
AHEAD = datetime.timedelta(minutes=1)  # less than this is a small correction of the clock


def _address(text: str) -> str:
    """What is counted as one internet address."""
    try:
        address = ipaddress.ip_address(text.split("%")[0])  # without a link-local zone
    except ValueError:
        return text[:50]
    if address.version == 4:
        return str(address)
    if address.ipv4_mapped:  # an IPv4 visitor, so not to be lumped in with all the others
        return str(address.ipv4_mapped)
    # One visitor usually has a whole /64 of IPv6 addresses to pick from.
    return str(ipaddress.ip_network((address, 64), strict=False))


def _counted_as(email: str, ip: str) -> dict:
    hashed = salted_hmac("people.failures", tidy_email(email), algorithm="sha256")
    return {"email_hash": hashed.hexdigest(), "address": _address(ip)}


def _recent(**counted_as):
    """The tries that count towards a lock now."""
    now = timezone.now()
    return FailedSignIn.objects.filter(**counted_as, at__gt=now - WINDOW, at__lte=now + AHEAD)


def is_locked(email: str, ip: str) -> bool:
    return _recent(**_counted_as(email, ip)).count() >= LIMIT


def note(email: str, ip: str) -> FailedSignIn:
    """Count one wrong try."""
    return FailedSignIn.objects.create(**_counted_as(email, ip), at=timezone.now())


def count_try(email: str, ip: str) -> FailedSignIn | None:
    """Count a try that is about to be checked, or return None if there is a lock.

    Looking and counting are one step, so tries made at the same moment can't all get
    through. Pass what this returns to `withdraw` if the try turns out to be right. Call it
    outside any transaction, or the database stays locked for as long as that one lasts.
    """
    with transaction.atomic():  # takes the database's write lock as it starts
        if is_locked(email, ip):
            return None
        return note(email, ip)


def withdraw(counted: FailedSignIn) -> None:
    """Take back a try that was not wrong after all."""
    counted.delete()


def forget_old(now: datetime.datetime) -> int:
    """Clear the tries too old to count towards any lock, and those dated too far ahead.
    Returns how many.

    Their age is taken from the newest try where that is before `now`, so that a clock set
    ahead while this runs doesn't clear tries that a lock is still counting.

    Which are ahead is judged by the clock as it reads here, where that is later than `now`:
    tidy reads `now` once, then may spend minutes on the change log, and the tries made
    meanwhile are current ones.
    """
    newest = FailedSignIn.objects.aggregate(Max("at"))["at__max"]
    if newest is None:
        return 0
    old = Q(at__lte=min(now, newest) - WINDOW)
    ahead = Q(at__gt=max(now, timezone.now()) + AHEAD)
    return FailedSignIn.objects.filter(old | ahead).delete()[0]


def _codes_of(person_id) -> dict:
    """What an account's wrong codes are counted as, whatever the address.

    No address, and a hash made another way, so `clear` and `is_locked` pass these by.
    """
    hashed = salted_hmac("people.failures.codes", str(person_id), algorithm="sha256")
    return {"email_hash": hashed.hexdigest(), "address": ""}


def count_code_try(email: str, ip: str, person_id) -> list[FailedSignIn] | None:
    """As count_try, for an authenticator code: it counts in both ways, or neither.

    Pass each of what this returns to `withdraw` if the code turns out to be right.
    """
    account = _codes_of(person_id)
    with transaction.atomic():
        if _recent(**account).count() >= CODE_LIMIT:
            return None
        here = count_try(email, ip)
        if here is None:
            return None
        return [here, FailedSignIn.objects.create(**account, at=timezone.now())]


def clear(email: str, ip: str) -> None:
    """Forget the wrong tries: for when a sign-in is complete.

    The ten for codes are left to run out, or each sign-in of the account's owner would give
    someone who has their password ten more guesses.
    """
    FailedSignIn.objects.filter(**_counted_as(email, ip)).delete()


def clear_account(email: str, person_id) -> None:
    """Forget every wrong try for this account, from every address: for when its
    authenticator is reset.

    A wrong code and a wrong password are counted alike for an address, so both go.
    """
    counted = [_codes_of(person_id)["email_hash"]]
    if email:  # or this would be everything typed with no email
        counted.append(_counted_as(email, "")["email_hash"])
    FailedSignIn.objects.filter(email_hash__in=counted).delete()
