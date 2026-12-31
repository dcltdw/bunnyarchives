"""While the site is closed after a restore, only root mode gets past signing in.

It is one rule for every page, by name, so that a page added later is closed too. It runs
after people.middleware.SignInLimits, which says whether this is root mode, and before
first_run's lock, so that a restored database can't open the setup pages.
"""

from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

from operations import closed

# What it takes to sign in and go into root mode, and to see that the site is running. Adding
# one is a decision, so it is written down in the tests as well.
_SIGNING_IN = {
    "sign_in",
    "sign_out",
    "enter_code",
    "set_up_code",
    "root_mode",
    "leave_root_mode",
    "up",
}


class ClosedAfterRestore:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not closed.is_closed():
            return None
        request.site_closed = True  # for the banner that root mode is shown
        page = request.resolver_match.view_name
        if request.viewer.root_mode or page in _SIGNING_IN:
            return None
        # Someone with a temporary password has to choose their own before anything else.
        if page == "change_password" and request.user.is_authenticated:
            if request.user.must_change_password:
                return None
        # Not 503, which Django would report as a fault each time. And never stored.
        response = render(request, "closed.html", status=403)
        add_never_cache_headers(response)
        return response
