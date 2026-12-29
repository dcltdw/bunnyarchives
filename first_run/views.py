"""The setup wizard: the code, then a page for each thing a new site needs (§15).

Nobody need be signed in: the code from the server is what lets a browser in, and what the
wizard saves is in the program's own name. So every page after the code's is made with
`_wizard_page`, and everything one writes is written through first_run.setup, which asks again
who is writing with the database locked. Closing the wizard writes nothing but the session.

Each page shows what is stored, so the wizard can be left and taken up again, and sending a
page a second time makes nothing twice. Once setup is finished there is no wizard: every one
of these pages is "not found".

A temporary password is sent only in the answer to the form that made it: never in an address,
a cookie or the session, and no page shows it again.
"""

import re
import uuid
from functools import wraps

from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core import ops, policies
from core.grants import root_holder_ids, root_limits
from core.names import folded
from core.pages import public_page
from core.save import SYSTEM, Refusal
from first_run import setup
from first_run.setup_file import BadSetupFile, load_setup_file
from people.forms import AccountForm
from people.hashing import Busy
from people.models import Person
from people.second_step import has_authenticator
from people.temporary import password_seen

WHY = "it sets up a new site, and opens only with a code printed on the server"
NO_CODE_TYPED = "Type the code."
NOT_THE_CODE = "That is not the code. Check it and type it again."
NO_CODE = (
    "There is no code that works now. It has been used, has run out, or was locked after wrong "
    "tries. Run python manage.py start_setup on the server for a new one."
)
CHANGED_SINCE = (
    "This has been changed since you opened the page, so nothing was saved. Here it is as it "
    "is now."
)

STEPS = (
    ("setup_site", "Site name and time zone"),
    ("setup_limits", "Who may hold root"),
    ("setup_edition", "Rulebook edition"),
    ("setup_waivers", "Required waivers"),
    ("setup_root_holders", "Root holders"),
    ("setup_done", "Finish"),
)


def _wizard_page(view):
    """Open only to the browser that typed the code, and only while setup is unfinished.

    The view is also given what BUNNY_SETUP_FILE answers.
    """

    @wraps(view)
    def gated(request, *args, **kwargs):
        if not setup.is_locked():
            raise Http404
        if not setup.is_let_in(request):
            return redirect("setup")
        try:
            setup_file = load_setup_file()
        except BadSetupFile as problem:
            context = {"reason": str(problem), "in_wizard": True}
            return render(request, "setup_bad_file.html", context)
        try:
            return view(request, setup_file, *args, **kwargs)
        except setup.NotLetIn:  # it was so when the page was asked for, and no longer is
            return redirect("setup")
        except setup.Finished:
            raise Http404 from None

    return public_page(WHY, during_setup=True)(never_cache(gated))


def _next(request, name):
    """On to the next step. But what was just saved may have been the last thing needed."""
    if not setup.is_locked():
        return render(request, "setup_open.html")
    return redirect(name)


def _step(request, template, step, context, status=200):
    context = context | {"steps": STEPS, "step": step, "in_wizard": True}
    return render(request, template, context, status=status)


@sensitive_variables()
@sensitive_post_parameters("code")
@never_cache
@public_page(WHY, during_setup=True)
def code(request):
    """Where the code is typed. It is never taken from an address, and never sent back."""
    if not setup.is_locked():
        raise Http404
    if setup.is_let_in(request):  # also when the right code is sent twice
        return redirect("setup_site")
    error = ""
    if request.method == "POST":
        typed = request.POST.get("code", "")
        if not typed.strip():
            error = NO_CODE_TYPED
        else:
            try:
                setup.enter_code(request, typed)
                return redirect("setup_site")
            except setup.WrongCode:
                error = NOT_THE_CODE
            except setup.NoCode:
                error = NO_CODE
            except setup.Finished:
                raise Http404 from None
    return render(request, "setup_code.html", {"error": error})


@never_cache
@public_page(WHY, during_setup=True)
def close(request):
    """Ends this browser's time in the wizard. It needs no code: it only lets go."""
    if not setup.is_locked():
        raise Http404
    if request.method != "POST":  # a link changes nothing
        return redirect("setup")
    setup.leave(request)
    return render(request, "setup_closed.html")


def _version(version) -> str:
    """A setting's version, as a form carries it: "" while it has never been changed."""
    return str(version or "")


# The boxes of the first page: the field a form sends, and the server setting.
_SITE_BOXES = {"site_name": "site-name", "time_zone": "time-zone"}


