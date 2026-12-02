"""Injectable identifiers (R21). Every part of BONES that needs an id takes `ids: Callable[[], str]` returning 32
lower-case hex characters. No module-level state. Standard library only."""
from __future__ import annotations

import uuid
from typing import Callable

Ids = Callable[[], str]


def random_ids() -> str:
    """A random id (the default used by the engine)."""
    return uuid.uuid4().hex


class CounterIds:
    """A deterministic id source: 000...001, 000...002, ... Two instances produce the same sequence."""

    def __init__(self, start: int = 1) -> None:
        self._next = int(start)

    def __call__(self) -> str:
        value = f"{self._next:032x}"
        self._next += 1
        return value
