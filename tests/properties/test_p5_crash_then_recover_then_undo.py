"""Property P5 (R5, R6, R24): crash at a RANDOM disk operation of a random plan, restart (recover), undo: E3 is restored.

Random hostile trees (symlinks, long names, Unicode, odd modes), random plans the simulator accepts, a random crash point
(any disk mutation made during `apply`, or none), a random torn write when the crash lands on an append, and a random umask.
After the restart the engine must: finish or discard the last step, leave no orphan or temporary file, keep the journal valid,
and undo must restore the scope at E3. Results are "against our disk model, not real hardware" (see bones/crashsim.py).
The exhaustive version (every crash point of every plan from a fixed generator, with the unsynced-bytes model) is P15."""
import itertools
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import assume, event, given, strategies as st

from bones.crashsim import CrashSimOps, SimulatedCrash
from bones.engine import Engine
from bones.fsstate import take
from bones.journal import verify_journal
from bones.scope import Scope, kernel_mode_available
from bones.simulate import default_enforce_permissions
from tests.crash_world import litter
from tests.fs_helpers import UMASKS, build, draw_valid_steps, make_removable, outside_state, readable_tree_specs

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


def ids_from(start):
    n = itertools.count(start)
    return lambda: f"{next(n):032x}"


@given(spec=readable_tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES),
       crash_at=st.integers(0, 140), torn=st.one_of(st.none(), st.integers(0, 40), st.integers(0, 40), st.integers(0, 300)))
def test_p5_crash_recover_undo_restores_e3(spec, data, umask, mode, crash_at, torn):
    with tempfile.TemporaryDirectory(prefix="bones-p5-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        old_umask = os.umask(umask)
        scope = engine = scope2 = engine2 = None
        try:
            scope = Scope(root, mode=mode)
            before = take(scope)
            actions, _ = draw_valid_steps(data, spec, before, umask=umask, enforce_permissions=default_enforce_permissions())
            assume(actions)
            plan = {"actions": [a.to_dict() for a in actions]}
            outside = outside_state(base)

            ops = CrashSimOps(crash_at=crash_at, torn_bytes=torn)
            engine = Engine(scope, str(base / "state"), ops=ops, ids=ids_from(1), clock=itertools.count(10 ** 18, 1000).__next__)
            ops.arm()
            crashed = False
            try:
                engine.apply(plan)
            except SimulatedCrash:
                crashed = True
            ops.disarm()
            event("crashed during apply" if crashed else "no crash (point beyond the end)")
            event(f"{'torn write' if (crashed and torn is not None and ops.trace and ops.trace[-1] == 'append(torn)') else 'clean stop'}")
            if engine.journal._fd is not None:
                engine.journal.close()                      # the process is gone: its descriptors and locks with it
            scope.close()
            scope = None

            scope2 = Scope(root, mode=mode)
            engine2 = Engine(scope2, str(base / "state"), ids=ids_from(1000), clock=itertools.count(2 * 10 ** 18, 1000).__next__)
            assert engine2.last_recovery.needs_attention == (), engine2.last_recovery
            assert not engine2.plans() or all(s.status in ("failed", "applied", "aborted") for s in engine2.plans().values()), \
                {p: s.status for p, s in engine2.plans().items()}
            assert litter(base) == [] and engine2.vault.orphans() == []
            assert verify_journal(str(base / "state")).ok

            result = engine2.undo()
            assert result.status in ("undone", "noop"), result
            assert not before.diff(take(scope2), "E3"), f"crash before disk operation {crash_at}: scope not restored: {before.diff(take(scope2), 'E3')}"
            assert result.status == "noop" or result.fully_restored, (result.level, result.reason)
            assert engine2.vault.items() == [] and litter(base) == []
            assert outside_state(base) == outside
        finally:
            os.umask(old_umask)
            for closer in (engine and engine.close, engine2 and engine2.close, scope and scope.close, scope2 and scope2.close):
                if closer:
                    try:
                        closer()
                    except Exception:
                        pass
            make_removable(root)
