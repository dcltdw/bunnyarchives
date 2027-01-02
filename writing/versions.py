"""Which document takes the place of which (§4).

A replacement names what it replaced, so a run of them is a chain: A, replaced by B, replaced
by C. A document stops counting while any later one in its chain isn't deleted, and counts
again once every one of those is. Nothing about that is stored.
"""

from collections import defaultdict

from writing.models import Document


class Versions:
    """The chains as they are stored now, read once."""

    def __init__(self):
        rows = list(Document.all_objects.values_list("pk", "replaces_id", "deleted"))
        self._before = {pk: old for pk, old, _ in rows if old}
        self._deleted = {pk for pk, _, deleted in rows if deleted}
        self._after = defaultdict(list)
        for pk, old in self._before.items():
            self._after[old].append(pk)

    def earlier(self, pk) -> list:
        """The IDs of those it took the place of, the nearest first."""
        found = []
        while (pk := self._before.get(pk)) and pk not in found:
            found.append(pk)
        return found

    def _later(self, pk) -> list:
        found, waiting = [], [pk]
        while waiting:
            for each in self._after.get(waiting.pop(), ()):
                if each not in found and each != pk:
                    found.append(each)
                    waiting.append(each)
        return found

    def family(self, pk) -> list:
        """The IDs of every version of the same document, deleted ones too, `pk` among them."""
        first = (self.earlier(pk) or [pk])[-1]
        return [first, *self._later(first)]

    def current(self, pk):
        """The ID of the one that stands in its place: the furthest along of the later ones
        that aren't deleted. None if there is none.
        """
        live = [each for each in self._later(pk) if each not in self._deleted]
        return max(live, key=lambda each: len(self.earlier(each)), default=None)

    def counts_again(self, pk) -> bool:
        """Whether one that was replaced counts again, as all that took its place is deleted."""
        return bool(self._later(pk)) and self.current(pk) is None

    def superseded(self) -> set:
        """The IDs of all that don't count, as a later one does."""
        found = set()
        for pk in self._before:
            if pk not in self._deleted:
                found.update(self.earlier(pk))
        return found

    def forked(self, pk) -> bool:
        """Whether two versions that aren't deleted stand side by side, neither in the
        other's place.
        """
        live = [each for each in self.family(pk) if each not in self._deleted]
        live.sort(key=lambda each: len(self.earlier(each)))
        return any(first not in self.earlier(then) for first, then in zip(live, live[1:]))
