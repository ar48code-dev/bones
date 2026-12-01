"""Property P2 (R3): the simulator and the real executor agree on accept/reject at every step and on the final state (E2).

Why this exists: the earlier prototype's simulator rejected `..` by a different rule than its executor, and its parity
test never generated `..`, sibling-prefix paths, symlinks, long names, Unicode, existing targets or umask variation, so
the disagreement went unseen (docs/KNOWN_SEED_ISSUES.md). Here the generator DOES produce all of those, plus restrictive
permission bits, on a real disk.

Two properties:
  P2a  `Snapshot.resolve` (used by the simulator) and `Scope.resolve` (used by the executor) give the same verdict and
       the same canonical location, in every scope mode available, for random trees and random paths.
  P2b  for random trees and random plans of 1 to 4 steps, the simulator and a reference executor agree on accept or
       reject at every step, and the predicted tree equals the real tree at E2 afterwards (E1 content and E2 modes).
The reference executor (tests/reference_executor.py) is NOT the engine; it stays as an independent cross-check. The same property
against the real engine (every simulator-accepted plan executes and matches the prediction at E2) is P2c in test_engine_properties.py.
The executor lets the kernel decide wherever it can, so agreement is not just the simulator agreeing with itself.
If a modification time or an outside sibling changes, the test fails too."""
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import event, given, strategies as st

from bones.errors import Rejected
from bones.fsstate import Snapshot
from bones.scope import Scope, kernel_mode_available
from bones.simulate import default_enforce_permissions, simulate_step
from tests.fs_helpers import UMASKS, action_strategy, build, make_removable, observe, outside_state, path_strategy, tree_specs
from tests.reference_executor import try_step

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


def outcome(call):
    try:
        r = call()
        return ("accepted", r.rel, r.exists)
    except Rejected as exc:
        assert exc.rule
        return ("rejected",)


@given(spec=tree_specs(), data=st.data())
def test_p2a_snapshot_resolution_matches_scope_resolution(spec, data):
    enforce = default_enforce_permissions()
    with tempfile.TemporaryDirectory(prefix="bones-p2a-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        try:
            with Scope(root, mode="fdwalk") as probe:
                snap = observe(probe, root)
            for _ in range(4):
                path = data.draw(path_strategy(spec))
                expected = outcome(lambda: snap.resolve(path, enforce))
                for mode in MODES:
                    with Scope(root, mode=mode) as scope:
                        got = outcome(lambda: scope.resolve(path))
                    assert got == expected, f"{mode}: {path!r}: scope says {got}, snapshot says {expected}"
        finally:
            make_removable(root)


@given(spec=tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES))
def test_p2b_simulator_and_executor_agree(spec, data, umask, mode):
    enforce = default_enforce_permissions()
    with tempfile.TemporaryDirectory(prefix="bones-p2b-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        try:
            outside_before = outside_state(base)
            actions = data.draw(st.lists(action_strategy(spec), min_size=1, max_size=4))
            with Scope(root, mode=mode) as scope:
                predicted = observe(scope, root)
                old_umask = os.umask(umask)
                try:
                    for index, action in enumerate(actions):
                        real_ok, why = try_step(scope, action)
                        try:
                            predicted_next = simulate_step(predicted, action, umask=umask, enforce_permissions=enforce)
                            sim_ok, sim_rule = True, ""
                        except Rejected as exc:
                            assert exc.rule
                            sim_ok, sim_rule = False, exc.rule
                        event(f"{action.op}: {'accepted' if real_ok else 'rejected'}")
                        assert real_ok == sim_ok, (
                            f"step {index} {action}: executor {'accepted' if real_ok else 'rejected (' + why + ')'}, "
                            f"simulator {'accepted' if sim_ok else 'rejected (' + sim_rule + ')'}; umask={umask:o} mode={mode}")
                        if not sim_ok:
                            break
                        predicted = predicted_next
                finally:
                    os.umask(old_umask)
                real = observe(scope, root)
            differences = predicted.diff(real, "E2")
            assert not differences, f"predicted and real trees differ at E2 after {actions}: {differences}"
            assert outside_state(base) == outside_before, "a sibling folder outside the scope changed"
        finally:
            make_removable(root)
