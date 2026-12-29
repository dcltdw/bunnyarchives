"""One sign-in's session, when more than one of its requests is being answered at once."""

from contextlib import contextmanager

from django.db import transaction


@contextmanager
def still_stored(session):
    """Say whether the session is still stored under the key this request has for it.

    Another request of the same sign-in may have ended it, or moved it to a new key. It mustn't
    then be given one by this request: that would store it again as this request last saw it.
    The database's write lock is held meanwhile, so the answer stays true until the end.
    """
    with transaction.atomic():
        key = session.session_key
        yield key is not None and session.exists(key)
