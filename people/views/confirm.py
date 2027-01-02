"""The page that a link to confirm an email address opens."""

from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.pages import public_page
from people import confirming
from people.forms import ConfirmForm
from people.sign_in import Busy, Locked
from people.views.secret import no_good
from people.views.sign_in import LOCKED

NOT_THAT = (
    "That isn't the temporary password for this account. If the staff have given you more "
    "than one, use the newest."
)


@sensitive_variables()
@sensitive_post_parameters("password")
@never_cache
# Open while the site is being set up, as an account made then has to be able to confirm.
@public_page("it takes a link sent by email", during_setup=True)
def confirm_email(request, secret):
    found = confirming.find(secret)
    if found is None:
        return no_good(request)
    context, status = {"email": found[1].email}, 200
    # Opening the link changes nothing: programs that scan email open every one.
    form = ConfirmForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            if not confirming.confirm(request, secret, form.cleaned_data["password"]):
                return no_good(request)
            context["confirmed"] = True
        except confirming.WrongPassword:
            form.add_error("password", NOT_THAT)
        except Locked:
            form.add_error(None, LOCKED)
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
    context["form"] = form
    return render(request, "confirm_email.html", context, status=status)
