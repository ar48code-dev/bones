"""A fault injector for T8 (atomic plans): `Ops` that fails exactly ONE effect call with an I/O error, then behaves normally so that
the rollback can run. Only effect primitives count (the journal's own appends, fsyncs and renames never fail here: a journal that
cannot write is a different failure, handled by refusing to continue)."""
from __future__ import annotations

from bones.ioops import Ops

EFFECT_PRIMITIVES = ("mkdir_at", "rename_noreplace", "create_at", "chmod_at", "unlink_at", "rmdir_at", "symlink_at", "utime_fd")


class FaultOps(Ops):
    def __init__(self, fail_at: int | None = None, on_fail=None) -> None:
        self.fail_at = fail_at          # index (0-based) of the effect call that fails; None = never
        self.on_fail = on_fail          # optional callback run at the moment of failure (to model somebody else touching the disk)
        self.armed = False
        self.calls = 0
        self.fired = False
        self.fired_in: str | None = None

    def arm(self) -> None:
        self.armed, self.calls, self.fired = True, 0, False

    def disarm(self) -> None:
        self.armed = False

    def _tick(self, name: str) -> None:
        if not self.armed:
            return
        index = self.calls
        self.calls += 1
        if self.fail_at is not None and index == self.fail_at and not self.fired:
            self.fired, self.fired_in = True, name
            self.armed = False          # one failure only: the rollback must be able to run
            if self.on_fail is not None:
                self.on_fail()
            raise OSError(5, "Input/output error")


def _wrap(name: str):
    original = getattr(Ops, name)

    def method(self, *args, **kwargs):
        self._tick(name)
        return original(self, *args, **kwargs)

    method.__name__ = name
    return method


for _name in EFFECT_PRIMITIVES:
    setattr(FaultOps, _name, _wrap(_name))
