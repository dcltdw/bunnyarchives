"""Signing in and out.

An account whose address is still to be confirmed (people/confirming.py) isn't signed in. Only
whoever gives its password is told so, and may have the link sent again.
"""

from django.contrib.auth import logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from core.pages import public_page
from mail import sending
from people import asking, confirming, links
from people.models import MAX_EMAIL_LENGTH
from people.sign_in import Busy, Locked, finish_sign_in, try_password, visitor
from people.sign_up import sign_up_is_open

NO_MATCH = "That email and password don't match."
LOCKED = "Too many wrong tries. Wait 15 minutes, then try again."
TOO_MANY = "Too many tries have come from here. Wait an hour, then try again."
NO_MORE = (
    "No more links can be sent to this address for now. Look for the last one, or try again "
    "in an hour."
)


@sensitive_variables()
@sensitive_post_parameters("email", "password")
@never_cache
@public_page("it is where you sign in", during_setup=True)
def sign_in(request):
    next_address = our_address(request, request.POST.get("next") or request.GET.get("next"))
    email, error, status = "", "", 200
    if request.method == "POST":
        email = request.POST.get("email", "")
        try:
            person = try_password(request, email, request.POST.get("password", ""))
        except Locked:
            error = LOCKED
        except Busy as busy:
            error, status = str(busy), 503
        else:
            if person and person.email_unconfirmed:
                return _confirm_first(request, person)
            if person:
                finish_sign_in(request, person)
                return redirect(next_address or reverse("home"))
            error = NO_MATCH
    if len(email) > MAX_EMAIL_LENGTH:
        email = ""  # not sent back
    context = {
        "email": email,
        "error": error,
        "next": next_address,
        "sign_up_open": sign_up_is_open(),
    }
    return render(request, "sign_in.html", context, status=status)


def _confirm_first(request, person):
    """For whoever has just given the password of an account whose address isn't confirmed."""
    context = {"email": person.email, "set_up": sending.can_send()}
    if "send_link" in request.POST and context["set_up"]:
        match asking.may_ask(person.email, visitor(request), links.CONFIRM):
            case asking.Answer.TOO_MANY_HERE:
                context["error"] = TOO_MANY
            case asking.Answer.QUIETLY_NO:
                # Said, unlike elsewhere: only someone with the password is here.
                context["error"] = NO_MORE
            case asking.Answer.YES:
                context["sent"] = confirming.send_again(person)
    return render(request, "sign_in_unconfirmed.html", context)


def our_address(request, address):
    """`address` if it is on this site, so no link can send someone elsewhere. Else ""."""
    ours = url_has_allowed_host_and_scheme(
        address, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return address if ours else ""


@public_page("signing out is always allowed", during_setup=True)
@require_POST
def sign_out(request):
    logout(request)
    return redirect("home")
