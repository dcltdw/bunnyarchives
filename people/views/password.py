"""The page for changing your password."""

from django.contrib.auth import HASH_SESSION_KEY, update_session_auth_hash
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.access import SignedIn, declare
from core.pages import page
from core.save import Refusal
from people.forms import ChangePasswordForm
from people.sessions import still_stored
from people.sign_in import Busy, Locked, set_password, try_password
from people.views.sign_in import LOCKED

NOT_CURRENT = "That is not your current password."
_CHANGED = "password_changed"  # in the session, until the page has said so

declare("person.change_own_password", SignedIn(), "change your own password")


@sensitive_variables()
@sensitive_post_parameters("current_password", "new_password", "new_password_again")
@never_cache
@page("person.change_own_password", during_setup=True)
def change_password(request):
    data = request.POST if request.method == "POST" else None
    form = ChangePasswordForm(data, person=request.user)
    status = 200
    if form.is_valid():
        typed = form.cleaned_data
        try:
            if _change(request, typed["current_password"], typed["new_password"]):
                request.session[_CHANGED] = True
                return redirect("change_password")  # so reloading doesn't send it again
            form.add_error("current_password", NOT_CURRENT)
        except Locked:
            form.add_error(None, LOCKED)
        except Refusal as refusal:
            form.add_error(None, str(refusal))
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
    changed = request.method == "GET" and request.session.pop(_CHANGED, False)
    context = {"form": form, "changed": changed}
    return render(request, "change_password.html", context, status=status)


@sensitive_variables()
def _change(request, current_password, new_password) -> bool:
    """Change the signed-in person's password. False if the current one is wrong.

    Raises Locked, Busy and Refusal.
    """
    # The person as the database has them now, not request.user. A wrong password counts
    # towards the lock, as at sign-in.
    person = try_password(request, request.user.email, current_password)
    if person is None:
        return False
    if person.password != request.user.password:
        # Checking it made the old hash again, which would end this sign-in even if nothing
        # else happens. Saved now, under the same cookie: Django doesn't save the session
        # when the answer is "busy".
        with still_stored(request.session) as stored:
            if stored:
                request.session[HASH_SESSION_KEY] = person.get_session_auth_hash()
                request.session.save()
    # Only if nobody has changed it since it was checked, such as by setting a temporary one.
    set_password(person, new_password, by=request.viewer.actor(), verified_hash=person.password)
    with still_stored(request.session) as stored:
        # Not one that was ended or moved on while the password was checked.
        if stored:
            update_session_auth_hash(request, person)  # the others end, and this one stays
    return True
