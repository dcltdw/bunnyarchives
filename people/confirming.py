"""Confirming an email address (§7a).

An account that staff make while the site can send email can't be signed in to until the link
sent to its address has been opened and its button pressed. Every account there was before, and
those made by the setup wizard or a command, count as confirmed, so a new site's first accounts
are never locked out. Someone who signs up has no account until their link is opened
(people/sign_up.py).

Opening the link confirms the address and does no more: it signs nobody in, and a temporary
password still has to be used and replaced.
"""

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from core import ops
from core.save import Actor, Update, save
from mail import queue, sending
from people import links
from people.models import Person, SecretLink

KIND = "confirm-address"

queue.add_kind(KIND, "Confirm an email address")


@sensitive_variables()
def send(person: Person) -> None:
    """Queue a link that confirms this account's address. Call it in a transaction."""
    link, secret = links.make(links.CONFIRM, email=person.email, person=person)
    site = ops.get("site-name")
    queue.put(
        KIND,
        person,
        f"Confirm your email address for {site}",
        # No name: if the address was typed wrongly, this goes to a stranger.
        f"An account was made for you on {site} with this email address, and you can sign in "
        "to it once the address is confirmed.\n\n"
        "To confirm it, open this link and press the button. The link works once, for 7 days:\n"
        f"{links.page_address('confirm_email')}\n\n"
        "Then sign in with the temporary password that the staff gave you.\n\n"
        "If you weren't expecting this, don't press the button: ignore this email, or tell "
        "the staff.\n",
        link=secret,
        useless_after=link.ends_at,
    )


def send_again(person: Person) -> bool:
    """Queue another link, if the account still needs one and the site can send it."""
    with transaction.atomic():
        stored = Person.objects.filter(pk=person.pk, email_unconfirmed=True).first()
        if stored is None or not sending.is_set_up():
            return False
        send(stored)
    return True


@sensitive_variables()
def find(secret: str) -> tuple[SecretLink, Person] | None:
    """The link with this secret, and the account it would confirm. None if it no longer
    would: used, out of date, or the account gone, confirmed or given another address.
    """
    link = links.find(links.CONFIRM, secret)
    if link is None:
        return None
    person = Person.objects.filter(
        pk=link.person_id, email=link.email, email_unconfirmed=True
    ).first()
    return (link, person) if person else None


@sensitive_variables()
def confirm(secret: str) -> bool:
    """Confirm the address that this link was sent to. False if the link doesn't work."""
    with transaction.atomic():  # so of two requests at once, one finds it used
        found = find(secret)
        if found is None or not links.use(found[0]):
            return False
        person = found[1]
        save(Update(person, {"email_unconfirmed": False}), by=Actor(person.pk))
        links.end(person, links.CONFIRM)  # the others sent to it have nothing left to do
    return True
