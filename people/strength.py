"""How hard a new password is to guess, as zxcvbn reckons it. Django asks, through
AUTH_PASSWORD_VALIDATORS.

zxcvbn takes any three patterns together for strong enough, so a name, a surname and a year
would pass. So it judges what is left once the words of the person's name and email address
are taken out, however they are spelt with look-alikes such as "3" for "e".

Its own advice is not passed on: some of it quotes "aaa" or "abc", which may well be part of
the password.

zxcvbn is plain Python and anyone can send a sign-up, so its time is bounded here. It tries
every way of reading look-alikes as letters, which for 72 characters made of them takes about
two seconds. With no more than MOST_READINGS of those ways it takes about a tenth of one.
"""

import re
import threading
import unicodedata

from django.core.exceptions import ValidationError
from django_zxcvbn_password_validator import ZxcvbnPasswordValidator
from zxcvbn import matching

TOO_EASY = (
    "This password is too easy to guess. A few words that don't usually go together work well."
)
WITHOUT_YOU = "Without your name and email address in it, this password is too easy to guess."

# What comes between the words of a name or an email address. Not "anything but letters", which
# would cut a word in two at an accent that has no single character.
_BETWEEN = re.compile(r"[\s@._+,'\u2019-]+")
_SHORTEST_TAKEN_OUT = 3  # shorter ones turn up in any password

# Ordinary passwords with look-alikes have a handful; 32 is a lot.
MOST_READINGS = 16
_all_readings = matching.enumerate_l33t_subs
# zxcvbn has no setting for this, so its function is replaced, here and for good.
matching.enumerate_l33t_subs = lambda table: _all_readings(table)[:MOST_READINGS]

# zxcvbn puts the words it is given where every call in the process sees them, so one at a time.
_one_at_a_time = threading.Lock()


def _words(user) -> list[str]:
    """The words of this person's name and email address worth taking out, longest first."""
    if user is None:
        return []
    # Without the end of the address, such as "org" or "com", which says nothing of them.
    text = f"{user.name} {user.email.rpartition('.')[0]}"
    words = _BETWEEN.split(unicodedata.normalize("NFKC", text).lower())
    return sorted((w for w in words if len(w) >= _SHORTEST_TAKEN_OUT), key=len, reverse=True)


def _spellings(word: str) -> str:
    """A pattern for this word with any of zxcvbn's look-alikes put for its letters."""
    return "".join(
        f"[{re.escape(letter + ''.join(matching.L33T_TABLE.get(letter, [])))}]" for letter in word
    )


class GuessingStrength(ZxcvbnPasswordValidator):
    """The package's validator, with its setting and scoring, and our own judging and message."""

    def validate(self, password, user=None):
        left = password
        if words := _words(user):
            left = re.sub("|".join(map(_spellings, words)), "", password, flags=re.IGNORECASE)
        if not self._strong(left, user):
            message = TOO_EASY if left == password else WITHOUT_YOU
            raise ValidationError(message, code="password_too_easy_to_guess")

    def _get_user_inputs(self, user):
        # The package's own reads user.__dict__, which for request.user holds none of these.
        return [] if user is None else [user.name, user.email]

    def _strong(self, text, user) -> bool:
        if not text:  # zxcvbn can't be asked about nothing at all
            return False
        with _one_at_a_time:
            return self.get_strength(text, user)["acceptable"]
