"""Pages that exist only for the tests of core.pages. Only those tests use this as the URLconf.

It has the site's own pages too, which what these show links to.
"""

from functools import wraps

from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import cache_page

from bunnyarchives.urls import urlpatterns as ours
from core.access import NeedsTags, declare
from core.pages import Forbidden, page, require
from core.save import Actor, Create, save
from core.tests.models import Note

declare("test_page.use", NeedsTags("CheckIn"), "use the test page")

ran = []  # the names of the views that have done something

SECRET = "what nobody should be sent"


def unmarked(request):
    ran.append("unmarked")
    return HttpResponse(SECRET)


@page("test_page.use")
def tagged(request):
    if request.method == "POST":
        ran.append("tagged")
    return render(request, "base.html")


@page(per_record=True)
def never_asks(request):
    return HttpResponse(SECRET)


@page(per_record=True)
def never_asks_and_says_busy(request):
    return HttpResponse(SECRET, status=503)


@page(per_record=True)
def carries_on(request):
    try:
        require(request, "test_page.use")
    except Forbidden:
        pass
    return HttpResponse(SECRET)


@page(per_record=True)
def not_found(request):
    raise Http404


@page(per_record=True)
def breaks(request):
    raise RuntimeError("the page broke")


def answers_itself(view):
    """A decorator that doesn't call the view, as cache_page doesn't once it has an answer."""

    @wraps(view)
    def instead(request, *args, **kwargs):
        return HttpResponse(SECRET)

    return instead


@answers_itself
@page("test_page.use")
def answered_outside(request):
    raise AssertionError("never called")


@answers_itself
@page(per_record=True)
def answered_outside_per_record(request):
    raise AssertionError("never called")


@cache_page(60)
@page("test_page.use")
def cached(request):
    return HttpResponse(SECRET)


@page("test_page.use")
def builds_its_own_actor(request):
    """A page that forgot to save with request.viewer.actor()."""
    save(Create(Note(title="made by a page")), by=Actor(request.viewer.person_id))
    return HttpResponse()


# What Django answers with a status of its own, raised before asking.
EARLY = {
    "bad-request": BadRequest,
    "denied": PermissionDenied,
    "suspicious": SuspiciousOperation,
}


@page(per_record=True)
def raises_early(request, which):
    raise EARLY[which]


@page(per_record=True)
def raises_after_asking(request):
    require(request, "test_page.use")
    raise BadRequest


urlpatterns = [
    *ours,
    path("test/answered-outside/", answered_outside, name="answered_outside"),
    path("test/answered-outside-per-record/", answered_outside_per_record, name="outside_record"),
    path("test/cached/", cached, name="cached"),
    path("test/early/<which>/", raises_early, name="raises_early"),
    path("test/after-asking/", raises_after_asking, name="raises_after_asking"),
    path("test/unmarked/", unmarked, name="unmarked"),
    path("test/tagged/", tagged, name="tagged"),
    path("test/never-asks/", never_asks, name="never_asks"),
    path("test/own-actor/", builds_its_own_actor, name="own_actor"),
    path("test/busy/", never_asks_and_says_busy, name="busy"),
    path("test/carries-on/", carries_on, name="carries_on"),
    path("test/not-found/", not_found, name="not_found"),
    path("test/breaks/", breaks, name="breaks"),
]
