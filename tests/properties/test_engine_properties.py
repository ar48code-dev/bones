"""Properties against the REAL engine (T6): P1, P2 (engine side), P6, P7.

P1  undo restores the scope at E3, verified by re-reading the whole scope (R7).
P2c every plan the simulator accepts is executed by the engine, and the real tree equals the prediction at E2 (R3).
    (Rejection parity is checked against an independent executor in test_p2_simulator_executor_parity.py: that reference
    executor stays only as a cross-check; the engine rejects exactly what the simulator rejects, by construction.)
P6  a change made by the user after the plan is preserved, and undo reports it as a conflict (R8).
P7  a second undo changes nothing: not the tree, not the vault, not the journal (R14).

The trees are the same hostile ones as in P2 (symlinks, `..`, sibling prefixes, 255-byte names, Unicode, odd modes), forced
to be readable because the engine must hash every file it snapshots; unreadable trees are rejected with `R3.unreadable`
(tested in tests/unit/test_engine_edge_cases.py)."""
import itertools
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import assume, event, given, strategies as st

from bones.engine import Engine
from bones.fsstate import read_at, signature, take
from bones.journal import verify_journal
from bones.scope import Scope, kernel_mode_available
from bones.simulate import default_enforce_permissions
from tests.fs_helpers import UMASKS, build, draw_valid_steps, make_removable, outside_state, readable_tree_specs

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


def counter(prefix_width: int = 32):
    n = itertools.count(1)
    return lambda: f"{next(n):0{prefix_width}x}"


class World:
    """A random tree on a real disk, a scope and an engine; cleans up after itself."""

    def __init__(self, spec, mode, umask):
        self.tmp = tempfile.TemporaryDirectory(prefix="bones-eng-")
        self.base = Path(os.path.realpath(self.tmp.name))
        self.root = build(self.base, spec)
        self.scope = Scope(self.root, mode=mode)
        self.engine = Engine(self.scope, str(self.base / "state"), ids=counter(), clock=itertools.count(2 * 10 ** 18, 1000).__next__)
        self.umask, self.old_umask = umask, os.umask(umask)

    def close(self):
        os.umask(self.old_umask)
        self.engine.close()
        self.scope.close()
        make_removable(self.root)
        self.tmp.cleanup()


def draw_plan(data, spec, world):
    snapshot = take(world.scope)
    actions, predicted = draw_valid_steps(data, spec, snapshot, umask=world.umask, enforce_permissions=default_enforce_permissions())
    assume(actions)
    return {"actions": [a.to_dict() for a in actions]}, snapshot, predicted


@given(spec=readable_tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES))
def test_p1_undo_restores_e3_and_p2c_the_engine_matches_the_prediction(spec, data, umask, mode):
    world = World(spec, mode, umask)
    try:
        plan, before, predicted = draw_plan(data, spec, world)
        outside = outside_state(world.base)
        applied = world.engine.apply(plan)
        event(f"plan of {len(plan['actions'])} step(s): {applied.status}")
        assert applied.status == "applied", f"the simulator accepted the plan but execution failed: {applied}"
        # P2c: prediction vs reality at E2
        differences = predicted.diff(take(world.scope), "E2")
        assert not differences, f"simulator and engine disagree at E2 for {plan}: {differences}"
        # P1: undo restores E3
        undone = world.engine.undo()
        assert undone.status == "undone", f"undo did not finish: {undone}"
        assert undone.level == "E3" and undone.fully_restored, f"level {undone.level}: {undone.reason}"
        assert not before.diff(take(world.scope), "E3"), f"scope differs from the pre-plan snapshot after undo: {before.diff(take(world.scope), 'E3')}"
        assert outside_state(world.base) == outside, "something outside the scope changed"
        assert world.engine.vault.items() == [] and world.engine.vault.orphans() == [], "the vault must be empty after a full undo"
        assert verify_journal(str(world.base / "state")).ok
    finally:
        world.close()


def last_step_target(intent):
    """The path the last step left something at, and what to do to it to simulate the user's later change."""
    d = intent.data
    return d["op"], d.get("dst") or d.get("path")


