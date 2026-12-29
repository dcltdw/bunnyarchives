from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect
from django.utils.cache import add_never_cache_headers

from people import root_mode
from people.second_step import code_is_due
from people.sign_in import code_entered, sign_in_stands

# All that someone with a temporary password can reach until they have chosen their own.
_OPEN_WITH_A_TEMPORARY_PASSWORD = {"change_password", "sign_out"}
# All that someone who has yet to enter a code can reach. Not changing the password, or
# knowing it would be enough to change it.
_OPEN_WHILE_A_CODE_IS_DUE = {"enter_code", "set_up_code", "sign_out"}


class SignInLimits:
    """Signs out, before the page sees it, a sign-in that is too old or has been ended.

    It sends someone with a temporary password to change it, whatever page they asked for,
    and after that someone who has yet to enter a code to enter one. It tells core whether
    this sign-in has entered one, by `request.entered_code`, and whether it is in root mode,
    by `request.root_mode` (see people/root_mode.py).

    It also tells the browser not to store what a signed-in person is sent. Our own files are
    sent before the request gets this far.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Read before anything looks at request.user: that empties the session of a sign-in
        # whose password has changed, and the end of its root mode still has to be written.
        root_mark = root_mode.session_mark(request)
        signed_in = request.user.is_authenticated
        stands = signed_in and sign_in_stands(request)
        request.root_mode = root_mode.check(
            request, root_mark, signed_in=stands and code_entered(request)
        )
        if signed_in and not stands:
            logout(request)
        request.entered_code = code_entered(request)
        request.code_due = False  # worked out below, once core has looked up the tags
        response = self.get_response(request)
        # Before or after: this may be the page that signed them in or out.
        if signed_in or request.user.is_authenticated:
            add_never_cache_headers(response)
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated:
            return None
        page = request.resolver_match.view_name
        if user.must_change_password:
            if page in _OPEN_WITH_A_TEMPORARY_PASSWORD:
                return None
            return redirect("change_password")
        request.code_due = code_is_due(request)
        if not request.code_due or page in _OPEN_WHILE_A_CODE_IS_DUE:
            return None
        if request.method in ("GET", "HEAD"):  # to be brought back afterwards
            return redirect_to_login(request.get_full_path(), "enter_code")
        return redirect("enter_code")