@_wizard_page
def site(request, setup_file):
    errors, typed, seen = (), {}, None
    if request.method == "POST":
        typed = {name: request.POST.get(box, "") for box, name in _SITE_BOXES.items()}
        seen = {f"seen_{box}": request.POST.get(f"seen_{box}", "") for box in _SITE_BOXES}
        try:
            with setup.wizard_write(request):
                for box, name in _SITE_BOXES.items():
                    current, version = ops.stored(name)
                    if typed[name] == current:  # so a page sent twice is no trouble
                        continue
                    if seen[f"seen_{box}"] != _version(version):
                        raise Refusal(CHANGED_SINCE)
                    ops.change(name, typed[name], by=SYSTEM)
        except Refusal as refusal:
            errors = [str(refusal)]
            if str(refusal) == CHANGED_SINCE:
                typed, seen = {}, None
        else:
            return _next(request, "setup_limits")
    answers = {"site-name": setup_file.site_name, "time-zone": setup_file.time_zone}
    boxes, stored_seen, from_file = {}, {}, {}
    for box, name in _SITE_BOXES.items():
        value, version = ops.stored(name)
        stored_seen[f"seen_{box}"] = _version(version)
        if version is None and answers[name] is not None and name not in typed:
            from_file[box] = value
            value = answers[name]
        boxes[box] = typed.get(name, value)
    zones = sorted(ops.time_zones())
    context = {
        # Not "site_name": every page's header has that, and it is the name that is saved.
        "name_in_box": boxes["site_name"],
        "zone_in_box": boxes["time_zone"],
        "seen": seen or stored_seen,
        "from_file": from_file,
        "zones": zones,
        "known_zone": boxes["time_zone"] in zones,
        "errors": errors,
    }
    return _step(request, "setup_site.html", "setup_site", context)


def _whole_number(text: str) -> int:
    if not re.fullmatch(" *[0-9]{1,6} *", text):
        raise Refusal("Type a whole number, in digits.")
    return int(text)


def _limits_in_words(limits: dict) -> str:
    return f"at least {limits['min']}, at most {limits['max']}"


@_wizard_page
def limits(request, setup_file):
    errors, typed, seen = (), None, None
    if request.method == "POST":
        typed = {name: request.POST.get(name, "") for name in ("min", "max")}
        seen = {"seen": request.POST.get("seen", "")}
        try:
            value = {name: _whole_number(text) for name, text in typed.items()}
            with setup.wizard_write(request):
                current, version = policies.stored("root-holders")
                if value != current:
                    if seen["seen"] != _version(version):
                        raise Refusal(CHANGED_SINCE)
                    policies.change("root-holders", value, by=SYSTEM)
        except Refusal as refusal:
            errors = [str(refusal)]
            if str(refusal) == CHANGED_SINCE:
                typed, seen = None, None
        else:
            return _next(request, "setup_edition")
    current, version = policies.stored("root-holders")
    value, from_file = current, ""
    answered = {"min": setup_file.root_min, "max": setup_file.root_max}
    answered = {name: number for name, number in answered.items() if number is not None}
    if version is None and answered and typed is None:
        value = current | answered
        from_file = _limits_in_words(current)
    context = (typed or value) | {
        "seen": seen or {"seen": _version(version)},
        "from_file": from_file,
        "errors": errors,
    }
    return _step(request, "setup_limits.html", "setup_limits", context)


@_wizard_page
def edition(request, setup_file):
    errors, typed, seen = (), None, None
    if request.method == "POST":
        typed = request.POST.get("edition", "")
        seen = {"seen": request.POST.get("seen", "")}
        try:
            with setup.wizard_write(request):
                current, version = policies.stored("rulebook-edition")
                if typed != current:
                    if seen["seen"] != _version(version):
                        raise Refusal(CHANGED_SINCE)
                    policies.change("rulebook-edition", typed, by=SYSTEM)
        except Refusal as refusal:
            errors = [str(refusal)]
            if str(refusal) == CHANGED_SINCE:
                typed, seen = None, None
        else:
            return _next(request, "setup_waivers")
    current, version = policies.stored("rulebook-edition")
    value, from_file = current or "", False
    if current is None and setup_file.rulebook_edition is not None and typed is None:
        value, from_file = setup_file.rulebook_edition, True
    context = {
        "edition": value if typed is None else typed,
        "seen": seen or {"seen": _version(version)},
        "from_file": from_file,
        "errors": errors,
    }
    return _step(request, "setup_edition.html", "setup_edition", context)


