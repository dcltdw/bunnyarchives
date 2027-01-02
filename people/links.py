"""Links sent by email, which let whoever opens one do one thing, once (§7a, §15).

Each holds a secret of 32 random bytes. Only a keyed hash of it is stored, and the secret goes
nowhere but into the email, as the link that mail.queue keeps apart from the text: never into
a subject or a body, a log (see people/private_paths.py), the change log, or a page for staff.

A link stops working when it is used or ends, and when what it was sent about is gone or has
changed: its account deleted, details of it erased, or its address changed. That holds however
the change is made. A restore ends them all (operations' repeat_removals), or used and waiting
ones would come back to life.

Opening a link must change nothing, as programs that scan email open every one: the pages that
take a secret act only on a button's press.

No secret is put in a message here, and `sensitive_variables` keeps them out of error reports.
"""

import secrets
from datetime import timedelta

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from core.save import MAX_CLOCK_AHEAD, Delete, Purge, Update, after_save
from mail import queue, sending
from people.models import Person, SecretLink

CONFIRM, SIGN_UP, RESET = "confirm", "sign-up", "reset"
LASTS = {CONFIRM: timedelta(days=7), SIGN_UP: timedelta(days=1), RESET: timedelta(hours=1)}
KEPT_AFTER_IT_ENDS = timedelta(days=1)  # then tidy deletes it

_ADDRESS_CHANGED = "The account's address was changed, so this was not sent."


@sensitive_variables()
def _hashed(secret: str) -> str:
    return salted_hmac("people.links", secret, algorithm="sha256").hexdigest()


@sensitive_variables()
def make(
    purpose, *, email, person=None, name="", password_hash=""
) -> tuple[SecretLink, str]:
    """A new link, and its secret, which can't be had again.

    `email` is the tidied address it is to be sent to, and `person` the account it is about,
    if there is one. `name` and `password_hash` are for a sign-up.
    """
    secret = secrets.token_urlsafe(32)
    link = SecretLink.objects.create(
        purpose=purpose,
        secret_hash=_hashed(secret),
        person=person,
        email=email,
        ends_at=timezone.now() + LASTS[purpose],
        name=name,
        password_hash=password_hash,
    )
    return link, secret


def _working(purpose):
    """Links of this kind that still work."""
    now = timezone.now()
    return SecretLink.objects.filter(
        purpose=purpose,
        used_at=None,
        ends_at__gt=now,
        # One made while the clock was far ahead would otherwise last until that date.
        ends_at__lte=now + LASTS[purpose] + MAX_CLOCK_AHEAD,
    )


@sensitive_variables()
def find(purpose, secret) -> SecretLink | None:
    """The link with this secret. None if there is none, or it is used or out of date."""
    return _working(purpose).filter(secret_hash=_hashed(secret)).first()


def use(link) -> bool:
    """Use the link up. False if another request got there first, or it has just ended.

    Call it in the transaction that does what the link is for, so that the two happen together
    or not at all.
    """
    used = _working(link.purpose).filter(pk=link.pk)
    # Nothing that was typed at sign-up is kept once it is done with.
    return used.update(used_at=timezone.now(), name="", password_hash="") == 1


def end(person, purpose) -> None:
    """End this account's links of one kind, such as the others sent to confirm it."""
    SecretLink.objects.filter(person=person, purpose=purpose).delete()


def end_all() -> int:
    """End every link there is. Returns how many there were."""
    return SecretLink.objects.all().delete()[0]


def forget_old(now) -> int:
    """Delete those that ended a day ago or more. The daily tidy does this."""
    return SecretLink.objects.filter(ends_at__lte=now - KEPT_AFTER_IT_ENDS).delete()[0]


@sensitive_variables()
def page_address(view_name: str) -> str:
    """The full address of the page that takes a secret, for an email, with mail's mark where
    the secret goes.
    """
    return sending.address(reverse(view_name, args=["0"]).removesuffix("0/") + f"{queue.LINK}/")


def _gone_or_moved(ops) -> dict:
    """The accounts these would remove, erase details of, or give another address, each with
    its address, read before anything is written: erasing takes it from the account.
    """
    ids = {
        op.record.pk
        for op in ops
        if op.record.kind == "person"
        and (isinstance(op, (Delete, Purge)) or (isinstance(op, Update) and "email" in op.values))
    }
    if not ids:
        return {}
    removed = {op.record.pk for op in ops if isinstance(op, (Delete, Purge))}
    people = Person.all_objects.filter(pk__in=ids)
    return {pk: (email, pk in removed) for pk, email in people.values_list("pk", "email")}


@after_save("person", before=_gone_or_moved)
def _end_the_links(ops, by, stood):
    for person_id, (address, removed) in stood.items():
        now_at = Person.all_objects.values_list("email", flat=True).get(pk=person_id)
        if not removed and now_at == address:
            continue
        theirs = Q(person_id=person_id)
        if address:
            theirs |= Q(email=address)  # a sign-up link, which is about no account yet
        SecretLink.objects.filter(theirs).delete()
        # Mail drops what is waiting for an account that is removed. What waits for an address
        # that has been corrected would still go to it, and tell whoever has it.
        if not removed and address:
            waiting = queue.waiting().filter(person_id=person_id, to=address)
            queue.give_up(waiting, _ADDRESS_CHANGED, timezone.now())
