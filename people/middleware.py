from django.contrib.auth import logout
from django.shortcuts import redirect
from django.utils.cache import add_never_cache_headers

from people.sign_in import sign_in_stands

# All that someone with a temporary password can reach until they have chosen their own.
_OPEN_WITH_A_TEMPORARY_PASSWORD = {"change_password", "sign_out"}


class SignInLimits:
    """Signs out, before the page sees it, a sign-in that is too old or has been ended.

    It sends someone with a temporary password to change it, whatever page they asked for.

    It also tells the browser not to store what a signed-in person is sent. Our own files are
    sent before the request gets this far.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        signed_in = request.user.is_authenticated
        if signed_in and not sign_in_stands(request):
            logout(request)
        response = self.get_response(request)
        # Before or after: this may be the page that signed them in or out.
        if signed_in or request.user.is_authenticated:
            add_never_cache_headers(response)
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated or not user.must_change_password:
            return None
        if request.resolver_match.view_name in _OPEN_WITH_A_TEMPORARY_PASSWORD:
            return None
        return redirect("change_password")
