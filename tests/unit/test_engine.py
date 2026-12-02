"""T6: the engine (R4-R9, R14, R29): validate -> simulate -> journal intent -> apply -> journal done; undo LIFO with conflicts.
Protocol and journal vocabulary: design.md "Journal record kinds and the engine's protocol"."""
import itertools
import os
import sys

import pytest

from bones.engine import Engine
from bones.errors import Conflict, Rejected
from bones.fsstate import take
from bones.journal import verify_journal
from bones.scope import Scope, kernel_mode_available
from tests.fs_helpers import outside_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = ["fdwalk", pytest.param("kernel", marks=pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available"))]


def counter_ids():
    n = itertools.count(1)
    return lambda: f"{next(n):032x}"


def make_world(tmp_path, mode="fdwalk", umask=None, **engine_kw):
    base = tmp_path
    root = base / "tree"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs" / "a.txt").write_text("alpha")
    (root / "docs" / "b.txt").write_text("beta")
    (root / "photos").mkdir()
    (root / "photos" / "p.jpg").write_bytes(b"\xff\xd8jpeg")
    (root / "top.txt").write_text("top")
    for rel, bits in [("top.txt", 0o640), ("docs/a.txt", 0o644), ("docs/b.txt", 0o644), ("photos/p.jpg", 0o644)]:
        os.chmod(root / rel, bits)   # explicit, so the tests do not depend on the umask of the machine
    for rel in ("docs", "photos"):
        os.chmod(root / rel, 0o755)
    os.symlink("docs/a.txt", root / "alias")
    for sibling in ("tree2", "outside"):
        (base / sibling).mkdir()
        (base / sibling / "secret.txt").write_text("secret")
    # distinct, old modification times so that "restored" cannot be an accident of the clock
    for rel, ns in [("docs/a.txt", 1_500_000_000_000_000_001), ("docs/b.txt", 1_500_000_000_000_000_002), ("docs", 1_400_000_000_000_000_003),
                    ("photos", 1_400_000_000_000_000_004), ("photos/p.jpg", 1_500_000_000_000_000_005), ("top.txt", 1_500_000_000_000_000_006)]:
        os.utime(root / rel, ns=(ns, ns))
    os.utime(root, ns=(1_300_000_000_000_000_007, 1_300_000_000_000_000_007))
    if umask is not None:
        os.umask(umask)   # after the tree exists: the engine's own state must not depend on it
    scope = Scope(root, mode=mode)
    engine = Engine(scope, str(base / "state"), ids=counter_ids(), clock=itertools.count(10 ** 18, 1000).__next__, **engine_kw)
    return root, scope, engine


def plan(*actions, **meta):
    return {"actions": list(actions), **meta}


MOVE = {"op": "move", "src": "top.txt", "dst": "docs/top.txt"}
MKDIR = {"op": "mkdir", "path": "archive"}
TRASH = {"op": "trash", "path": "photos"}
COPY = {"op": "copy", "src": "docs/a.txt", "dst": "docs/a-copy.txt"}
CHMOD = {"op": "chmod", "path": "docs/b.txt", "mode": "0600"}


@pytest.mark.parametrize("mode", MODES)
def test_apply_then_undo_restores_the_scope_at_e3(tmp_path, mode):
    root, scope, engine = make_world(tmp_path, mode)
    before = take(scope)
    result = engine.apply(plan(MKDIR, MOVE, TRASH, COPY, CHMOD))
    assert result.status == "applied" and result.steps_done == 5
    assert not (root / "photos").exists() and (root / "docs" / "top.txt").exists() and (root / "archive").is_dir()
    assert oct(os.stat(root / "docs" / "b.txt").st_mode & 0o777) == "0o600"
    undone = engine.undo()
    assert undone.status == "undone" and undone.level == "E3" and undone.fully_restored and undone.reason is None
    assert before.diff(take(scope), "E3") == []
    assert [s.result for s in undone.steps] == ["undone"] * 5
    assert [s.step for s in undone.steps] == [4, 3, 2, 1, 0], "undo must run last-in-first-out"


def test_the_journal_records_every_phase_in_order_and_verifies(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR, MOVE, intent="tidy", planner="rules"))
    engine.undo()
    kinds = [r.kind for r in verify_journal(str(tmp_path / "state")).records]
    assert kinds == ["plan_begin", "intent", "done", "intent", "done", "plan_end", "undo_begin", "undone", "undone", "undo_end"]
    assert verify_journal(str(tmp_path / "state")).ok
    first = verify_journal(str(tmp_path / "state")).records[0]
    assert first.data["intent"] == "tidy" and first.data["planner"] == "rules" and first.data["steps"] == 2


def test_inverse_information_is_in_the_journal_before_the_effect(tmp_path):
    """R5: at the moment the effect runs, the intent record (old mode, vault id, touched folder mtimes) is already durable."""
    root, scope, engine = make_world(tmp_path)
    seen = []

    class Spy(type(engine.ops)):
        def chmod_at(self, dir_fd, name, mode):
            recs = verify_journal(str(tmp_path / "state")).records
            seen.append([(r.kind, r.data.get("old_mode")) for r in recs])
            return super().chmod_at(dir_fd, name, mode)

    engine.ops.__class__ = Spy
    engine.apply(plan(CHMOD))
    assert seen and seen[0][-1] == ("intent", 0o644), seen


def test_intent_carries_touched_folder_mtimes_and_the_vault_id(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(TRASH))
    intent = next(r for r in verify_journal(str(tmp_path / "state")).records if r.kind == "intent")
    assert intent.data["touched_dirs"] == {".": 1_300_000_000_000_000_007}
    assert len(intent.data["vault_id"]) == 32 and intent.data["op"] == "trash"


def test_a_plan_the_simulator_rejects_changes_nothing_and_names_step_and_rule(tmp_path):
    root, scope, engine = make_world(tmp_path)
    before, outside = take(scope), outside_state(tmp_path)
    bad = plan(MKDIR, {"op": "move", "src": "top.txt", "dst": "../tree2/evil"}, TRASH)
    with pytest.raises(Rejected) as excinfo:
        engine.apply(bad)
    assert excinfo.value.rule == "R2.escapes_scope" and excinfo.value.step == 1
    assert before.diff(take(scope), "E3") == [] and outside_state(tmp_path) == outside
    assert verify_journal(str(tmp_path / "state")).count == 0, "a rejected plan writes nothing"


def test_schema_violations_are_rejected_before_anything_is_read(tmp_path):
    root, scope, engine = make_world(tmp_path)
    for bad in (plan(), plan({"op": "shell", "command": "ls"}), {"actions": [dict(MOVE, extra=1)]}, "not a plan"):
        with pytest.raises(Rejected):
            engine.apply(bad)
    assert verify_journal(str(tmp_path / "state")).count == 0


def test_vault_capacity_is_checked_before_anything_changes(tmp_path):
    root, scope, engine = make_world(tmp_path, vault_max_bytes=3)
    before = take(scope)
    with pytest.raises(Rejected) as excinfo:
        engine.apply(plan(MKDIR, TRASH))
    assert excinfo.value.rule == "R12.vault_capacity"
    assert before.diff(take(scope), "E3") == [] and verify_journal(str(tmp_path / "state")).count == 0


def test_trash_keeps_the_content_in_the_vault_until_it_is_restored(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(TRASH))
    assert engine.vault.items() and not (root / "photos").exists()
    engine.undo()
    assert (root / "photos" / "p.jpg").read_bytes() == b"\xff\xd8jpeg" and engine.vault.items() == []


def test_folder_modification_times_are_restored(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MOVE, MKDIR, TRASH))
    assert os.stat(root).st_mtime_ns != 1_300_000_000_000_000_007
    engine.undo()
    assert os.stat(root).st_mtime_ns == 1_300_000_000_000_000_007
    assert os.stat(root / "docs").st_mtime_ns == 1_400_000_000_000_000_003
    assert os.stat(root / "photos").st_mtime_ns == 1_400_000_000_000_000_004


