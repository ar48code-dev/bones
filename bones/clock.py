"""Injectable time (R21). Every time-dependent part of BONES takes a `clock: Callable[[], int]` returning integer
nanoseconds. There is no module-level state here: tests build their own FakeClock. Standard library only."""
from __future__ import annotations

import time
from typing import Callable

Clock = Callable[[], int]


def system_clock() -> int:
    """Wall-clock time in integer nanoseconds (the default used by the engine)."""
    return time.time_ns()


class FakeClock:
    """A clock that moves only when told to. Calling it returns the current time in nanoseconds."""

    def __init__(self, start_ns: int = 0) -> None:
        self._now = int(start_ns)

    def __call__(self) -> int:
        return self._now

    def advance(self, delta_ns: int) -> int:
        if delta_ns < 0:
            raise ValueError("a FakeClock cannot be advanced by a negative amount; use set() on purpose")
        self._now += int(delta_ns)
        return self._now

    def set(self, now_ns: int) -> None:
        self._now = int(now_ns)
