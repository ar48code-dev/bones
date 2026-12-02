"""Property P4 (R4): a plan with a failing step is rolled back to E3, and the failing step is reported.

Random hostile trees (symlinks, long names, Unicode, odd modes), random plans the simulator accepts, one injected I/O error at a
random effect call (mkdir, rename, create, chmod, unlink, rmdir, symlink, utime) of `apply`, a random umask. Whenever the failure
fires, the plan must end `aborted`, with the failing step named, the rollback verified at E3, the scope equal to the pre-plan
snapshot, the vault empty, the journal valid, nothing outside the scope changed. If the injected call is never reached (the
plan needs fewer calls), the plan must simply be applied and then undo to E3."""
import itertools
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import assume, event, given, strategies as st

from bones.engine import Engine
from bones.fsstate import take
from bones.journal import verify_journal
from bones.scope import Scope, kernel_mode_available
from bones.simulate import default_enforce_permissions
from tests.crash_world import litter
from tests.fault_ops import FaultOps
from tests.fs_helpers import UMASKS, build, draw_valid_steps, make_removable, outside_state, readable_tree_specs

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


@given(spec=readable_tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES), fail_at=st.integers(0, 14))
def test_p4_a_failing_step_rolls_the_plan_back_to_e3(spec, data, umask, mode, fail_at):
    with tempfile.TemporaryDirectory(prefix="bones-p4-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        old_umask = os.umask(umask)
        scope = engine = None
        try:
            scope = Scope(root, mode=mode)
            before = take(scope)
            actions, _ = draw_valid_steps(data, spec, before, umask=umask, enforce_permissions=default_enforce_permissions())
            assume(actions)
            plan = {"actions": [a.to_dict() for a in actions]}
            outside = outside_state(base)
            ops = FaultOps(fail_at=fail_at)
            engine = Engine(scope, str(base / "state"), ops=ops, ids=lambda n=itertools.count(1): f"{next(n):032x}",
                            clock=itertools.count(10 ** 18, 1000).__next__)
            ops.arm()
            result = engine.apply(plan)
            ops.disarm()

            if ops.fired:
                event(f"failure injected in {ops.fired_in}")
                assert result.status == "aborted", f"expected a rollback, got {result}"
                assert result.failed_step is not None and 0 <= result.failed_step < len(plan["actions"])
                assert result.rolled_back and result.level == "E3", (result.level, result.reason)
                assert not before.diff(take(scope), "E3"), f"rollback left differences: {before.diff(take(scope), 'E3')}"
                assert engine.vault.items() == [] and engine.vault.orphans() == [] and litter(base) == []
                kinds = [r.kind for r in verify_journal(str(base / "state")).records]
                assert kinds[-1] == "plan_aborted" and "step_failed" in kinds
                assert engine.undo().status == "noop", "an aborted plan has nothing left to undo"
            else:
                event("injected call never reached")
                assert result.status == "applied"
                assert engine.undo().fully_restored and not before.diff(take(scope), "E3")
            assert verify_journal(str(base / "state")).ok
            assert outside_state(base) == outside
        finally:
            os.umask(old_umask)
            for closer in (engine and engine.close, scope and scope.close):
                if closer:
                    try:
                        closer()
                    except Exception:
                        pass
            make_removable(root)
