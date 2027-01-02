"""Status: the lifecycle of written content, Draft → Working → Committed → Issued (§23).

A record that has one declares its field with `status_field`, as a Part(PartKind.STATE), so
the change made last wins. Which steps a kind of record may take is its own to say, and `move`
takes only those.
"""

from django.db import models, transaction

from core.save import Actor, Refusal, Saved, Update, save

DRAFT, WORKING, COMMITTED, ISSUED = "draft", "working", "committed", "issued"

STATUSES = {DRAFT: "Draft", WORKING: "Working", COMMITTED: "Committed", ISSUED: "Issued"}


def status_field() -> models.CharField:
    """A record's status. It starts as a Draft."""
    return models.CharField(max_length=9, choices=list(STATUSES.items()), default=DRAFT)


def move(record, to: str, by: Actor, *, allowed: dict[str, set[str]]) -> Saved:
    """Take `record` to the status `to`, if `allowed` has that step from where it is stored.

    `allowed` maps a status to those it may go to. A record that is there already is left as
    it is: two people pressing the same button is not a mistake. Raises Refusal for a step
    that isn't allowed, or if the record has been deleted.
    """
    # Takes the write lock as it starts, so what is read here still holds at the save.
    with transaction.atomic():
        stored = type(record).all_objects.get(pk=record.pk)
        if stored.deleted:
            raise Refusal("This has been deleted, so its status can't change.")
        if stored.status == to:
            record.status = to  # the caller's may be from before it got there
            return save(by=by)
        if to not in allowed.get(stored.status, ()):
            was, wanted = STATUSES[stored.status], STATUSES.get(to, to)
            raise Refusal(f"This can't go from {was} to {wanted}.")
        return save(Update(record, {"status": to}), by=by)
