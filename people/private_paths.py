"""Keeps the secret in a link's address to the browser and the pages it is for (people/links.py).

Out of logs: the web server writes a line for each request, with its address, and Django one for
each page that fails. Both are filtered here. Caddy, in front of them on a server, is told the
same in deploy/Caddyfile, and also to leave out the address that a visitor says they came from.

Out of that address: whatever answers at one with a secret, a refusal or an error too, tells the
browser to send from there no more than which site it was on (OnlyTheSiteAsReferrer).

A new page that takes a secret goes in the list here and in the Caddyfile.
"""

import logging
import re

# The secret follows one of these, also where the address is part of another, as in "?next=".
_SECRET = re.compile(r"((?:confirm|sign-up|new-password)(?:/|%2f)+)[^/?&\s\"']+", re.IGNORECASE)
# Django's own, uvicorn's line for each request, and the one a developer's server writes. A
# logger's filter sees only what is logged on that logger itself.
_LOGGERS = ("django.request", "django.security.csrf", "django.server", "uvicorn.access")


def hidden(value):
    """`value` with any secret in it hidden, if it is text."""
    return _SECRET.sub(r"\1[hidden]", value) if isinstance(value, str) else value


class _HideSecrets(logging.Filter):
    def filter(self, record):
        record.msg = hidden(record.msg)
        if isinstance(record.args, tuple):  # kept apart: uvicorn's formatter takes them apart
            record.args = tuple(hidden(each) for each in record.args)
        return True


_filter = _HideSecrets()


class OnlyTheSiteAsReferrer:
    """The header for those addresses. First in MIDDLEWARE, so that it has the last word on it.

    "no-referrer" would say less still, but a browser then sends "Origin: null" with the page's
    form, which is refused as coming from another site.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if _SECRET.search(request.get_full_path()):
            response["Referrer-Policy"] = "strict-origin"
        return response


def keep_out_of_logs() -> None:
    for name in _LOGGERS:
        logging.getLogger(name).addFilter(_filter)  # adding it twice adds it once
