from django.contrib.auth import logout
from django.utils.cache import add_never_cache_headers

from people.sign_in import sign_in_stands


class SignInLimits:
    """Signs out, before the page sees it, a sign-in that is too old or has been ended.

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
