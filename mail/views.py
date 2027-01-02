"""The pages of the email queue (§15).

Staff see who each email is to, what kind it is and how long it has waited, but no subject or
body, which may hold something private. Reading a whole one takes EmailReader. The secret in a
link is never given to a template, so no page can show it, in root mode either.
"""

from django.contrib.auth import get_user_model
from django.http import Http404
from django.shortcuts import render

from core.access import NeedsTags, declare, may
from core.pages import page
from mail import queue, sending
from mail.models import Email

declare("email.list", NeedsTags("Staff"), "see the email queue")
declare("email.read", NeedsTags("EmailReader"), "read an email")

HIDDEN_LINK = "[a private link]"
# What the list takes of each email. Not the subject, the body or the link.
_LISTED = (
    "pk", "person_id", "to", "kind", "made_at", "sent_at", "given_up_at", "tries", "trouble",
)  # fmt: skip


@page("email.list")
def email_list(request):
    emails = Email.objects.values(*_LISTED)
    waiting = list(emails.filter(sent_at=None, given_up_at=None).order_by("made_at"))
    given_up = list(emails.exclude(given_up_at=None).order_by("-given_up_at"))
    sent = list(emails.exclude(sent_at=None).order_by("-sent_at"))
    ids = {email["person_id"] for email in (*waiting, *given_up, *sent)}
    names = dict(get_user_model().all_objects.filter(pk__in=ids).values_list("pk", "name"))
    for email in (*waiting, *given_up, *sent):
        email["name"] = names.get(email["person_id"], "")
        email["kind"] = queue.kind_label(email["kind"])
    context = {
        "set_up": sending.is_set_up(),
        "waiting": waiting,
        "given_up": given_up,
        "sent": sent,
        "may_read": may(request.viewer, "email.read").allowed,
    }
    return render(request, "email_list.html", context)


@page("email.read")
def read_email(request, email_id):
    email = Email.objects.filter(pk=email_id).defer("link").first()
    if email is None:
        raise Http404
    context = {
        "to": email.to,
        "subject": email.subject,
        "body": email.body.replace(queue.LINK, HIDDEN_LINK),
        "kind": queue.kind_label(email.kind),
        "made_at": email.made_at,
        "sent_at": email.sent_at,
        "given_up_at": email.given_up_at,
        "trouble": email.trouble,
        "may_list": may(request.viewer, "email.list").allowed,
    }
    return render(request, "email_item.html", context)