def test_moving_a_folder_and_undoing_restores_its_own_modification_time(tmp_path):
    root, scope, engine = make_world(tmp_path)
    before = take(scope)
    engine.apply(plan({"op": "move", "src": "docs", "dst": "photos/docs"}))
    engine.undo()
    assert before.diff(take(scope), "E3") == []


# --- conflicts (R8) ----------------------------------------------------------------------------------------------------

def test_an_edit_after_the_plan_is_preserved_and_reported_as_a_conflict(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MOVE))
    (root / "docs" / "top.txt").write_text("the user edited this after the plan")
    result = engine.undo()
    assert result.status == "blocked" and not result.fully_restored
    assert result.steps[0].result == "conflict" and "changed" in result.steps[0].detail
    assert (root / "docs" / "top.txt").read_text() == "the user edited this after the plan"
    assert not (root / "top.txt").exists()
    kinds = [r.kind for r in verify_journal(str(tmp_path / "state")).records]
    assert "conflict" in kinds and kinds[-1] == "undo_end"


def test_undo_stops_at_the_first_conflict_and_keeps_earlier_steps_done(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR, MOVE, CHMOD))
    (root / "docs" / "top.txt").write_text("edited")   # blocks step 1 (move); step 2 (chmod) is undone first
    result = engine.undo()
    assert [s.result for s in result.steps] == ["undone", "conflict"] and [s.step for s in result.steps] == [2, 1]
    assert oct(os.stat(root / "docs" / "b.txt").st_mode & 0o777) == "0o644"
    assert (root / "archive").is_dir(), "step 0 is below the conflict and is not touched"


