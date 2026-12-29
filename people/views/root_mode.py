"""The pages for switching root mode on and off."""

from django.contrib.auth import update_session_auth_hash
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.access import HoldsRoot, SignedIn, declare
from core.pages import page
from people import root_mode
from people.sign_in import Busy, Locked, try_password
from people.views.password import NOT_CURRENT
from people.views.sign_in import LOCKED

declare("person.enter_root_mode", HoldsRoot(), "switch to root mode")
declare("person.leave_root_mode", SignedIn(), "leave root mode")


@sensitive_variables()
@sensitive_post_parameters("password")
@never_cache
@page("person.enter_root_mode")
def enter(request):
    if request.viewer.root_mode:
        return redirect("home")
    error, status = "", 200
    if request.method == "POST":
        try:
            # A wrong password counts towards the lock, as at sign-in.
            person = try_password(request, request.user.email, request.POST.get("password", ""))
        except Locked:
            error = LOCKED
        except Busy as busy:
            error, status = str(busy), 503
        else:
            if person is not None and person.pk == request.user.pk:
                # A new session key, so a copy of the old one isn't in root mode. And
                # checking the password may have made its hash again, which would
                # otherwise end this sign-in.
                update_session_auth_hash(request, person)
                root_mode.start(request)
                return redirect("home")
            error = NOT_CURRENT
    return render(request, "root_mode.html", {"error": error}, status=status)


@page("person.leave_root_mode")
def leave(request):
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method == "POST" and root_mode.end(request):
        # So a page still loading with the old key can't save the mark back.
        request.session.cycle_key()
    return redirect("home")