@given(spec=readable_tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES))
def test_p6_a_change_after_the_plan_is_preserved_and_reported(spec, data, umask, mode):
    world = World(spec, mode, umask)
    try:
        plan, before, _ = draw_plan(data, spec, world)
        assume(world.engine.apply(plan).status == "applied")
        intents = [r for r in verify_journal(str(world.base / "state")).records if r.kind == "intent"]
        op, rel = last_step_target(intents[-1])
        target = world.root.joinpath(*(() if rel == "." else rel.split("/")))
        event(f"user changes the result of a {op}")
        outside = outside_state(world.base)

        if op == "trash":
            os.mkdir(target)                                         # the user puts something at the original path
            os.chmod(target, 0o755)
            (target / "mine.txt").write_text("the user's own file")
        elif op == "mkdir":
            os.chmod(target, 0o755)                                  # (under a restrictive umask the plan's folder is read-only)
            (target / "mine.txt").write_text("the user's own file")  # the user adds a file to the folder the plan made
        elif op == "chmod":
            # not the plan's result, and not the ORIGINAL mode either: a user who puts the original back leaves nothing to undo
            # and nothing at risk, which the engine (since T7) correctly reports as undone, not as a conflict
            avoid = {target.stat().st_mode & 0o777, intents[-1].data["old_mode"]}
            new_mode = data.draw(st.sampled_from([m for m in (0o600, 0o644, 0o755, 0o640, 0o666) if m not in avoid]))
            os.chmod(target, new_mode)
        else:                                                        # move or copy: the user edits the result
            if target.is_symlink():
                os.remove(target)
                os.symlink("somewhere-else", target)
            elif target.is_dir():
                os.chmod(target, 0o755)
                (target / "mine.txt").write_text("the user's own file")
            else:
                with open(target, "ab") as handle:
                    handle.write(b"\nthe user's edit")
        guarded = world.root.joinpath(*(() if rel == "." else rel.split("/")))
        parent_fd = os.open(guarded.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            users_version = read_at(parent_fd, guarded.name)
        finally:
            os.close(parent_fd)

        result = world.engine.undo()

        assert result.status == "blocked", f"an edited result must block the undo, got {result.status} ({result.reason})"
        assert result.steps[0].result == "conflict" and result.steps[0].step == len(plan["actions"]) - 1
        assert len(result.steps) == 1, "the conflict is on the last step, which undo meets first: nothing else may be undone"
        assert {r.data.get("step") for r in verify_journal(str(world.base / "state")).records if r.kind == "undone"} == set(), \
            "no step may be journaled as undone after a conflict on the first one"
        assert not result.fully_restored, "a blocked undo must never claim full restoration (R9)"
        measured = before.achieved_level(take(world.scope))      # independent re-measurement against the pre-plan snapshot
        assert result.level == measured, f"the engine reported {result.level!r} but the scope matches the pre-plan snapshot at {measured!r}"
        assert (result.level == "E3") == (result.reason is None), "a reason is given exactly when the level is below E3"
        parent_fd = os.open(guarded.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            after = read_at(parent_fd, guarded.name)
        finally:
            os.close(parent_fd)
        assert after is not None and users_version is not None, "the user's change disappeared"
        assert signature(after) == signature(users_version), "the user's change was modified by the undo"
        assert any(r.kind == "conflict" for r in verify_journal(str(world.base / "state")).records)
        assert outside_state(world.base) == outside
    finally:
        world.close()


@given(spec=readable_tree_specs(), data=st.data(), umask=st.sampled_from(UMASKS), mode=st.sampled_from(MODES), repeats=st.integers(1, 3))
def test_p7_a_second_undo_changes_nothing(spec, data, umask, mode, repeats):
    world = World(spec, mode, umask)
    try:
        plan, _, _ = draw_plan(data, spec, world)
        assume(world.engine.apply(plan).status == "applied")
        assert world.engine.undo().status == "undone"
        tree = take(world.scope)
        journal_count = verify_journal(str(world.base / "state")).count
        vault, outside = world.engine.vault.items(), outside_state(world.base)
        for _ in range(repeats):
            again = world.engine.undo()
            assert again.status == "noop" and not again.changed and "already" in again.message
        assert not tree.diff(take(world.scope), "E3"), "a second undo changed the scope"
        assert verify_journal(str(world.base / "state")).count == journal_count, "a second undo wrote to the journal"
        assert world.engine.vault.items() == vault and outside_state(world.base) == outside
    finally:
        world.close()
