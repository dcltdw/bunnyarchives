"""What every page shows while the site is locked: that it isn't open, and what it needs.

And that a page is no part of the wizard, unless its view says it is.
"""

from django.db import DatabaseError
from django.utils.functional import SimpleLazyObject

from bunnyarchives.keys import BadKey, MissingKey
from first_run.setup import is_locked, missing


def _banner() -> dict | None:
    # Every page is drawn with this, so as core.ops does for the site's name: a page that
    # needs nothing from the database, such as "not found", must not fail for want of it.
    try:
        return {"missing": missing()} if is_locked() else None
    except (DatabaseError, MissingKey, BadKey):
        return None


def banner(request) -> dict:
    # in_wizard is here so that base.html always finds it: the wizard's own views say True.
    # A variable a template can't find is logged, at DEBUG, with everything it had to draw
    # with, which can include a temporary password.
    return {"setup_banner": SimpleLazyObject(_banner), "in_wizard": False}
