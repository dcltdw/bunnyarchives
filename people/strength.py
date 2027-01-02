"""How hard a new password is to guess, as zxcvbn reckons it. Django asks, through
AUTH_PASSWORD_VALIDATORS.

zxcvbn takes any three patterns together for strong enough, so a name, a surname and a year
would pass, and so would "Summer2027!!". So it judges what is left once these are taken out:
the words of the person's name and email address, the site's name, and years. Letters are
compared without their accents, and with look-alikes such as "3" read as "e".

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
from zxcvbn import matching, zxcvbn

from core import ops

# zxcvbn takes no more, as its time grows fast with the length.
MAX_NEW_PASSWORD_LENGTH = 72

TOO_EASY = (
    "This password is too easy to guess. A few words that don't usually go together work well."
)
WITHOUT_YOU = "Without your name and email address in it, this password is too easy to guess."

# Letters that have no accent to take off, as people type them without.
_PLAIN_LETTERS = str.maketrans(
    {"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "ı": "i"}
    | {"ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "TH"}
)
# What may come between words that are written run together. None of it may be a look-alike
# for a letter: a pattern would then have so many ways to match that it could take for ever.
BETWEEN_LETTERS = r"[\s._,'’\-‐–—/]"
_SHORTEST_TAKEN_OUT = 3  # shorter ones turn up in any password
# Making a pattern takes time too, and one letter of a name can be 18 when written plainly. A
# password is 72 at the most, and seldom more than twice that.
_LONGEST_TAKEN_OUT = 2 * MAX_NEW_PASSWORD_LENGTH
_YEAR = "(?:19|20)[0-9]{2}"

# Ordinary passwords with look-alikes have a handful; 32 is a lot.
MOST_READINGS = 16
_all_readings = matching.enumerate_l33t_subs
# zxcvbn has no setting for this, so its function is replaced, here and for good.
matching.enumerate_l33t_subs = lambda table: _all_readings(table)[:MOST_READINGS]

# zxcvbn puts the words it is given where every call in the process sees them, so one at a time.
_one_at_a_time = threading.Lock()


def _plain(text: str) -> str:
    """The text with its letters as typed by someone who leaves out accents."""
    apart = unicodedata.normalize("NFKD", text)
    unaccented = "".join(c for c in apart if unicodedata.category(c) != "Mn")
    return unicodedata.normalize("NFC", unaccented).translate(_PLAIN_LETTERS)


def _words(text: str) -> list[str]:
    """The text's words, plain and in small letters: what is between all else."""
    letters = (c if unicodedata.category(c)[0] in "LNM" else " " for c in _plain(text))
    return "".join(letters).lower().split()


def _spellings(word: str) -> str:
    """A pattern for this word with any of zxcvbn's look-alikes put for its letters."""
    return "".join(
        f"[{re.escape(letter + ''.join(matching.L33T_TABLE.get(letter, [])))}]" for letter in word
    )


def _patterns(runs: list[list[str]]) -> list[str]:
    """A pattern for each run of words, written together or apart, if its length makes it worth
    looking for. The longest come first, so that no part of one is taken out before it.
    """
    lengths = {tuple(run): len("".join(run)) for run in runs}  # each run once
    worth_it = [
        run for run, letters in lengths.items()
        if _SHORTEST_TAKEN_OUT <= letters <= _LONGEST_TAKEN_OUT
    ]
    worth_it.sort(key=lengths.get, reverse=True)
    return [f"{BETWEEN_LETTERS}*".join(map(_spellings, run)) for run in worth_it]


def _theirs(user) -> list[str]:
    """Patterns for this person's name and email address."""
    if user is None:
        return []
    before, _, after = user.email.rpartition("@")
    # Without the end of the address, such as "org" or "com.au", which says nothing of them.
    domain = after.split(".")[:-1]
    while len(domain) > 1 and len(domain[-1]) <= 3:
        domain.pop()
    name, local = _words(user.name), _words(before)
    each = [[word] for word in (*name, *local, *_words(" ".join(domain)))]
    # And each of the two run together, which finds the words too short to look for alone.
    return _patterns([*each, name, local])


def _take_out(text: str, patterns: list[str]) -> str:
    return re.sub("|".join(patterns), "", text, flags=re.IGNORECASE) if patterns else text


class GuessingStrength:
    """Refuses a password that scores less than `min_score`, of zxcvbn's 0 to 4."""

    def __init__(self, min_score=3):
        self.min_score = min_score

    def validate(self, password, user=None):
        plain = _plain(password)
        without_theirs = _take_out(plain, _theirs(user))
        # Letter by letter, so that "bunny-archives" is found as well as the name as it is set.
        site = _patterns([list("".join(_words(ops.get("site-name"))))])
        left = _take_out(without_theirs, [*site, _YEAR])
        if left == plain:
            left = password  # nothing to take out, so it is judged as typed, accents and all
        if not self._strong(left, user):
            message = TOO_EASY if without_theirs == plain else WITHOUT_YOU
            raise ValidationError(message, code="password_too_easy_to_guess")

    def get_help_text(self):
        return "A password that is easy to guess is refused."

    def _strong(self, text, user) -> bool:
        if not text:  # zxcvbn can't be asked about nothing at all
            return False
        inputs = [] if user is None else [user.name, user.email]
        # Cut, as plain letters can be longer than what was typed: "ß" becomes "ss".
        text = text[:MAX_NEW_PASSWORD_LENGTH]
        with _one_at_a_time:
            return zxcvbn(text, user_inputs=inputs)["score"] >= self.min_score
