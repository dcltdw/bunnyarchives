"""Counting wrong tries, for the lock on signing in.

Five in 15 minutes for one account from one internet address stop further tries. Both are
counted together, so a stranger can't lock someone out from somewhere else. The account is
counted by its email, known to us or not, so the lock doesn't say who has an account.

Each function takes the email as it was typed and the address as the server has it.
"""

import datetime
import ipaddress

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from people.models import FailedSignIn, tidy_email

LIMIT = 5
WINDOW = datetime.timedelta(minutes=15)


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


def is_locked(email: str, ip: str) -> bool:
    since = timezone.now() - WINDOW
    return FailedSignIn.objects.filter(**_counted_as(email, ip), at__gt=since).count() >= LIMIT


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


def clear(email: str, ip: str) -> None:
    """Forget the wrong tries: for when a sign-in is complete."""
    FailedSignIn.objects.filter(**_counted_as(email, ip)).delete()
