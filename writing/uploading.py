"""A document's PDF on its way in and out: who may send one, and what it is called."""

import unicodedata
import uuid
from importlib import import_module

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.db import close_old_connections
from django.http.cookie import parse_cookie
from django.urls import reverse

from core.grants import tags_of

# What a file name can't hold on one system or another.
_NOT_IN_A_NAME = '<>:"/\\|?*'
_LONGEST_NAME, _MOST_BYTES = 100, 200  # of the name, before ".pdf"
_SENDERS = {"Staff", "root"}


def file_name(title: str) -> str:
    """What the PDF of a document with this title is saved as: a name any phone will take."""
    kept = []
    for each in title:
        if each in "\t\n\r":
            kept.append(" ")
        elif each in _NOT_IN_A_NAME:
            kept.append("-")
        # Not those that can't be seen, such as one that turns the writing round.
        elif not unicodedata.category(each).startswith("C"):
            kept.append(each)
    name = " ".join("".join(kept).split()).strip(" .")[:_LONGEST_NAME]
    while len(name.encode()) > _MOST_BYTES:
        name = name[:-1]
    return f"{name.strip(' .') or 'document'}.pdf"


def kept_address(awaiting) -> str:
    """Where the sender of a PDF that came too late gets it back (§12)."""
    return f"{reverse('document_file', args=[awaiting.record_id])}?kept={awaiting.pk}"


def may_send(headers) -> bool:
    """Whether these headers come from someone who is signed in, and is staff or holds root,
    who may be in root mode.

    Asked before a large file is read, so that nobody else's is (bunnyarchives/asgi.py). The
    page then asks properly who may change the document.
    """
    cookies = b"; ".join(value for name, value in headers if name == b"cookie")
    key = parse_cookie(cookies.decode("latin-1")).get(settings.SESSION_COOKIE_NAME)
    if not key:
        return False
    close_old_connections()  # as Django does as a request starts and ends: this is before one
    try:
        session = import_module(settings.SESSION_ENGINE).SessionStore(key)
        person = session.get(SESSION_KEY)
        return person is not None and not _SENDERS.isdisjoint(tags_of(uuid.UUID(person)))
    finally:
        close_old_connections()
