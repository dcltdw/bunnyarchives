"""Names people type: what may be in one, and when two count as the same.

For the names of accounts and of Roles. No message here quotes the name.
"""

import unicodedata

from django.core.exceptions import ValidationError

# These turn the direction of writing round, so that a name can be made to read as another.
_TURN_WRITING_ROUND = frozenset(map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A))))
# Letters and a symbol that show as a blank.
_SHOW_AS_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0")
# Marks that show nothing by themselves: the grapheme joiner and the variation selectors.
_UNSEEN_MARKS = frozenset(
    map(chr, (0x034F, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)))
)


def check_line(value, what):
    """Refuse what would break out of its line, or turn the direction of writing round.

    `what` begins the message, such as "A name".
    """
    # Zl and Zp are the line and paragraph separators, which break a line too.
    if any(unicodedata.category(character) in ("Cc", "Zl", "Zp") for character in value):
        raise ValidationError(
            f"{what} can't have tabs, line breaks or other control characters in it."
        )
    if _TURN_WRITING_ROUND.intersection(value):
        raise ValidationError(
            f"{what} can't have characters that turn the direction of writing round."
        )


def check_name(value):
    """Refuse a name that would be altered, would mislead or can't be seen.

    Other hidden characters are left alone, as some names are spelled with them.
    """
    check_line(value, "A name")
    # Letters, numbers, punctuation and symbols can be seen.
    if not any(
        unicodedata.category(character)[0] in "LNPS" and character not in _SHOW_AS_BLANK
        for character in value
    ):
        raise ValidationError(
            "A name needs at least one letter, number or symbol that can be seen."
        )


def folded(name: str) -> str:
    """What two names have in common if they differ only in capitals, spacing or hidden characters.

    Spacing means how many spaces, and of what kind, are between words or at the ends. Other
    names can still look alike, such as with letters from another alphabet.
    """
    seen = "".join(
        " " if character in _SHOW_AS_BLANK else character
        for character in name
        if unicodedata.category(character) != "Cf"  # hidden, such as a zero-width space
        and character not in _UNSEEN_MARKS
    )
    # NFKC also makes one of the kinds of space, such as the one that doesn't break.
    return " ".join(unicodedata.normalize("NFKC", seen.casefold()).split())
