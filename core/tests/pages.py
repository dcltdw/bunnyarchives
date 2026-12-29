"""Pages that exist only for the tests of core.pages. Only those tests use this as the URLconf.

It has the site's own pages too, which what these show links to.
"""

from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import path

from bunnyarchives.urls import urlpatterns as ours
from core.access import NeedsTags, declare
from core.pages import Forbidden, page, require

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


urlpatterns = [
    *ours,
    path("test/unmarked/", unmarked, name="unmarked"),
    path("test/tagged/", tagged, name="tagged"),
    path("test/never-asks/", never_asks, name="never_asks"),
    path("test/busy/", never_asks_and_says_busy, name="busy"),
    path("test/carries-on/", carries_on, name="carries_on"),
    path("test/not-found/", not_found, name="not_found"),
    path("test/breaks/", breaks, name="breaks"),
]
