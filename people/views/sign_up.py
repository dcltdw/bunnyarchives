"""The sign-up page, and the page that the link it sends opens."""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.pages import public_page
from people import asking, links
from people.forms import LinkPasswordForm, SignUpForm
from people.hashing import Busy
from people.sign_in import visitor
from people.sign_up import (
    Closed,
    Outcome,
    has_account,
    make_account,
    registration_is_on,
    sign_up_is_open,
)
from people.sign_up import sign_up as send_link
from people.views.secret import no_good
from people.views.sign_in import LOCKED, TOO_MANY

NOT_THAT = (
    "That isn't the password chosen when this link was asked for. If you signed up more than "
    "once, use the link in the newest email, or sign up again."
)


@sensitive_variables()
@sensitive_post_parameters("name", "email", "password", "password_again")
@never_cache
@public_page("it is where you make an account, while sign-up is open")
def sign_up(request):
    if not sign_up_is_open():
        raise Http404
    if request.method != "POST":
        return render(request, "sign_up.html", {"form": SignUpForm()})
    email = request.POST.get("email", "")
    # Counted before the password is checked, which is slow.
    answer = asking.may_ask(email, visitor(request), links.SIGN_UP)
    if answer is asking.Answer.TOO_MANY_HERE:
        # Not bound to what was sent, which would check it.
        form = SignUpForm(initial={"name": request.POST.get("name", ""), "email": email})
        return render(request, "sign_up.html", {"form": form, "error": TOO_MANY}, status=429)
    form = SignUpForm(request.POST)
    status = 200
    if form.is_valid():
        typed = form.cleaned_data
        send = answer is asking.Answer.YES
        try:
            send_link(typed["name"], typed["email"], typed["password"], send=send)
        except Closed:
            raise Http404 from None
        except Busy as busy:
            if send:  # or it would take back an earlier one, which was sent
                asking.take_back(email, links.SIGN_UP)
            form.add_error(None, str(busy))
            status = 503
        else:
            # The same page whatever was done, and nobody is signed in.
            return render(request, "sign_up_done.html")
    elif answer is asking.Answer.YES:
        asking.take_back(email, links.SIGN_UP)
    return render(request, "sign_up.html", {"form": form}, status=status)


@sensitive_variables()
@sensitive_post_parameters("password")
@never_cache
@public_page("it takes a link sent by email")
def sign_up_link(request, secret):
    link = links.find(links.SIGN_UP, secret)
    if link is None:
        return no_good(request)
    form = LinkPasswordForm(request.POST if request.method == "POST" else None)
    outcome, status = None, 200
    # Looked at before the button is shown: whoever has the link reads the address's email.
    if not registration_is_on():
        outcome = Outcome.CLOSED
    elif has_account(link.email):
        outcome = Outcome.KNOWN
    elif form.is_valid():
        try:
            outcome = make_account(link, form.cleaned_data["password"], visitor(request))
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
    if outcome is Outcome.NO_GOOD:
        return no_good(request)
    if outcome is Outcome.WRONG_PASSWORD:
        form.add_error("password", NOT_THAT)
    elif outcome is Outcome.LOCKED:
        form.add_error(None, LOCKED)
    context = {"form": form, "email": link.email}
    if outcome and outcome not in (Outcome.WRONG_PASSWORD, Outcome.LOCKED):
        context["outcome"] = outcome.name
    return render(request, "sign_up_link.html", context, status=status)
