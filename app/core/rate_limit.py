"""
Limits repeated sign-in attempts.

Counted in the memory of the process: the counts are lost on a restart, and not
shared if the API ever runs as several processes. Move them to a shared store then.
"""

import math
import time
from collections import deque

from app.core.exceptions import RateLimitError

_SWEEP_ABOVE = 10_000


class AttemptLimiter:
    """At most `limit` attempts per key over a sliding window."""

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window = window_seconds
        self._attempts: dict[str, deque[float]] = {}

    def hit(self, key: str) -> None:
        """Counts an attempt before its outcome is known, so a burst cannot slip through."""
        now = time.monotonic()
        if len(self._attempts) > _SWEEP_ABOVE:
            self._sweep(now)

        attempts = self._attempts.setdefault(key, deque())
        while attempts and attempts[0] <= now - self.window:
            attempts.popleft()
        if len(attempts) >= self.limit:
            raise RateLimitError(retry_after=math.ceil(attempts[0] + self.window - now))
        attempts.append(now)

    def undo(self, key: str) -> None:
        """Takes back the last attempt."""
        if attempts := self._attempts.get(key):
            attempts.pop()

    def reset(self, key: str | None = None) -> None:
        """Forgets one key, or all of them."""
        if key is None:
            self._attempts.clear()
        else:
            self._attempts.pop(key, None)

    def _sweep(self, now: float) -> None:
        self._attempts = {
            key: attempts
            for key, attempts in self._attempts.items()
            if attempts and attempts[-1] > now - self.window
        }
