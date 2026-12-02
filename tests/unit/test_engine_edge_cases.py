"""T6 edge cases: trees the engine cannot snapshot, bad ids, odd plans. Everything here must refuse cleanly (named rule, nothing changed)."""
import os
import sys

import pytest

from bones.engine import Engine
from bones.errors import Rejected
from bones.fsstate import take
from bones.journal import verify_journal
from bones.scope import Scope
from tests.unit.test_engine import make_world, plan

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MKDIR = {"op": "mkdir", "path": "fresh"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything, so there is no unreadable file to find")
def test_an_unreadable_file_makes_the_whole_plan_rejected_with_a_named_rule(tmp_path):
    root, scope, engine = make_world(tmp_path)
    os.chmod(root / "top.txt", 0o000)
    try:
        with pytest.raises(Rejected) as excinfo:
            engine.apply(plan(MKDIR))
        assert excinfo.value.rule == "R3.unreadable" and "top.txt" in excinfo.value.message
        assert not (root / "fresh").exists() and verify_journal(str(tmp_path / "state")).count == 0
    finally:
        os.chmod(root / "top.txt", 0o600)


def test_a_special_file_in_the_scope_makes_the_plan_rejected(tmp_path):
    root, scope, engine = make_world(tmp_path)
    os.mkfifo(root / "pipe")
    with pytest.raises(Rejected) as excinfo:
        engine.apply(plan(MKDIR))
    assert excinfo.value.rule == "R3.unsupported_object" and not (root / "fresh").exists()


@pytest.mark.parametrize("bad", ["", "XYZ", "../x", "a/b", "g" * 32, "A" * 32, "1" * 7, "1" * 65])
def test_a_bad_plan_id_is_rejected_before_anything_changes(tmp_path, bad):
    root, scope, engine = make_world(tmp_path)
    with pytest.raises(Rejected) as excinfo:
        engine.apply(plan(MKDIR), plan_id=bad)
    assert excinfo.value.rule == "R1.bad_plan_id" and not (root / "fresh").exists()


def test_an_explicit_plan_id_is_used(tmp_path):
    root, scope, engine = make_world(tmp_path)
    assert engine.apply(plan(MKDIR), plan_id="abcdef0123456789").plan_id == "abcdef0123456789"
    assert engine.undo("abcdef0123456789").status == "undone"


def test_two_plans_in_a_row_can_be_undone_latest_first(tmp_path):
    root, scope, engine = make_world(tmp_path)
    before = take(scope)
    a = engine.apply(plan(MKDIR)).plan_id
    b = engine.apply(plan({"op": "move", "src": "fresh", "dst": "docs/fresh"})).plan_id
    assert engine.undo().plan_id == b and engine.undo().plan_id == a
    assert before.diff(take(scope), "E3") == []


def test_an_unfinished_plan_blocks_new_plans_until_it_is_recovered(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.journal.append("plan_begin", {"plan_id": "aa" * 8, "intent": "", "planner": "", "steps": 1, "plan_sha256": "0" * 64,
                                         "pre_snapshot": {"file": "x", "sha256": "0" * 64, "entries": 0}, "vault_bytes": 0, "umask": 18})
    from bones.errors import Conflict
    with pytest.raises(Conflict):
        engine.apply(plan(MKDIR))
    with pytest.raises(Conflict):
        engine.undo()


def test_missing_pre_snapshot_is_reported_not_trusted(tmp_path):
    root, scope, engine = make_world(tmp_path)
    applied = engine.apply(plan(MKDIR))
    os.remove(tmp_path / "state" / "snapshots" / f"{applied.plan_id}.pre.json")
    result = engine.undo()
    assert result.status == "undone" and result.level is None and not result.fully_restored and "damaged" in result.reason


def test_a_tampered_pre_snapshot_is_not_trusted(tmp_path):
    root, scope, engine = make_world(tmp_path)
    applied = engine.apply(plan(MKDIR))
    path = tmp_path / "state" / "snapshots" / f"{applied.plan_id}.pre.json"
    path.write_bytes(path.read_bytes().replace(b"top.txt", b"top.tx_"))
    result = engine.undo()
    assert result.level is None and not result.fully_restored


def test_apply_after_a_failed_plan_is_allowed_once_it_is_undone(tmp_path):
    """The manual path, with automatic rollback switched off (see tests/unit/test_atomic_plans.py for the default)."""
    root, scope, engine = make_world(tmp_path, rollback_on_failure=False)

    class Flaky(type(engine.ops)):
        def mkdir_at(self, dir_fd, name, mode=0o777):
            raise OSError(28, "No space left on device")

    original = engine.ops.__class__
    engine.ops.__class__ = Flaky
    assert engine.apply(plan(MKDIR)).status == "failed"
    engine.ops.__class__ = original
    assert engine.undo().status == "undone"
    assert engine.apply(plan(MKDIR)).status == "applied"
