"""The email that says an edit was refused (§12): a notice and a link, and no content.

It goes by what core.merge.save_or_keep writes, so one action refused sends one email,
however many parts of it were kept.
"""

from django.contrib.auth import get_user_model
from django.urls import reverse

from core import ops
from core.models import AwaitingMerge
from mail import queue, sending

KIND = "edit-refused"

queue.add_kind(KIND, "An edit wasn't saved")


def email_owners(changes) -> None:
    """For core.save.on_saved: email whoever has just had an edit kept for them."""
    kept = [
        change.record_id
        for change in changes
        if change.record_kind == "awaiting_merge" and change.op == "create"
    ]
    if not kept:
        return
    owners = AwaitingMerge.objects.filter(pk__in=kept).values_list("owner_id", flat=True)
    # Without the place for a secret, should the site's name have it: put would refuse, and
    # the edit would not be kept.
    site = ops.get("site-name").replace(queue.LINK, "")
    # Nothing of the record or of what was typed: who may see those is for the site to ask.
    for owner in get_user_model().objects.filter(pk__in=set(owners)):
        queue.put(
            KIND,
            owner,
            "Your edit wasn't saved",
            f"A change you made on {site} wasn't saved, because someone else "
            "had changed the same thing first. What you entered has been kept.\n\n"
            "Sign in to see it and to put it right:\n"
            f"{sending.address(reverse('awaiting_list'))}\n",
        )
