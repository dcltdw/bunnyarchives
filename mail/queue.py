"""The queue: every email waits here until it is sent (§15). mail.sending sends it.

`put` queues one in the caller's transaction, so it is queued with the change it is about or
not at all. What goes into a subject or a body is read by whoever holds EmailReader, so a
secret, such as a link that signs someone in, is given as `link`, never written into either:
it is kept apart, shown to nobody, and forgotten once the email is sent or given up.

An email is deleted 30 days after it was sent or given up. One still waiting is kept, until it
is past its use, if it has such a time. What is held about someone goes with them when they are
deleted or their details are erased.
"""

from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Q, QuerySet
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.save import Delete, Purge, after_save
from mail.models import Email

# Where the secret goes in a body; a body without one has no secret. Nobody's name, nor the
# site's, can have these control characters in it (core.names), so none can be taken for it.
LINK = "\x1flink\x1f"
KEEP = timedelta(days=30)
STUCK_AFTER = timedelta(minutes=10)  # then an email that a sender took is free again

_USELESS = "It was no use by the time it could be sent."

_kinds: dict[str, str] = {}


def add_kind(key: str, label: str) -> None:
    """Name a kind of email, as the program starts. `label` is what staff are shown."""
    # The same one again is fine: an app may be made ready more than once, as in tests.
    if _kinds.setdefault(key, label) != label:
        raise ValueError(f"There is already another kind of email called {key}.")


def kind_label(key: str) -> str:
    return _kinds.get(key, key)  # a kind that an update dropped still has its emails


def _is_address(text) -> bool:
    """One address and nothing else. Django's complaint quotes what it was given, so it is not
    let out, not even as the cause of another.
    """
    try:
        validate_email(text)
    except ValidationError:
        return False
    return True


@sensitive_variables()
def put(
    kind: str,
    to,  # a Person, or an address
    subject: str,
    body: str,
    *,
    link: str = "",
    useless_after: datetime | None = None,
) -> Email | None:
    """Queue an email. None if `to` is a person who is deleted or has no email address.

    An address is for someone who may have no account. An email about a removal is queued to
    the address, after the removal: what is queued for someone goes when they are removed.
    """
    # No message here quotes what was given.
    if kind not in _kinds:
        raise ValueError(f"There is no kind of email called {kind}.")
    if bool(link) != (LINK in body):
        raise ValueError("A secret and the body's place for it go together: one is missing.")
    person_id, as_text = None, isinstance(to, str)
    if not as_text:
        # As stored: the object in hand may be from before a change, or not yet up to date.
        stored = get_user_model().objects.filter(pk=to.pk).values_list("email", flat=True)
        person_id, to = to.pk, stored.first() or ""
    if not to:
        return None
    for text in (to, subject):
        # A line break would start another header, such as one naming more people.
        if text.splitlines() not in ([], [text]):
            raise ValueError("An email's address and subject can't have line breaks in them.")
    if as_text and not _is_address(to):
        raise ValueError("That isn't one email address.")
    now = timezone.now()
    return Email.objects.create(
        person_id=person_id,
        to=to,
        kind=kind,
        subject=subject,
        body=body,
        link=link,
        made_at=now,
        useless_after=useless_after,
        next_try_at=now,
    )


def waiting() -> QuerySet:
    """Those neither sent nor given up."""
    return Email.objects.filter(sent_at=None, given_up_at=None)


def give_up(emails: QuerySet, why: str, at: datetime, **also) -> int:
    """Stop trying to send these. `why` is shown to staff, so it holds nothing private."""
    return emails.update(
        given_up_at=at, trouble=why, link="", being_sent_since=None, **also
    )


def not_being_sent(now: datetime) -> QuerySet:
    """Those waiting that no sender has in hand. One taken long ago has been let go."""
    stuck = Q(being_sent_since__lte=now - STUCK_AFTER)
    return waiting().filter(Q(being_sent_since=None) | stuck)


def give_up_useless(now: datetime) -> int:
    """Give up those past their use, and so forget their secrets. The daily tidy does this too,
    as sending may be off for a long time.
    """
    return give_up(not_being_sent(now).filter(useless_after__lte=now), _USELESS, now)


def hold_all(why: str) -> int:
    """Give up everything that waits. Returns how many."""
    return give_up(waiting(), why, timezone.now())


def forget_old(now: datetime) -> int:
    """Delete those sent or given up 30 days ago or more. The daily tidy does this."""
    before = now - KEEP
    return Email.objects.filter(Q(sent_at__lte=before) | Q(given_up_at__lte=before)).delete()[0]


def _removed(ops) -> dict:
    """The ID and address of each person these would remove, read before anything is written:
    erasing takes the address from the account.
    """
    ids = {op.record.pk for op in ops if isinstance(op, (Delete, Purge))
           and op.record.kind == "person"}  # fmt: skip
    if not ids:
        return {}
    people = get_user_model().all_objects.filter(pk__in=ids)
    return dict(people.values_list("pk", "email"))


@after_save("person", before=_removed)
def _forget_the_removed(ops, by, stood):
    for person_id, address in stood.items():
        theirs = Q(person_id=person_id)
        if address:
            theirs |= Q(to__iexact=address)
        Email.objects.filter(theirs).delete()
