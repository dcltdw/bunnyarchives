"""Holds every page to asking who may see it (see core.pages).

It is last in MIDDLEWARE: after whatever may sign someone out, so that `request.viewer` is
who is still signed in, and inside what protects every response, so that refusals get that too.

Some tags count only once a code from an authenticator app has been entered. Whatever checks
the codes says so by setting `request.entered_code` to True before this runs. Without that,
those tags don't count.

Root mode is the same: whatever switches it says so by setting `request.root_mode` to True,
and it is on only if a root tag counts too.

CampaignTime, before it, shows every page's times in the campaign's time zone.
"""

import logging

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404
from django.http.multipartparser import MultiPartParserError
from django.shortcuts import render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from core.access import Viewer
from core.grants import tags_of
from core.ops import campaign_zone
from core.pages import Forbidden, mark_of
from core.root_log import root_request
from core.tags import NEEDS_SECOND_STEP

# Django's own logger for requests, whose errors are printed even with debugging off.
logger = logging.getLogger("django.request")

# What Django answers with a status of its own, rather than as a fault in the program.
_ANSWERS = (Http404, PermissionDenied, BadRequest, SuspiciousOperation, MultiPartParserError)


class CampaignTime:
    """Times are stored in UTC, and shown in the campaign's time zone (server setting)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with timezone.override(campaign_zone()):
            return self.get_response(request)


class Permissions:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.viewer = _viewer(request)
        request.decisions = []  # what `require` has been asked
        request.must_ask = False
        request.page_broke = False
        request.public_why = None
        viewer = request.viewer
        with root_request(viewer.person_id if viewer.root_mode else None):
            response = self.get_response(request)
        if getattr(response, "is_refusal", False):
            return response
        if refused := next((each for each in request.decisions if not each.allowed), None):
            return _refuse(request, refused)  # the view caught Forbidden and carried on
        if request.must_ask and not request.decisions and not request.page_broke:
            logger.error(
                "The page %s never asked who may see it, so it was refused.",
                request.resolver_match.view_name,
            )
            return _forbidden(request)
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        mark = mark_of(view_func)
        if mark is None:
            logger.error(
                "The page %s doesn't say who may see it, so it was refused.",
                request.resolver_match.view_name,
            )
            return _forbidden(request)
        request.public_why = mark.why
        # Noted here, not when the view runs, as a decorator around it may answer without
        # running it. A CSRF failure or a temporary password is answered before this.
        request.must_ask = mark.why is None
        return None

    def process_exception(self, request, exception):
        if isinstance(exception, Forbidden):
            return _refuse(request, exception.decision)
        # A page that broke stays an error. "Not found", "bad request" and the like are
        # answers like any other: given before asking, they could tell whether a record exists.
        if not isinstance(exception, _ANSWERS):
            request.page_broke = True
        return None


def viewer_now(request) -> Viewer:
    """Who is asking, looked up afresh: for a page that has just changed who may do what."""
    return _viewer(request)


def _viewer(request) -> Viewer:
    """Who is asking, with the tags they have now."""
    user = request.user
    if not user.is_authenticated:
        return Viewer(None, frozenset(), frozenset())
    held = tags_of(user.pk)
    entered = getattr(request, "entered_code", False) is True
    active = held if entered else held - NEEDS_SECOND_STEP
    root_mode = getattr(request, "root_mode", False) is True and "root" in active
    return Viewer(user.pk, held, active, root_mode)


def _refuse(request, decision):
    """Someone signed out is sent to sign in, and brought back. Others are told why not."""
    if request.viewer.person_id is None:
        return _marked(redirect_to_login(request.get_full_path()))
    return _forbidden(request, decision)


def _forbidden(request, decision=None):
    """With no decision, the page itself was at fault."""
    context = {"decision": decision, "held": sorted(request.viewer.held)}
    return _marked(render(request, "forbidden.html", context, status=403))


def _marked(response):
    response.is_refusal = True
    add_never_cache_headers(response)
    return response
