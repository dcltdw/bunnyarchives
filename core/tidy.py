"""What `manage.py tidy` clears away: old change log lines, and what other apps give it.

The root log is never touched: the database won't let it be.

Change log lines go in two ways:

* Past the retention period (P13), every line, the always-logged ones too.
* Written while audit logging was off (P12), if `may_clear` says so. Lines written while it
  was on stay for the whole period.

Nothing but the log goes: each part's version is kept apart (core.models.PartVersion), so
stale and late edits are still known. core.grants.tags_at reads the log, and stays right for
any moment within the retention period, as the lines it goes by are always logged.

What is cleared can't be got back, and a line's times are only what a clock said. So age is
not taken from them alone. The lines' numbers (`seq`) give the order they were truly written
in, which no clock can alter, and a line goes by age only if

* it and every line written before it got here longer ago than the period: a line written
  while the clock was behind, after one that is still in the period, stays;
* the time it says it was made is as old;
* it didn't get here before bunnyarchives was begun: such a time comes from a wrong clock, as
  on a machine that starts at 1970, so how old the line is isn't known.

And nothing at all goes by age while the clock looks wrong: when every line is past the
period, or the last one written is dated more than a day after now. Leaving a run out loses
nothing.

This is only a partial guard. A clock that is far ahead when tidy runs gets past it if
anything has been written by that clock. And with audit logging off, the lines that would show
that a later one was misdated may already have gone.

A batch at a time, each in a transaction of its own, so others can write in between.
"""

import datetime
import time
from collections.abc import Callable

from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Max, QuerySet
from django.utils import timezone

from core import policies
from core.models import Change
from core.records import writing

_BATCH = 500  # lines deleted in one transaction
# Between batches. Without it the next one takes the write lock again before anyone who is
# waiting for it has looked.
_PAUSE = 0.05  # seconds

# bunnyarchives wasn't running before this.
_BEGUN = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
# How far after now the last line may be dated before the clock is taken to be behind.
_SLACK = datetime.timedelta(days=1)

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


def _past_period(now: datetime.datetime, years) -> tuple[QuerySet | None, str]:
    """The lines that may go for their age, or None and, if the clock is why, what to say."""
    cutoff = _cutoff(now, years)
    last = Change.objects.order_by("-seq").first()
    if cutoff is None or last is None:
        return None, ""
    clock = f"{now.astimezone(datetime.UTC):%Y-%m-%d %H:%M} UTC"
    if last.received_at > now + _SLACK:
        return None, (
            "Nothing was cleared for age: the last change log line is dated after the time on "
            f"this machine's clock, {clock}. Check the clock."
        )
    recent = Change.objects.filter(received_at__gte=cutoff).order_by("seq")
    first = recent.values_list("seq", flat=True).first()
    if first is None:
        return None, (
            "Nothing was cleared for age: even the newest change log line is older than the "
            "retention period. Either nothing has been changed here for that long, or this "
            f"machine's clock is ahead. It says {clock}."
        )
    due = Change.objects.filter(seq__lt=first, made_at__lt=cutoff, received_at__gte=_BEGUN)
    return due, ""


def _delete(seqs: list[int]) -> None:
    if seqs:
        # Around this statement and nothing else: it opens every guarded table.
        with writing():
            Change.objects.filter(seq__in=seqs).delete()


def _clear_old(now: datetime.datetime, say: Callable[[str], None]) -> int:
    """The lines past the retention period."""
    total, after, found = 0, 0, None
    while True:
        # Takes the write lock as it starts, so the policy can't change during a batch.
        with transaction.atomic():
            years = policies.get("audit-retention")
            # Looked for once, and again if the policy has changed: what is appended
            # meanwhile can't change which earlier lines are due.
            if found is None or found[0] != years:
                due, why = _past_period(now, years)
                found = (years, due)
                if why:
                    say(why)
            if (due := found[1]) is None:
                return total
            seqs = list(due.filter(seq__gt=after).values_list("seq", flat=True)[:_BATCH])
            _delete(seqs)
        total += len(seqs)
        if len(seqs) < _BATCH:
            return total
        after = seqs[-1]
        time.sleep(_PAUSE)


def _clear_unlogged() -> int:
    """The lines written while audit logging was off that needn't be kept."""
    # Those there are now: not chasing what is written while this runs.
    last = Change.objects.aggregate(Max("seq"))["seq__max"] or 0
    total, after = 0, 0
    while True:
        with transaction.atomic():
            unlogged = Change.objects.filter(
                while_logging_off=True, seq__gt=after, seq__lte=last
            )
            lines = list(unlogged[:_BATCH])
            seqs = [line.seq for line in lines if may_clear(line)]
            _delete(seqs)
        total += len(seqs)
        if len(lines) < _BATCH:
            return total
        after = lines[-1].seq
        time.sleep(_PAUSE)


def _clear_sessions(now: datetime.datetime) -> int:
    """Sessions that have run out, which can't be signed in with any more."""
    return Session.objects.filter(expire_date__lt=now).delete()[0]


add_job("Expired sign-ins", _clear_sessions)


def run(
    now: datetime.datetime | None = None, say: Callable[[str], None] | None = None
) -> list[tuple[str, int]]:
    """Clear away what is due. Returns what, and how many of each.

    `say` is told, in words for whoever runs it, if the clock looks wrong.
    """
    now = now or timezone.now()
    # By age first: the other way takes lines that show what the time was.
    old = _clear_old(now, say or (lambda message: None))
    done = [("Change log lines", old + _clear_unlogged())]
    for what, job in _jobs.items():
        with transaction.atomic():
            done.append((what, job(now)))
    return done