def test_a_blocked_undo_can_be_resumed_after_the_user_resolves_the_conflict(tmp_path):
    root, scope, engine = make_world(tmp_path)
    before = take(scope)
    engine.apply(plan(MKDIR, MOVE))
    (root / "docs" / "top.txt").write_text("edited")
    assert engine.undo().status == "blocked"
    (root / "docs" / "top.txt").write_text("top")                     # the user puts the content back
    os.utime(root / "docs" / "top.txt", ns=(1_500_000_000_000_000_006,) * 2)
    os.chmod(root / "docs" / "top.txt", 0o640)
    result = engine.undo()
    assert result.status == "undone"
    assert [s.step for s in result.steps] == [1, 0] and before.diff(take(scope), "E2") == []


def test_a_new_file_in_a_folder_the_plan_created_is_a_conflict(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR))
    (root / "archive" / "mine.txt").write_text("user file")
    result = engine.undo()
    assert result.status == "blocked" and (root / "archive" / "mine.txt").read_text() == "user file"


def test_an_occupied_original_path_is_a_conflict_and_nothing_is_overwritten(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MOVE))
    (root / "top.txt").write_text("a different file now lives here")
    result = engine.undo()
    assert result.status == "blocked" and "occupied" in result.steps[0].detail
    assert (root / "top.txt").read_text() == "a different file now lives here" and (root / "docs" / "top.txt").read_text() == "top"


def test_an_occupied_path_blocks_restoring_a_trashed_folder(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(TRASH))
    (root / "photos").mkdir()
    (root / "photos" / "new.txt").write_text("user")
    result = engine.undo()
    assert result.status == "blocked" and (root / "photos" / "new.txt").read_text() == "user" and engine.vault.items()


def test_a_chmod_changed_by_the_user_is_a_conflict(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(CHMOD))
    os.chmod(root / "docs" / "b.txt", 0o755)
    assert engine.undo().status == "blocked" and oct(os.stat(root / "docs" / "b.txt").st_mode & 0o777) == "0o755"


def test_a_copy_that_was_edited_is_kept(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(COPY))
    (root / "docs" / "a-copy.txt").write_text("my own text")
    assert engine.undo().status == "blocked" and (root / "docs" / "a-copy.txt").read_text() == "my own text"


def test_a_mtime_only_change_is_not_a_conflict_but_is_reported_below_e3(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(COPY, MOVE))
    os.utime(root / "docs" / "top.txt", ns=(5, 5))     # touch: content and mode are unchanged
    result = engine.undo()
    assert result.status == "undone" and result.level == "E2" and not result.fully_restored
    assert "E3" in result.reason and "top.txt" in result.reason


