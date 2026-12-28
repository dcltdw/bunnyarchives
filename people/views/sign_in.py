"""Signing in and out."""

from django.contrib.auth import logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from people.sign_in import Locked, finish_sign_in, try_password

DON_T_MATCH = "That email and password don't match."
LOCKED = "Too many wrong tries. Wait 15 minutes, then try again."


@sensitive_variables()
@sensitive_post_parameters("email", "password")
@never_cache
def sign_in(request):
    next_address = _our_address(request, request.POST.get("next") or request.GET.get("next"))
    email, error = "", ""
    if request.method == "POST":
        email = request.POST.get("email", "")
        try:
            person = try_password(request, email, request.POST.get("password", ""))
        except Locked:
            error = LOCKED
        else:
            if person:
                finish_sign_in(request, person)
                return redirect(next_address or reverse("home"))
            error = DON_T_MATCH
    return render(
        request, "sign_in.html", {"email": email, "error": error, "next": next_address}
    )


def _our_address(request, address):
    """`address` if it is on this site, so no link can send someone elsewhere. Else ""."""
    ours = url_has_allowed_host_and_scheme(
        address, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return address if ours else ""


@require_POST
def sign_out(request):
    logout(request)
    return redirect("home")
