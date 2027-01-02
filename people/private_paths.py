"""Keeps the secret in a link's address out of logs (see people/links.py).

The web server writes a line for each request, with its address, and Django one for each page
that fails. Both are filtered here. Caddy, in front of them on a server, is told the same in
deploy/Caddyfile, and neither writes the address a visitor came from: the pages that take a
secret tell the browser to send no more than the site's.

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


def keep_out_of_logs() -> None:
    for name in _LOGGERS:
        logging.getLogger(name).addFilter(_filter)  # adding it twice adds it once
