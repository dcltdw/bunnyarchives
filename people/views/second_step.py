"""The pages for the second step of signing in: entering a code, and setting up the app."""

from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.access import SignedIn, declare
from core.pages import page
from core.save import Refusal
from people.second_step import (
    CodeUsed,
    account_name,
    confirm_setup,
    enter_code,
    has_authenticator,
    setup_for,
)
from people.sign_in import Locked
from people.views.sign_in import LOCKED, our_address

WRONG_CODE = (
    "That code didn't work. A code works for only about a minute, so wait for your app to "
    "show a new one. If it keeps failing, check that your phone's clock is right."
)
# When setting up, the likeliest reason is an app that holds an entry for an earlier key. It
# names the account, so that nobody removes the working entry of another one.
WRONG_SET_UP_CODE = (
    "That code didn't work. Remove any earlier bunnyarchives entry for {account} from your "
    "app, scan the QR code on this page, and enter the code that the new entry shows. If it "
    "still fails, check that your phone's clock is right."
)
USED_CODE = (
    "That code has already been used. Wait for your app to show the next one, then enter that."
)

declare("person.enter_code", SignedIn(), "enter a code from your authenticator app")
declare("person.set_up_authenticator", SignedIn(), "set up your authenticator app")


def _asked_for(request) -> str:
    """Where to go once the code is entered, if it is on this site. Else ""."""
    return our_address(request, request.POST.get("next") or request.GET.get("next"))


def _to(name, next_address):
    """The other code page, still remembering where to go afterwards."""
    return redirect_to_login(next_address, name) if next_address else redirect(name)


@sensitive_variables()
@sensitive_post_parameters("code")
@never_cache
@page("person.enter_code", during_setup=True)
def enter(request):
    next_address = _asked_for(request)
    if not request.code_due:  # none is needed, or it has been entered
        return redirect(next_address or "home")
    if not has_authenticator(request.user.pk):
        return _to("set_up_code", next_address)
    error = ""
    if request.method == "POST":
        try:
            if enter_code(request, request.POST.get("code", "")):
                return redirect(next_address or "home")
            error = WRONG_CODE
        except CodeUsed:
            error = USED_CODE
        except Locked:
            error = LOCKED
    return render(request, "enter_code.html", {"error": error, "next": next_address})


@sensitive_variables()
@sensitive_post_parameters("code")
@never_cache
@page("person.set_up_authenticator", during_setup=True)
def set_up(request):
    next_address = _asked_for(request)
    if not request.code_due:
        return redirect(next_address or "home")
    error = ""
    try:
        if request.method == "POST":
            try:
                if confirm_setup(request, request.POST.get("code", "")):
                    return redirect(next_address or "home")
                error = WRONG_SET_UP_CODE.format(account=account_name(request.user))
            except CodeUsed:
                error = USED_CODE
            except Locked:
                error = LOCKED
        setup = setup_for(request)
    except Refusal:  # there is an app already, or they have been signed out
        return _to("enter_code", next_address)
    context = {
        "setup": setup,
        "account": account_name(request.user),
        "groups": [setup.secret[start : start + 4] for start in range(0, len(setup.secret), 4)],
        "error": error,
        "next": next_address,
    }
    return render(request, "set_up_code.html", context)
