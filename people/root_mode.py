"""Root mode: how a sign-in gets into it, and every way it comes out (§15).

A root holder switches it on by giving their password again (people/views/root_mode.py), and
it belongs to that one sign-in, whose session keeps a mark of it. Every request checks the
mark and sets `request.root_mode`, which core/middleware.py goes by. It ends:

- when they leave it, sign out, or sign in again;
- when the sign-in ends in any other way;
- after an hour without activity;
- when they lose root, even if they have it back before their next page.

Each start and end is written to the root log. An end is written when it is noticed, at the
next request or at sign-out: nothing runs on a timer.
"""

import datetime
import uuid
from dataclasses import replace

from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver
from django.utils import timezone

from core.grants import root_standing
from core.root_log import end_root_request, note_root
from core.save import Actor

IDLE_LIMIT = datetime.timedelta(hours=1)
# A request with this header set to "1", such as from a page refreshing itself, isn't
# activity, so it doesn't keep root mode going.
BACKGROUND = "X-Bunny-Background"
_MARK = "root_mode"  # in the session, while it is on


def _now() -> float:
    return timezone.now().timestamp()


def session_mark(request) -> dict | None:
    """What the session says of root mode. Read it before request.user: see check."""
    return request.session.get(_MARK)


def start(request) -> None:
    """Put the signed-in person's sign-in in root mode. Their password has just passed."""
    person = request.user
    # Written first, so there is no root mode that the log doesn't say started.
    note_root(Actor(person.pk, root_mode=True), "entered")
    request.session[_MARK] = {
        "person": str(person.pk),
        "standing": sorted(root_standing(person.pk)),
        "active_at": _now(),
    }


def check(request, mark: dict | None, *, signed_in: bool) -> bool:
    """Whether this request is in root mode. If the sign-in was and no longer is, it is ended.

    `mark` is what session_mark gave before anything looked at who is signed in, as doing that can
    empty the session. `signed_in` is whether the sign-in stands and has entered a code.
    """
    if mark is None:
        return False
    if not (signed_in and _still_holds(request, mark)):
        end(request, mark)
        return False
    if request.headers.get(BACKGROUND) != "1":
        request.session[_MARK] = {**mark, "active_at": _now()}
    return True


def _still_holds(request, mark) -> bool:
    return (
        mark["person"] == str(request.user.pk)
        and _now() - mark["active_at"] < IDLE_LIMIT.total_seconds()
        and not root_standing(request.user.pk).isdisjoint(mark["standing"])
    )


def end(request, mark: dict | None = None) -> bool:
    """End root mode, if this sign-in is in it, and write that it ended. False if it wasn't.

    `mark` is for when the session may have been emptied already: see check.
    """
    mark = request.session.pop(_MARK, None) or mark
    if mark is None:
        return False
    # Nothing done in the rest of this request is root.
    request.root_mode = False
    end_root_request()
    if viewer := getattr(request, "viewer", None):
        request.viewer = replace(viewer, root_mode=False)
    note_root(Actor(uuid.UUID(mark["person"]), root_mode=True), "left")
    return True


@receiver(user_logged_out)
def _signed_out(sender, request, **kwargs):
    """Django sends this before it empties the session, however someone is signed out."""
    if request is not None:
        end(request)
