"""Injectable clock for deterministic testing (R21).

The runtime uses an injectable clock so that time-dependent behavior is deterministic in tests.
Standard library only."""
from __future__ import annotations

import time
from typing import Callable

# Default: real system clock
default_clock: Callable[[], int] = time.time_ns


def set_clock(clock: Callable[[], int] | None) -> None:
    """Set the default clock (for testing)."""
    global default_clock
    default_clock = clock or time.time_ns


def get_clock() -> Callable[[], int]:
    """Get the current default clock."""
    return default_clock


class Clock:
    """A clock that can be advanced programmatically for testing."""

    def __init__(self, initial: int = 0):
        self._current = initial

    def __call__(self) -> int:
        return self._current

    def advance(self, ns: int) -> int:
        """Advance the clock by nanoseconds."""
        self._current += ns
        return self._current

    def now(self) -> int:
        """Current time in nanoseconds."""
        return self._current