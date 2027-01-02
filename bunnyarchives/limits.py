"""How much may be sent to the program in one request. It is only ever held in memory."""

import re

# Caddy's max_size says the same (deploy/Caddyfile), as does its request_buffers where nothing
# bigger is taken, and tests hold the two together.
USUAL = 2_000_000
# The addresses that take a bigger file, and the most it may be. There is one: where a
# document's file is sent.
UPLOAD_ADDRESS = r"/documents/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/file/"
LIMITS = {UPLOAD_ADDRESS: 20_000_000}
# What a form holds besides such a file: its other fields, and what marks off its parts.
_AROUND = 1_000_000
# The most that any address takes. Django is told to hold this much in memory (settings).
LARGEST = max(LIMITS.values()) + _AROUND
# How many requests over USUAL are dealt with at once: each is held in memory, and the server
# has little. More are told BUSY (asgi.py).
LARGE_AT_ONCE = 2
BUSY = (
    "Other large files are being sent just now. Wait a minute, then go back and send yours "
    "again."
)
# Of a file on its way, what Caddy collects before it hands the request on (deploy/Caddyfile).
# A larger one comes to the program unfinished, which asks who sends it before reading any.
COLLECTED = 64_000
# What one who may not send a large file is told, before it is read.
NOT_A_SENDER = (
    "You aren't signed in as someone who can send a file here. Sign in, then go back and send "
    "it again."
)


def most_file_bytes(path: str) -> int:
    """The largest file taken at this address."""
    for address, most in LIMITS.items():
        if re.fullmatch(address, path):
            return most
    return USUAL


def most_bytes(path: str) -> int:
    """The largest request taken at this address. Never more than LARGEST."""
    most = most_file_bytes(path)
    return most if most == USUAL else most + _AROUND


def too_big(most: int) -> str:
    """What whoever sent more than that is told, as Caddy words it. `most` is the largest file
    taken there.
    """
    return (
        f"That was too big to send. The most is {most // 1_000_000} MB. "
        "Go back and choose a smaller file."
    )
