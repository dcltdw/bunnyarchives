"""What `manage.py tidy` clears away: old change log lines, and what other apps give it.

The root log is never touched: the database won't let it be.

Change log lines go in two ways:

* Past the retention period (P13), every line, the always-logged ones too. A line is that old
  only if both the time it was made and the time it got here are.
* Written while audit logging was off (P12), if `may_clear` says so. Lines written while it
  was on stay for the whole period.

Nothing but the log goes: each part's version is kept apart (core.models.PartVersion), so
stale and late edits are still known. core.grants.tags_at reads the log, and stays right for
any moment within the retention period, as the lines it goes by are always logged.
"""

import datetime
from collections.abc import Callable

from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone

from core import policies
from core.models import Change
from core.records import writing

_BATCH = 500  # lines deleted by one statement

# What it clears -> how. Each takes the time now and returns how many went.
_jobs: dict[str, Callable[[datetime.datetime], int]] = {}


def may_clear(change: Change) -> bool:
    """Whether a line written while audit logging was off (P12) may be cleared.

    Any line may, unless it is of an action that is always logged (§15).

    The sync piece must also check here that the line has been synced: until then it is the
    only copy there is to send. Lines past the retention period go without asking here, so it
    has to think of those too.
    """
    return not change.always_logged


def add_job(what: str, job: Callable[[datetime.datetime], int]) -> None:
    """Have `run` clear something of another app's as well, as the program starts.

    `what` says what it is, for the command to print. core can't import that app, so it asks
    to be told. The job can't write records or the log.
    """
    # The same one again is fine: an app may be made ready more than once, as in tests.
    if _jobs.setdefault(what, job) is not job:
        raise ValueError(f"There is already another tidy job for {what}.")


def _cutoff(now: datetime.datetime, years) -> datetime.datetime | None:
    """Lines from before this are past the retention period. None: none ever is."""
    if years == policies.FOREVER or years >= now.year:
        return None
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # 29 February, in a year without one: keep the day more
        return now.replace(year=now.year - years, day=28)


def _clear_lines(now: datetime.datetime) -> int:
    # One transaction, which takes the write lock as it starts, so the policies gone by
    # can't be changed meanwhile.
    with transaction.atomic():
        seqs = set()
        cutoff = _cutoff(now, policies.get("audit-retention"))
        if cutoff is not None:
            old = Change.objects.filter(made_at__lt=cutoff, received_at__lt=cutoff)
            seqs.update(old.values_list("seq", flat=True))
        unlogged = Change.objects.filter(while_logging_off=True)
        seqs.update(line.seq for line in unlogged.iterator() if may_clear(line))
        ordered = sorted(seqs)
        for start in range(0, len(ordered), _BATCH):
            lines = Change.objects.filter(seq__in=ordered[start : start + _BATCH])
            # Around this statement and nothing else: it opens every guarded table.
            with writing():
                lines.delete()
        return len(ordered)


def _clear_sessions(now: datetime.datetime) -> int:
    """Sessions that have run out, which can't be signed in with any more."""
    return Session.objects.filter(expire_date__lt=now).delete()[0]


add_job("Expired sign-ins", _clear_sessions)


def run(now: datetime.datetime | None = None) -> list[tuple[str, int]]:
    """Clear away what is due. Returns what, and how many of each."""
    now = now or timezone.now()
    done = [("Change log lines", _clear_lines(now))]
    for what, job in _jobs.items():
        with transaction.atomic():
            done.append((what, job(now)))
    return done
