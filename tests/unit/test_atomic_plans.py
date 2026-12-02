"""T8: atomic plans (R4). A step that fails during execution rolls back the earlier steps to E3 and reports the failing step.
Written before the code. Uses tests/fault_ops.py: exactly one effect call fails with an I/O error, then the disk behaves again."""
import os
import shutil
import sys

import pytest

from bones.journal import verify_journal
from tests.crash_world import build_world, make_engine
from tests.fault_ops import FaultOps
from tests.fs_helpers import outside_state
from bones.fsstate import take

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


def plan(*actions):
    return {"actions": list(actions)}


MKDIR = {"op": "mkdir", "path": "archive"}
MOVE = {"op": "move", "src": "top.txt", "dst": "docs/top.txt"}
TRASH_DOCS = {"op": "trash", "path": "docs"}
TRASH_PHOTOS = {"op": "trash", "path": "photos"}
COPY = {"op": "copy", "src": "docs/a.txt", "dst": "docs/a-copy.txt"}
CHMOD = {"op": "chmod", "path": "docs/b.txt", "mode": "0600"}
THREE = plan(MKDIR, MOVE, CHMOD)


@pytest.fixture
def world(tmp_path):
    build_world(tmp_path)
    return tmp_path


def run_with_failure(base, the_plan, fail_at, **engine_kw):
    ops = FaultOps(fail_at=fail_at, on_fail=engine_kw.pop("on_fail", None))
    scope, engine = make_engine(base, ops, **engine_kw)
    before = take(scope)
    ops.arm()
    result = engine.apply(the_plan)
    ops.disarm()
    return scope, engine, ops, before, result


def test_a_failing_step_rolls_the_earlier_steps_back_to_e3_and_reports_it(world):
    # call 0 = mkdir (step 0), call 1 = rename (step 1), call 2 = chmod (step 2): fail the chmod
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=2)
    assert ops.fired_in == "chmod_at"
    assert result.status == "aborted" and result.failed_step == 2 and "Input/output" in result.error
    assert result.rolled_back and result.level == "E3"
    assert before.diff(take(scope), "E3") == []
    kinds = [r.kind for r in verify_journal(str(world / "state")).records]
    assert kinds == ["plan_begin", "intent", "done", "intent", "done", "intent", "step_failed", "recovered", "undone", "undone", "plan_aborted"], kinds
    aborted = verify_journal(str(world / "state")).records[-1].data
    assert aborted["failed_step"] == 2 and aborted["rolled_back"] is True and aborted["level"] == "E3"


def test_a_failure_in_the_first_step_has_nothing_to_roll_back(world):
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=0)
    assert result.status == "aborted" and result.failed_step == 0 and result.rolled_back and result.level == "E3"
    assert before.diff(take(scope), "E3") == []


def test_an_aborted_plan_is_finished_business_new_plans_are_accepted_and_undo_leaves_it_alone(world):
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=1)
    assert engine.undo().status == "noop"
    assert engine.apply(plan(MKDIR)).status == "applied"
    assert engine.undo().fully_restored
    assert before.diff(take(scope), "E3") == []


def test_a_failure_in_the_middle_of_removing_a_folder_is_rolled_back_from_the_vault(world):
    # trash docs: the removal unlinks a.txt then b.txt; fail the SECOND unlink (call index depends on the vault copy's own calls)
    probe_ops = FaultOps()
    scope, engine = make_engine(world, probe_ops)
    probe_ops.arm()
    engine.apply(plan(MKDIR, TRASH_DOCS))
    total = probe_ops.calls
    engine.close()
    scope.close()
    shutil.rmtree(world)
    world.mkdir()
    build_world(world)
    # find the call index of the second unlink by failing every call index in turn and picking those that fail in unlink_at
    hits = []
    for k in range(total):
        base = world.parent / f"find{k}"
        base.mkdir()
        build_world(base)
        ops = FaultOps(fail_at=k)
        s, e = make_engine(base, ops)
        ops.arm()
        e.apply(plan(MKDIR, TRASH_DOCS))
        hits.append((k, ops.fired_in))
        e.close()
        s.close()
        shutil.rmtree(base)
    unlinks = [k for k, name in hits if name == "unlink_at"]
    assert len(unlinks) >= 2
    scope, engine, ops, before, result = run_with_failure(world, plan(MKDIR, TRASH_DOCS), fail_at=unlinks[1])
    assert ops.fired_in == "unlink_at"
    assert result.status == "aborted" and result.failed_step == 1 and result.level == "E3" and result.rolled_back
    assert before.diff(take(scope), "E3") == [] and engine.vault.items() == []
    assert (world / "tree" / "docs" / "a.txt").read_text() == "alpha" and (world / "tree" / "docs" / "b.txt").read_text() == "beta"


