"""(A copy of the rate limiter in apps/orbit: the two apps never import each other.)
A token-bucket rate limiter, one bucket per key (an address). Time comes from an injected clock (nanoseconds), so tests are exact. The table of
buckets is bounded: when it is full the least recently used key is forgotten, so an attacker rotating addresses cannot grow memory without limit
(the price: a forgotten key starts again with a full bucket). Standard library only."""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable


def _positive(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a whole number of at least 1")
    return value


class RateLimiter:
    def __init__(self, per_minute: int, burst: int, clock: Callable[[], int] = time.time_ns, max_keys: int = 10_000) -> None:
        self.per_minute = _positive(per_minute, "per_minute")
        self.burst = _positive(burst, "burst")
        self.max_keys = _positive(max_keys, "max_keys")
        self._clock = clock
        self._rate = self.per_minute / 60.0                       # tokens per second
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        """(allowed, seconds to wait). Takes one token when allowed."""
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + max(0, now - last) / 1e9 * self._rate)
            if tokens >= 1.0:
                result = (True, 0)
                tokens -= 1.0
            else:
                result = (False, max(1, math.ceil((1.0 - tokens) / self._rate)))
            self._buckets[key] = (tokens, now)
            self._buckets.move_to_end(key)
            while len(self._buckets) > self.max_keys:
                self._buckets.popitem(last=False)
            return result
