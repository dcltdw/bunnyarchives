"""While the site is locked, only the pages marked for setup are open (see core.pages).

It goes by the mark on the view, before the view runs, so a page that says nothing is closed.
It comes before core.middleware.Permissions, which still asks who may see the pages that are
open.
"""

from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

from core.pages import mark_of
from first_run.setup import is_locked


class BootstrapLock:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        mark = mark_of(view_func)
        if (mark is not None and mark.during_setup) or not is_locked():
            return None
        # Not 503, which Django would report as a fault each time. And never stored, or a
        # browser could go on showing it once the site is open.
        response = render(request, "not_open_yet.html", status=403)
        add_never_cache_headers(response)
        return response
