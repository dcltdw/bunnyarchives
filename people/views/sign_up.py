"""The sign-up page."""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.pages import public_page
from people.forms import SignUpForm
from people.hashing import Busy
from people.sign_up import Closed, sign_up_is_open
from people.sign_up import sign_up as make_account


@sensitive_variables()
@sensitive_post_parameters("name", "email", "password", "password_again")
@never_cache
@public_page("it is where you make an account, while sign-up is open")
def sign_up(request):
    if not sign_up_is_open():
        raise Http404
    form = SignUpForm(request.POST if request.method == "POST" else None)
    status = 200
    if form.is_valid():
        typed = form.cleaned_data
        try:
            make_account(typed["name"], typed["email"], typed["password"])
        except Closed:
            raise Http404 from None
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
        else:
            # The same page whether or not an account was made, and nobody is signed in.
            return render(request, "sign_up_done.html")
    return render(request, "sign_up.html", {"form": form}, status=status)
