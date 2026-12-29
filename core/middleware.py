"""Holds every page to asking who may see it (see core.pages).

It is last in MIDDLEWARE: after whatever may sign someone out, so that `request.viewer` is
who is still signed in, and inside what protects every response, so that refusals get that too.
"""

import logging

from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

from core.access import Viewer
from core.grants import tags_of
from core.pages import Forbidden, mark_of

# Django's own logger for requests, whose errors are printed even with debugging off.
logger = logging.getLogger("django.request")


class Permissions:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.viewer = _viewer(request.user)
        request.decisions = []  # what `require` has been asked
        request.page_ran = False  # set by core.pages when a view that has to ask is run
        request.page_broke = False
        request.public_why = None
        response = self.get_response(request)
        if getattr(response, "is_refusal", False):
            return response
        if refused := next((each for each in request.decisions if not each.allowed), None):
            return _refuse(request, refused)  # the view caught Forbidden and carried on
        if request.page_ran and not request.decisions and not request.page_broke:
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
        return None

    def process_exception(self, request, exception):
        if isinstance(exception, Forbidden):
            return _refuse(request, exception.decision)
        # A page that broke stays an error. "Not found" is an answer like any other: given
        # before asking, it would tell whether a record exists.
        if not isinstance(exception, Http404):
            request.page_broke = True
        return None


def _viewer(user) -> Viewer:
    """Who is asking, with the tags they have now."""
    if not user.is_authenticated:
        return Viewer(None, frozenset(), frozenset())
    held = tags_of(user.pk)
    return Viewer(user.pk, held, held)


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