def _change_waivers(request) -> None:
    """Add the waiver that was typed, or remove one. Under wizard_write."""
    waivers = policies.get("required-waivers")
    if "remove" in request.POST:
        kept = [each for each in waivers if each["id"] != request.POST["remove"]]
        if kept != waivers:  # one sent twice has nothing left to remove
            policies.change("required-waivers", kept, by=SYSTEM)
        return
    typed = {name: request.POST.get(name, "") for name in ("name", "version")}
    if any({name: each[name] for name in typed} == typed for each in waivers):
        return  # it was sent twice
    new = {"id": str(uuid.uuid4())} | typed
    policies.change("required-waivers", [*waivers, new], by=SYSTEM)


@_wizard_page
def waivers(request, setup_file):
    errors, typed = (), None
    if request.method == "POST":
        try:
            with setup.wizard_write(request):
                _change_waivers(request)
        except Refusal as refusal:
            errors = [str(refusal)]
            if "remove" not in request.POST:
                typed = {name: request.POST.get(name, "") for name in ("name", "version")}
        else:
            return _next(request, "setup_waivers")  # here again, as there may be another
    stored = policies.get("required-waivers")
    have = {folded(each["name"]) for each in stored}
    offered = next((each for each in setup_file.waivers if folded(each["name"]) not in have), None)
    context = {
        "waivers": stored,
        "new": typed or offered or {},
        "from_file": typed is None and offered is not None,
        "errors": errors,
    }
    return _step(request, "setup_waivers.html", "setup_waivers", context)


def _holders() -> list[dict]:
    """Who holds root, for the wizard to show."""
    accounts = Person.objects.filter(pk__in=root_holder_ids())
    return [
        {
            "id": person.pk,
            "name": person.name,
            "email": person.email,
            "ready": has_authenticator(person.pk),
            "seen": password_seen(person),
        }
        for person in sorted(accounts, key=lambda each: (folded(each.name), each.email))
    ]


def _holders_page(request, setup_file, form=None, error="", status=200):
    holders = _holders()
    offered = None
    # Each account's address, and whether the account is deleted.
    taken = dict(Person.all_objects.values_list("email", "deleted"))
    if form is None:
        offered = next(
            (each for each in setup_file.root_holders if each["email"] not in taken), None
        )
        form = AccountForm(initial=offered)
    _, most = root_limits()
    holding = {each["email"] for each in holders}
    context = {
        "holders": holders,
        # Named in the file, but the wizard can't add them: it would else pass over them.
        "cannot_add": [
            each | {"deleted": taken[each["email"]]}
            for each in setup_file.root_holders
            if each["email"] in taken and each["email"] not in holding
        ],
        "form": form,
        "from_file": offered is not None,
        "may_add": len(holders) < most,
        "most": most,
        "error": error,
    }
    return _step(request, "setup_root_holders.html", "setup_root_holders", context, status)


@sensitive_variables()
def _password_page(request, person, password, *, made):
    """The one page that shows a temporary password."""
    context = {"person": person, "password": password, "made": made}
    return _step(request, "setup_password.html", "setup_root_holders", context)


@sensitive_variables()
@sensitive_post_parameters("name", "email")
@_wizard_page
def root_holders(request, setup_file):
    if request.method != "POST":
        return _holders_page(request, setup_file)
    form = AccountForm(request.POST)
    status = 200
    if form.is_valid():
        try:
            person, password = setup.add_root_holder(request, **form.cleaned_data)
        except Refusal as refusal:
            form.add_error(None, str(refusal))
        except Busy as busy:
            form.add_error(None, str(busy))
            status = 503
        else:
            return _password_page(request, person, password, made=True)
    return _holders_page(request, setup_file, form=form, status=status)


@sensitive_variables()
@_wizard_page
def temporary_password(request, setup_file, person_id):
    # A link changes nothing.
    if request.method != "POST":
        return redirect("setup_root_holders")
    status = 200
    try:
        person, password = setup.new_temporary_password(
            request, person_id, request.POST.get("seen", "")
        )
    except Refusal as refusal:
        error = str(refusal)
    except Busy as busy:
        error, status = str(busy), 503
    else:
        return _password_page(request, person, password, made=False)
    return _holders_page(request, setup_file, error=error, status=status)


@_wizard_page
def done(request, setup_file):
    context = {"missing": setup.missing(), "holders": _holders()}
    return _step(request, "setup_done.html", "setup_done", context)
