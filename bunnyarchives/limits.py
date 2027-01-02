"""How much may be sent to the program in one request. It is only ever held in memory."""

# Caddy's max_size says the same (deploy/Caddyfile), and a test holds the two together.
_USUAL = 2_000_000
# The most that any address takes. Django is told to hold this much in memory (settings).
LARGEST = _USUAL


def most_bytes(path: str) -> int:
    """The largest request taken at this address. Never more than LARGEST."""
    return _USUAL


def too_big(most: int) -> str:
    """What whoever sent more than that is told, as Caddy words it."""
    return (
        f"That was too big to send. The most is {most // 1_000_000} MB. "
        "Go back and choose a smaller file."
    )