def test_an_unrelated_change_elsewhere_is_reported_honestly(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR))
    (root / "unrelated.txt").write_text("someone else's file")
    result = engine.undo()
    assert result.status == "undone" and result.level is None and not result.fully_restored
    assert "unrelated.txt" in result.reason and (root / "unrelated.txt").exists()


# --- second undo (R14) and ordering (R29) ---------------------------------------------------------------------------------

def test_a_second_undo_changes_nothing_and_says_so(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR, MOVE, TRASH))
    engine.undo()
    after_first, count, outside = take(scope), verify_journal(str(tmp_path / "state")).count, outside_state(tmp_path)
    again = engine.undo()
    assert again.status == "noop" and not again.changed and "already" in again.message
    assert after_first.diff(take(scope), "E3") == [] and verify_journal(str(tmp_path / "state")).count == count
    assert outside_state(tmp_path) == outside


def test_only_the_most_recent_plan_can_be_undone(tmp_path):
    root, scope, engine = make_world(tmp_path)
    first = engine.apply(plan(MKDIR)).plan_id
    second = engine.apply(plan({"op": "mkdir", "path": "second"})).plan_id
    before = take(scope)
    with pytest.raises(Rejected) as excinfo:
        engine.undo(first)
    assert excinfo.value.rule == "R29.not_latest" and second in str(excinfo.value)
    assert before.diff(take(scope), "E3") == []
    engine.undo(second)
    engine.undo(first)
    assert not (root / "archive").exists() and not (root / "second").exists()


def test_undo_with_no_plans_is_a_noop(tmp_path):
    root, scope, engine = make_world(tmp_path)
    assert engine.undo().status == "noop"


def test_undoing_an_unknown_plan_is_rejected(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR))
    with pytest.raises(Rejected) as excinfo:
        engine.undo("f" * 32)
    assert excinfo.value.rule == "R29.unknown_plan"


def test_a_new_plan_after_an_undo_is_allowed_and_the_old_one_stays_undone(tmp_path):
    root, scope, engine = make_world(tmp_path)
    first = engine.apply(plan(MKDIR)).plan_id
    engine.undo()
    second = engine.apply(plan({"op": "mkdir", "path": "second"})).plan_id
    assert engine.undo(first).status == "noop"
    assert engine.undo().plan_id == second


# --- failure during execution, reopening, state directory -------------------------------------------------------------------

def test_a_step_that_fails_during_execution_is_journaled_and_the_plan_can_be_undone(tmp_path):
    """The manual path: with automatic rollback switched off (T8 adds it as the default), a failed plan stays undoable by hand."""
    root, scope, engine = make_world(tmp_path, rollback_on_failure=False)
    before = take(scope)

    class Flaky(type(engine.ops)):
        def mkdir_at(self, dir_fd, name, mode=0o777):
            if name == "second":
                raise OSError(28, "No space left on device")
            return super().mkdir_at(dir_fd, name, mode)

    engine.ops.__class__ = Flaky
    result = engine.apply(plan(MKDIR, {"op": "mkdir", "path": "second"}))
    assert result.status == "failed" and result.failed_step == 1 and "No space" in result.error
    kinds = [r.kind for r in verify_journal(str(tmp_path / "state")).records]
    assert kinds == ["plan_begin", "intent", "done", "intent", "step_failed"]
    assert (root / "archive").is_dir()
    undone = engine.undo()
    assert undone.status == "undone" and before.diff(take(scope), "E3") == []


def test_the_history_survives_reopening_the_engine(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR, MOVE))
    engine.journal.close()
    reopened = Engine(scope, str(tmp_path / "state"), ids=counter_ids(), clock=itertools.count(2 * 10 ** 18, 1000).__next__)
    assert reopened.undo().fully_restored
    assert not (root / "archive").exists()


def test_the_state_directory_must_be_outside_the_scope(tmp_path):
    root, scope, _ = make_world(tmp_path)
    for bad in (str(root / "state"), str(root), str(tmp_path)):
        with pytest.raises(Rejected) as excinfo:
            Engine(scope, bad)
        assert excinfo.value.rule == "R2.state_inside_scope"
    Engine(scope, str(tmp_path / "tree2-state")).journal.close()   # a sibling that merely shares a prefix is fine


