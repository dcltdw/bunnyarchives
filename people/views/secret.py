"""What the pages share whose address holds a secret sent by email (people/links.py)."""

from functools import wraps

from django.shortcuts import render
from django.views.decorators.cache import never_cache


def takes_a_secret(view):
    """For such a page: it is not stored, and from it the browser says no more than which site
    it was on. It goes outside `public_page`.

    "no-referrer" would say less still, but a browser then sends "Origin: null" with the page's
    form, which is refused as coming from another site.
    """

    @wraps(view)  # which also copies the page's mark
    def answering(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = "strict-origin"
        return response

    return never_cache(answering)


def no_good(request):
    """The one answer to a link that is used, out of date or made up."""
    return render(request, "link_no_good.html", status=404)
