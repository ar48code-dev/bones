"""Injectable ID generator for deterministic testing (R21).

The runtime uses an injectable ID generator so that ID-dependent behavior is deterministic in tests.
Standard library only."""
from __future__ import annotations

import uuid
from typing import Callable

# Default: real UUID
default_ids: Callable[[], str] = lambda: uuid.uuid4().hex


def set_ids(ids: Callable[[], str] | None) -> None:
    """Set the default ID generator (for testing)."""
    global default_ids
    default_ids = ids or (lambda: uuid.uuid4().hex)


def get_ids() -> Callable[[], str]:
    """Get the current default ID generator."""
    return default_ids


class IDCounter:
    """A simple counter-based ID generator for deterministic testing."""

    def __init__(self, start: int = 1):
        self._next = start

    def __call__(self) -> str:
        id_ = f"{self._next:032x}"
        self._next += 1
        return id_

    def peek(self) -> str:
        """Peek at the next ID without incrementing."""
        return f"{self._next:032x}"