def test_a_second_engine_on_the_same_state_directory_is_refused(tmp_path):
    root, scope, engine = make_world(tmp_path)
    with pytest.raises(Conflict):
        Engine(scope, str(tmp_path / "state"))


def test_every_effect_goes_through_ops(tmp_path):
    root, scope, engine = make_world(tmp_path)
    names = []

    class Spy(type(engine.ops)):
        pass

    for method in ("mkdir_at", "rename_noreplace", "copy_file_at", "chmod_at", "utime_at", "utime_fd", "remove_tree_at", "write_atomic"):
        def make(m):
            def spy(self, *a, **kw):
                names.append(m)
                return getattr(super(Spy, self), m)(*a, **kw)
            return spy
        setattr(Spy, method, make(method))
    engine.ops.__class__ = Spy
    engine.apply(plan(MKDIR, MOVE, TRASH, COPY, CHMOD))
    engine.undo()
    assert {"mkdir_at", "rename_noreplace", "copy_file_at", "chmod_at", "remove_tree_at", "write_atomic"} <= set(names)


def test_preview_predicts_without_touching_anything(tmp_path):
    root, scope, engine = make_world(tmp_path)
    before = take(scope)
    preview = engine.preview(plan(MKDIR, MOVE, TRASH))
    assert preview.ok and preview.risk_badge == "FULLY_REVERSIBLE" and preview.vault_bytes == 6
    assert before.diff(take(scope), "E3") == [] and verify_journal(str(tmp_path / "state")).count == 0
    bad = engine.preview(plan({"op": "move", "src": "missing", "dst": "x"}))
    assert not bad.ok and bad.rule == "R3.source_missing" and bad.failed_step == 0


@pytest.mark.parametrize("umask", [0o222, 0o277, 0o000, 0o777])
def test_the_runtimes_own_files_do_not_depend_on_the_umask(tmp_path, umask):
    """Found by property P1: under umask 0o222 the engine made its own snapshots/ folder read-only and failed."""
    old = os.umask(0o022)   # a normal umask while the test tree is built; make_world applies `umask` afterwards
    try:
        root, scope, engine = make_world(tmp_path, umask=umask)
        before = take(scope)
        # a plan `mkdir` obeys the umask (the simulator predicts it), so only plans that do not create folders are used here
        assert engine.apply(plan(MOVE, TRASH, COPY, CHMOD)).status == "applied"
        assert engine.undo().status == "undone"
        engine.journal.close()
        Engine(scope, str(tmp_path / "state")).journal.close()      # the journal can be reopened (its file is still writable)
        assert before.diff(take(scope), "E2") == []
        for dirpath, dirnames, filenames in os.walk(tmp_path / "state"):
            for name in dirnames:
                assert os.stat(os.path.join(dirpath, name)).st_mode & 0o700 == 0o700, name
            for name in filenames:
                assert os.stat(os.path.join(dirpath, name)).st_mode & 0o600 == 0o600, name
    finally:
        os.umask(old)


def test_a_user_who_restores_the_original_state_leaves_nothing_to_undo(tmp_path):
    """Since T7 an inverse first asks whether the disk already looks as undo would leave it. That is not a conflict: no change of
    the user's is at risk. (Found by P6 on Python 3.10: the user set a chmod'ed file back to its original mode.)"""
    root, scope, engine = make_world(tmp_path)
    before = take(scope)
    engine.apply(plan(CHMOD))
    os.chmod(root / "docs" / "b.txt", 0o644)               # the original mode, put back by hand
    result = engine.undo()
    assert result.status == "undone" and result.steps[0].result == "undone" and "already" in result.steps[0].detail
    assert before.diff(take(scope), "E2") == []


def test_a_user_who_deletes_the_folder_the_plan_made_leaves_nothing_to_undo(tmp_path):
    root, scope, engine = make_world(tmp_path)
    engine.apply(plan(MKDIR))
    os.rmdir(root / "archive")
    assert engine.undo().status == "undone"
