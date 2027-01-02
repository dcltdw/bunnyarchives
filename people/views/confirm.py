"""The page that a link to confirm an email address opens."""

from django.shortcuts import render
from django.views.decorators.debug import sensitive_variables

from core.pages import public_page
from people import confirming
from people.views.secret import no_good, takes_a_secret


@sensitive_variables()
@takes_a_secret
@public_page("it takes a link sent by email", during_setup=True)
def confirm_email(request, secret):
    found = confirming.find(secret)
    if found is None:
        return no_good(request)
    context = {"email": found[1].email}
    # Opening the link changes nothing: programs that scan email open every one.
    if request.method == "POST":
        if not confirming.confirm(secret):
            return no_good(request)
        context["confirmed"] = True
    return render(request, "confirm_email.html", context)
