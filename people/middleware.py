from django.contrib.auth import logout

from people.sign_in import sign_in_stands


class SignInLimits:
    """Signs out, before the page sees it, a sign-in that is too old or has been ended."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not sign_in_stands(request):
            logout(request)
        return self.get_response(request)