def test_a_failure_right_after_a_copy_wrote_its_content_is_rolled_back(world):
    probe = FaultOps()
    scope, engine = make_engine(world, probe)
    probe.arm()
    engine.apply(plan(COPY))
    engine.close()
    scope.close()
    names = None
    for k in range(probe.calls):
        base = world.parent / f"c{k}"
        base.mkdir()
        build_world(base)
        s, e, ops, before, result = run_with_failure(base, plan(COPY), fail_at=k)
        try:
            assert result.status == "aborted" and result.level == "E3", (k, ops.fired_in, result)
            assert before.diff(take(s), "E3") == [], (k, ops.fired_in)
            assert not (base / "tree" / "docs" / "a-copy.txt").exists()
        finally:
            e.close()
            s.close()
            shutil.rmtree(base)


def test_every_effect_call_of_a_three_step_plan_can_fail_and_the_plan_still_ends_at_e3(world):
    probe = FaultOps()
    scope, engine = make_engine(world, probe)
    probe.arm()
    engine.apply(plan(MKDIR, TRASH_PHOTOS, COPY, CHMOD))
    total = probe.calls
    engine.close()
    scope.close()
    assert total >= 10
    for k in range(total):
        base = world.parent / f"e{k}"
        base.mkdir()
        build_world(base)
        outside = outside_state(base)
        s, e, ops, before, result = run_with_failure(base, plan(MKDIR, TRASH_PHOTOS, COPY, CHMOD), fail_at=k)
        try:
            assert ops.fired, k
            assert result.status == "aborted" and result.rolled_back and result.level == "E3", (k, ops.fired_in, result)
            assert before.diff(take(s), "E3") == [], (k, ops.fired_in, before.diff(take(s), "E3"))
            assert e.vault.items() == [] and e.vault.orphans() == [], (k, ops.fired_in)
            assert verify_journal(str(base / "state")).ok and outside_state(base) == outside
        finally:
            e.close()
            s.close()
            shutil.rmtree(base)


def test_if_someone_edits_the_disk_while_the_rollback_would_run_the_edit_is_kept_and_the_plan_is_not_called_aborted(world):
    def somebody_edits():
        (world / "tree" / "docs" / "top.txt").write_text("edited by the user while the plan was failing")

    # MKDIR (call 0), MOVE (call 1), CHMOD (call 2) fails; at that moment the user edits the moved file
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=2, on_fail=somebody_edits)
    assert result.status == "failed" and result.failed_step == 2 and not result.rolled_back
    assert (world / "tree" / "docs" / "top.txt").read_text() == "edited by the user while the plan was failing"
    kinds = [r.kind for r in verify_journal(str(world / "state")).records]
    assert "conflict" in kinds and "plan_aborted" not in kinds
    assert result.level != "E3"
    undone = engine.undo()                                   # the plan is still undoable by hand, and still blocked by the same conflict
    assert undone.status == "blocked"


def test_rollback_can_be_switched_off_and_the_plan_can_then_be_undone_by_hand(world):
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=2, rollback_on_failure=False)
    assert result.status == "failed" and result.failed_step == 2 and not result.rolled_back
    assert (world / "tree" / "archive").is_dir()
    assert engine.undo().status == "undone" and before.diff(take(scope), "E3") == []


def test_a_plan_rejected_up_front_is_not_an_aborted_plan(world):
    from bones.errors import Rejected
    ops = FaultOps()
    scope, engine = make_engine(world, ops)
    with pytest.raises(Rejected):
        engine.apply(plan(MKDIR, {"op": "move", "src": "missing", "dst": "x"}))
    assert verify_journal(str(world / "state")).count == 0


def test_the_failure_text_reaches_the_caller_without_a_traceback(world):
    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=0)
    assert isinstance(result.error, str) and "Input/output error" in result.error and "Traceback" not in result.error


def test_a_rollback_that_ends_below_e3_says_so_and_does_not_claim_success(world):
    """R7/R9: never claim full restoration without verification. Somebody touches an unrelated file while the plan is failing:
    the rollback itself works, but the scope is no longer what it was before the plan."""
    def somebody_adds_a_file():
        (world / "tree" / "someone-elses.txt").write_text("not ours")

    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=2, on_fail=somebody_adds_a_file)
    assert result.status == "aborted" and result.failed_step == 2
    assert result.level is None and result.rolled_back is False
    assert result.reason and "someone-elses.txt" in result.reason
    aborted = verify_journal(str(world / "state")).records[-1]
    assert aborted.kind == "plan_aborted" and aborted.data["rolled_back"] is False and aborted.data["level"] is None
    assert (world / "tree" / "someone-elses.txt").read_text() == "not ours"


def test_a_rollback_that_only_misses_a_modification_time_reports_e2(world):
    def somebody_touches_the_file():
        os.utime(world / "tree" / "photos" / "p.jpg", ns=(5, 5))

    scope, engine, ops, before, result = run_with_failure(world, THREE, fail_at=2, on_fail=somebody_touches_the_file)
    assert result.status == "aborted" and result.level == "E2" and result.rolled_back is False
    assert "E3" in result.reason and "p.jpg" in result.reason
