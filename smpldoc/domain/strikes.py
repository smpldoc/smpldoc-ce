"""Strikes (docs/OPERATIONS.md, "A job that keeps breaking"): how many times a piece of work was started
and not finished. The runner takes a strike before it starts a job, a forward or a webhook call, and
clears it only when the work ends without an unexpected error. So an error, a crash, an out-of-memory
kill or a hang that the watchdog ends all leave the strike behind, and a restart sees it. After LIMIT
strikes the work is set aside for a person instead of being tried forever.

This one lives in memory; smpldoc/adapters/fs_strikes.py keeps the same counts in the data folder so
they survive a restart. Keys hold ids only, never document text."""

LIMIT = 3  # tries that broke before the work is set aside
KEEP = 500  # most keys kept: the oldest are dropped, so work a person settled by hand never piles up


class Strikes:
    def __init__(self):
        self._counts = {}

    def begin(self, key: str) -> int:
        """Take a strike for `key`; returns how many it now has, this one included."""
        self._counts[key] = self._counts.pop(key, 0) + 1  # moved to the end: the newest are kept
        for old in list(self._counts)[:-KEEP]:
            del self._counts[old]
        self._saved()
        return self._counts[key]

    def left(self, key: str) -> int:
        """The strikes `key` has, without taking one."""
        return self._counts.get(key, 0)

    def end(self, key: str) -> None:
        if self._counts.pop(key, None) is not None:
            self._saved()

    def give_back(self, key: str) -> None:
        """Take back the last strike: what broke was not this work (the storage was down)."""
        count = self._counts.get(key, 0)
        if count > 1:
            self._counts[key] = count - 1
            self._saved()
        else:
            self.end(key)

    def _saved(self):
        pass
