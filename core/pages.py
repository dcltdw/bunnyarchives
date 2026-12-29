"""Every page says who may see it, with `page` or `public_page`. core.middleware holds it to that.

While a new site is being set up (the Bootstrap Lock, first_run), every page is closed unless
it says during_setup=True, so a new page is closed without anyone having to remember.

One of the two goes on every view. Never use cache_page on any page, wherever it is put and
even on a public one: every page shows who is signed in, so a stored copy would show the next
visitor the first one's page.

A decorator outside `page` must not do anything that needs permission, as it acts before the
question is asked. If it answers without running the view, nothing has been asked and the page
is refused. So is a require_POST outside `page`, with 403 rather than 405. A missing CSRF
token and a temporary password are answered before any of this.
"""

from dataclasses import dataclass
from functools import wraps

from django.core.exceptions import PermissionDenied

from core.access import Decision, may


@dataclass(frozen=True)
class PageMark:
    """What a view said about who may see it."""

    action: str | None = None  # asked before the view runs
    why: str | None = None  # why it is open to everyone
    during_setup: bool = False  # open on a site whose setup isn't finished


class Forbidden(PermissionDenied):
    """`require` said no. Without our middleware, Django still answers it with a 403."""

    def __init__(self, decision):
        super().__init__(decision.action)
        self.decision = decision


def mark_of(view) -> PageMark | None:
    mark = getattr(view, "page_mark", None)
    return mark if isinstance(mark, PageMark) else None


def _mark(view, mark):
    if mark_of(view):
        raise ValueError(f"{view.__name__} has already said who may see it.")
    view.page_mark = mark


def page(action: str | None = None, *, per_record: bool = False, during_setup: bool = False):
    """Ask `action` before the view runs, or, with per_record=True, have the view ask.

    A per-record view calls `require` once it has the record, and before it changes anything.
    If it answers without having asked, the answer is thrown away and the page is refused, but
    whatever it wrote stays written.
    """
    if per_record:
        if action is not None:
            raise ValueError("page() takes an action or per_record=True, not both.")
    elif not isinstance(action, str) or not action:
        raise ValueError("page() needs the name of an action, or per_record=True.")

    def decorate(view):
        @wraps(view)  # which also copies what an inner decorator set on the view
        def asking(request, *args, **kwargs):
            if action:
                require(request, action)
            return view(request, *args, **kwargs)

        _mark(asking, PageMark(action=action, during_setup=during_setup))
        return asking

    return decorate


def public_page(why: str, *, during_setup: bool = False):
    """Open to everyone, signed in or not. `why` is shown at the foot of the page."""
    if not isinstance(why, str) or not why.strip():
        raise ValueError("public_page() needs to be told why the page is open to everyone.")

    def decorate(view):
        _mark(view, PageMark(why=why, during_setup=during_setup))
        return view

    return decorate


def require(request, action: str, record=None) -> Decision:
    """Refuse the page unless whoever asked for it may do `action`. The answer is noted."""
    decision = may(request.viewer, action, record)
    request.decisions.append(decision)
    if not decision.allowed:
        raise Forbidden(decision)
    return decision
