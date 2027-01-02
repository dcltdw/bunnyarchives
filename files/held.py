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

# Held only to count, never while anything is read: a finalizer, which takes it, may run on the
# thread that serves every request.
_lock = threading.RLock()  # re-entrant: a finalizer may run while it is held
_held = {}  # file ID -> _File


class Busy(Exception):
    """So much is being sent out that no more is read for now."""


class _File:
    def __init__(self, size):
        self.size = size  # its room is taken from before it is read
        self.data = None
        self.wanted = 0  # the answers that are sending it, or waiting for it to be read
        self.reading = threading.Lock()


def hold(file_id, answer) -> bytes:
    """The bytes kept as `file_id`, held until `let_go(answer)`, or until `answer` is gone.

    `answer` is what they are sent with, which holds one file at most. Raises Busy, and what
    files.store.read and row_of raise.
    """
    file = _want(file_id)
    try:
        # One reads it, and those who ask meanwhile wait, for this file alone. If that one
        # fails, the next asks again.
        with file.reading:
            if file.data is None:
                file.data = store.read(file_id)
    except BaseException:
        _release(file_id, file)
        raise
    answer.held_file = weakref.finalize(answer, _release, file_id, file)
    return file.data


def let_go(answer) -> None:
    """`answer` has been sent, or never will be. Asked twice, it counts once."""
    if release := getattr(answer, "held_file", None):
        release()  # which does nothing the second time


def held_bytes() -> int:
    return sum(file.size for file in list(_held.values()))


def _want(file_id) -> _File:
    """The file, counted as wanted once more. Raises Busy if there is no room for another."""
    with _lock:
        if file := _held.get(file_id):
            file.wanted += 1
            return file
    row = store.row_of(file_id)  # outside the lock, as it asks the database
    size = 0 if row is None else row.size  # reading says what is wrong with one with no row
    with _lock:
        file = _held.get(file_id)
        if file is None:
            if held_bytes() + size > MOST_HELD:
                raise Busy
            file = _held[file_id] = _File(size)
        file.wanted += 1
        return file


def _release(file_id, file):
    with _lock:
        file.wanted -= 1
        if not file.wanted and _held.get(file_id) is file:
            del _held[file_id]
