"""Working out password hashes: the form a password is hashed in, and how many at once.

An Argon2 hash takes 100 MiB while it is worked out, so everything in people that makes or
checks one takes a turn first. The limit is for one process: the server runs one.

No password is put in a message here, and `sensitive_variables` keeps them out of error reports.
"""

import contextlib
import threading
import unicodedata

from django.contrib.auth.hashers import make_password
from django.views.decorators.debug import sensitive_variables

MAX_PASSWORD_LENGTH = 200
# No text longer than this can come down to MAX_PASSWORD_LENGTH in the standard form.
_MAX_TYPED_LENGTH = 4 * MAX_PASSWORD_LENGTH

HASHES_AT_ONCE = 4  # so 400 MiB at the most
WAIT_SECONDS = 5  # how long to wait for a turn before saying the site is busy

_turns = threading.BoundedSemaphore(HASHES_AT_ONCE)


class Busy(Exception):
    """No turn came free in time. Its text is shown to the person."""

    def __init__(self):
        super().__init__("The site is busy just now. Wait a moment, then try again.")


@contextlib.contextmanager
def turn():
    """Hold one of the turns while a hash is made or checked. Raises Busy.

    Don't take one while already holding one, or while the database is locked.
    """
    if not _turns.acquire(timeout=WAIT_SECONDS):
        raise Busy
    try:
        yield
    finally:
        _turns.release()


@sensitive_variables()
def tidy_password(text: str) -> str:
    """The one form a password is hashed in, so accents match between devices.

    Raises ValueError for one that is too long.
    """
    if len(text) <= _MAX_TYPED_LENGTH:
        text = unicodedata.normalize("NFKC", text)
    if len(text) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"A password can be {MAX_PASSWORD_LENGTH} characters at the most.")
    return text


@sensitive_variables()
def hash_password(raw: str) -> str:
    """What to store for this password. Every new hash is made here.

    Raises ValueError for an empty or over-long one, and Busy.
    """
    if not raw:
        raise ValueError("A password can't be empty.")
    tidied = tidy_password(raw)
    with turn():
        return make_password(tidied)
