"""Files that are being sent out, each held once in memory however many are being sent it.

A file is up to 20 MB, the server is small, and everyone who has just been issued a document
may open its PDF the same evening. Left to itself, each answer would hold a copy. Here the
bytes are read once and shared, and no more than MOST_HELD of them are held at a time.
"""

import threading
import weakref

from files import store

# The most bytes of files that are held at once: ten of the largest. Whoever asks for one
# more is told to wait.
MOST_HELD = 200_000_000

_lock = threading.RLock()  # re-entrant: a finalizer may run while it is held
_held = {}  # file ID -> [its bytes, how many answers are sending them]


class Busy(Exception):
    """So much is being sent out that no more is read for now."""


def hold(file_id, answer) -> bytes:
    """The bytes kept as `file_id`, held until `let_go(answer)`, or until `answer` is gone.

    `answer` is what they are sent with, which holds one file at most. Raises Busy, and what
    files.store.read and row_of raise.
    """
    with _lock:
        found = _held.get(file_id)
        if found is None:
            row = store.row_of(file_id)
            if row is not None and held_bytes() + row.size > MOST_HELD:
                raise Busy
            found = _held[file_id] = [store.read(file_id), 0]
        found[1] += 1
        answer.held_file = weakref.finalize(answer, _release, file_id)
        return found[0]


def let_go(answer) -> None:
    """`answer` has been sent, or never will be. Asked twice, it counts once."""
    if release := getattr(answer, "held_file", None):
        release()  # which does nothing the second time


def held_bytes() -> int:
    return sum(len(data) for data, _ in list(_held.values()))


def _release(file_id):
    with _lock:
        if found := _held.get(file_id):
            found[1] -= 1
            if not found[1]:
                del _held[file_id]
