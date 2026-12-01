"""T7: crash recovery (R6). Written before the code. All results are "against our disk model, not real hardware".

On start the engine must: repair a torn journal tail, decide whether the last unfinished step took effect (finish it or
discard it), remove orphaned half-written vault copies and stray temporary files, resume an interrupted undo, and refuse
new plans until all of that is done. Afterwards undo must restore E3 (or report a conflict)."""
import os
import sys

import pytest

from bones.errors import Conflict
from bones.journal import verify_journal
from bones.engine import replay
from tests.crash_world import (SimulatedCrash, build_world, crash_apply, dry_run, index_of, litter, make_engine, restart,
                               state_is_clean, take)
from tests.fs_helpers import outside_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


def plan(*actions):
    return {"actions": list(actions)}


MKDIR = {"op": "mkdir", "path": "archive"}
MOVE = {"op": "move", "src": "top.txt", "dst": "docs/top.txt"}
TRASH_DOCS = {"op": "trash", "path": "docs"}
TRASH_PHOTOS = {"op": "trash", "path": "photos"}
COPY = {"op": "copy", "src": "docs/a.txt", "dst": "docs/a-copy.txt"}
CHMOD = {"op": "chmod", "path": "docs/b.txt", "mode": "0600"}
EVERY_OP = plan(MKDIR, MOVE, TRASH_PHOTOS, COPY, CHMOD)


@pytest.fixture
def world(tmp_path):
    root = build_world(tmp_path)
    return tmp_path, root


def statuses(engine):
    return {pid: s.status for pid, s in engine.plans().items()}


def undo_and_check(base, engine, before):
    assert engine.recover().needs_attention == (), "recovery must be finished before the check"
    result = engine.undo()
    assert result.status in ("undone", "noop"), result
    assert result.fully_restored or result.status == "noop", (result.level, result.reason)
    assert before.diff(take(engine.scope), "E3") == []
    assert state_is_clean(base, engine) == []
    assert engine.vault.items() == []


def test_every_disk_mutation_is_a_countable_crash_point(world):
    base, root = world
    trace, count = dry_run(base, EVERY_OP)
    assert count == len(trace) > 40
    assert {"append", "fsync", "fsync_dir", "mkdir_at", "rename_noreplace", "create_at", "chmod_at", "unlink_at", "rmdir_at",
            "rename_path", "open_trunc"} <= set(trace)


def test_a_crash_before_anything_is_written_leaves_nothing_to_recover(world):
    base, root = world
    before = take(__import__("bones.scope", fromlist=["Scope"]).Scope(root))
    crash_apply(base, plan(MKDIR), crash_at=0)
    scope, engine = restart(base)
    assert engine.plans() == {} and before.diff(take(scope), "E3") == []
    assert engine.undo().status == "noop"
    assert engine.apply(plan(MKDIR)).status == "applied"


@pytest.mark.parametrize("name,one_action", [("mkdir", MKDIR), ("move", MOVE), ("trash", TRASH_DOCS), ("copy", COPY), ("chmod", CHMOD)])
def test_a_crash_at_every_disk_operation_of_a_single_step_recovers_and_undoes_to_e3(tmp_path, name, one_action):
    import shutil
    probe = tmp_path / "probe"
    probe.mkdir()
    build_world(probe)
    _, count = dry_run(probe, plan(one_action))
    shutil.rmtree(probe, ignore_errors=True)
    outside_ok = None
    for k in range(count + 1):        # k == count means "crashed right after the last operation"
        base = tmp_path / f"run{k}"
        base.mkdir()
        root = build_world(base)
        scope0, e0 = make_engine(base)
        before = take(scope0)
        e0.close()
        scope0.close()
        os.rmdir(base / "state") if False else None
        outside_ok = outside_state(base)
        # a fresh state dir for the crashing run: the probe engine above only created an empty journal
        crash_apply(base, plan(one_action), crash_at=k)
        scope, engine = restart(base)
        try:
            undo_and_check(base, engine, before)
            assert outside_state(base) == outside_ok
        except AssertionError as exc:
            raise AssertionError(f"{name}: crash before disk operation {k} of {count}: {exc}") from None
        finally:
            engine.close()
            scope.close()


def test_a_crash_after_the_effect_but_before_done_is_finished_by_recovery(world):
    base, root = world
    trace, _ = dry_run(base, plan(MOVE))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    # the rename is the effect; crash on the very next operation (the parent fsync), before `done` is journaled
    crash_apply(base, plan(MOVE), crash_at=index_of(trace, "rename_noreplace") + 1)
    assert (base / "tree" / "docs" / "top.txt").exists() and not (base / "tree" / "top.txt").exists()
    scope, engine = restart(base)
    kinds = [r.kind for r in verify_journal(str(base / "state")).records]
    assert kinds == ["plan_begin", "intent", "done", "recovered"], kinds
    rec = verify_journal(str(base / "state")).records[-1]
    assert rec.data["action"] == "finished" and rec.data["step"] == 0
    assert list(statuses(engine).values()) == ["failed"]
    assert engine.undo().fully_restored and (base / "tree" / "top.txt").exists()


def test_a_crash_after_the_intent_but_before_the_effect_is_discarded(world):
    base, root = world
    trace, _ = dry_run(base, plan(MOVE))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    crash_apply(base, plan(MOVE), crash_at=index_of(trace, "rename_noreplace"))
    assert (base / "tree" / "top.txt").exists()
    scope, engine = restart(base)
    rec = verify_journal(str(base / "state")).records[-1]
    assert rec.kind == "recovered" and rec.data["action"] == "discarded" and rec.data["step"] == 0
    assert engine.undo().status == "undone" and (base / "tree" / "top.txt").exists()


def test_a_crash_after_the_vault_copy_but_before_removal_discards_the_copy(world):
    base, root = world
    trace, _ = dry_run(base, plan(TRASH_DOCS))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    # the first unlink after the vault was committed is the first removal from the scope
    crash_apply(base, plan(TRASH_DOCS), crash_at=index_of(trace, "unlink_at", nth=index_of(trace, "unlink_at") and 0) if False else
                [i for i, op in enumerate(trace) if op == "rename_noreplace"][-1] + 1)
    assert (base / "tree" / "docs" / "a.txt").exists(), "nothing was removed yet"
    scope, engine = restart(base)
    assert (base / "tree" / "docs" / "a.txt").read_text() == "alpha" and engine.vault.items() == []
    assert verify_journal(str(base / "state")).records[-1].data["action"] == "discarded"


def test_a_crash_in_the_middle_of_removing_the_original_is_finished_and_undo_restores_everything(world):
    base, root = world
    trace, _ = dry_run(base, plan(TRASH_DOCS))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    scope0, e0 = make_engine(base)
    before = take(scope0)
    e0.close()
    scope0.close()
    first_unlink = [i for i, op in enumerate(trace) if op == "unlink_at"][0]
    crash_apply(base, plan(TRASH_DOCS), crash_at=first_unlink + 1)       # one file removed, one still there
    partial = sorted(os.listdir(base / "tree" / "docs"))
    assert len(partial) == 1, partial
    scope, engine = restart(base)
    assert not (base / "tree" / "docs").exists(), "recovery completes the removal the vault copy already covers"
    assert verify_journal(str(base / "state")).records[-1].data["action"] == "finished"
    result = engine.undo()
    assert result.fully_restored and before.diff(take(scope), "E3") == []


def test_a_half_copied_destination_file_is_removed(world):
    base, root = world
    trace, _ = dry_run(base, plan(COPY))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    first_content_append = next(i for i, op in enumerate(trace) if op == "append" and i > index_of(trace, "create_at"))
    crash_apply(base, plan(COPY), crash_at=first_content_append, torn=2)  # the copy's content is cut after 2 bytes
    partial = base / "tree" / "docs" / "a-copy.txt"
    assert partial.exists() and partial.read_bytes() == b"al"
    scope, engine = restart(base)
    assert not partial.exists()
    assert engine.undo().status == "undone"


def test_a_torn_journal_record_is_dropped_on_restart(world):
    base, root = world
    trace, _ = dry_run(base, plan(MKDIR))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    appends = [i for i, op in enumerate(trace) if op == "append"]
    # appends: 0 snapshot file, 1 plan_begin, 2 its anchor, 3 the `intent` record (cut after 7 bytes here)
    crash_apply(base, plan(MKDIR), crash_at=appends[3], torn=7)
    raw = (base / "state" / "journal.jsonl").read_bytes()
    assert not raw.endswith(b"\n")
    assert verify_journal(str(base / "state")).count == 1 and verify_journal(str(base / "state")).torn_tail
    scope, engine = restart(base)
    assert verify_journal(str(base / "state")).ok and not verify_journal(str(base / "state")).torn_tail
    assert not (base / "tree" / "archive").exists()
    assert engine.undo().status == "undone", "the plan that had begun is closed, and undoing it changes nothing"


def test_orphaned_vault_copies_and_stray_temporary_files_are_removed(world):
    base, root = world
    trace, _ = dry_run(base, plan(TRASH_PHOTOS))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    creates = [i for i, op in enumerate(trace) if op == "create_at"]
    crash_apply(base, plan(TRASH_PHOTOS), crash_at=creates[0] + 1)        # the vault file exists, empty, in a .partial folder
    assert litter(base), "the crash must have left an orphan"
    scope, engine = restart(base)
    assert litter(base) == [] and engine.vault.items() == [] and engine.vault.orphans() == []
    assert (base / "tree" / "photos" / "p.jpg").exists()


def test_a_leftover_restore_folder_in_the_scope_is_removed(world):
    base, root = world
    scope, engine = make_engine(base)
    assert engine.apply(plan(TRASH_PHOTOS)).status == "applied"
    vault_id = engine.vault.items()[0]
    engine.close()
    scope.close()
    os.mkdir(root / f".bones-restore-{vault_id}")
    (root / f".bones-restore-{vault_id}" / "half").write_text("x")
    scope, engine = restart(base)
    assert litter(base) == []


def test_recovery_is_idempotent(world):
    base, root = world
    trace, _ = dry_run(base, EVERY_OP)
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    crash_apply(base, EVERY_OP, crash_at=len(trace) // 2)
    scope, engine = restart(base)
    count = verify_journal(str(base / "state")).count
    report = engine.recover()
    assert not report.changed and verify_journal(str(base / "state")).count == count
    engine.close()
    scope.close()
    scope, engine = restart(base)
    assert not engine.recover().changed and verify_journal(str(base / "state")).count == count


def test_new_plans_are_refused_until_recovery_is_done(world):
    base, root = world
    trace, _ = dry_run(base, plan(MKDIR, MOVE))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    crash_apply(base, plan(MKDIR, MOVE), crash_at=index_of(trace, "rename_noreplace") + 1)   # the move happened, `done` did not
    scope, engine = restart(base, recover_on_start=False)
    assert "open" in statuses(engine).values()
    with pytest.raises(Conflict):
        engine.apply(plan({"op": "mkdir", "path": "other"}))
    with pytest.raises(Conflict):
        engine.undo()
    assert engine.recover().changed
    assert engine.apply(plan({"op": "mkdir", "path": "other"})).status == "applied"


def test_a_step_that_cannot_be_decided_keeps_new_plans_refused_and_is_reported(world):
    base, root = world
    trace, _ = dry_run(base, plan(TRASH_PHOTOS))
    import shutil
    shutil.rmtree(base)
    base.mkdir()
    build_world(base)
    crash_apply(base, plan(TRASH_PHOTOS), crash_at=[i for i, op in enumerate(trace) if op == "rmdir_at"][-1] + 1)   # removed, `done` not written
    assert not (base / "tree" / "photos").exists()
    shutil.rmtree(base / "state" / "vault")                              # the vault copy is gone as well: the user's data is at risk
    scope, engine = restart(base)
    report = engine.recover()
    assert report.needs_attention and "photos" in report.needs_attention[0]
    with pytest.raises(Conflict):
        engine.apply(plan(MKDIR))


def test_a_crash_during_undo_is_resumed_on_restart(tmp_path):
    import shutil
    probe = tmp_path / "probe"
    probe.mkdir()
    build_world(probe)
    scope, engine = make_engine(probe)
    engine.apply(EVERY_OP)
    from tests.crash_world import CrashSimOps
    counting = CrashSimOps()
    engine.ops.__class__ = CrashSimOps
    engine.ops.__dict__.update({k: v for k, v in counting.__dict__.items()})
    engine.ops.arm()
    engine.undo()
    undo_count = engine.ops.count
    engine.close()
    scope.close()
    shutil.rmtree(probe)
    assert undo_count > 20
    for k in range(0, undo_count + 1, 3):
        base = tmp_path / f"u{k}"
        base.mkdir()
        build_world(base)
        s0, e0 = make_engine(base)
        before = take(s0)
        e0.close()
        s0.close()
        ops = CrashSimOps(crash_at=k)
        s1, e1 = make_engine(base, ops, first_id=1)
        e1.apply(EVERY_OP)
        ops.arm()
        try:
            e1.undo()
        except SimulatedCrash:
            pass
        ops.disarm()
        if e1.journal._fd is not None:
            e1.journal.close()
        s1.close()
        s2, e2 = restart(base)
        try:
            # recovery itself must already have finished the interrupted undo: no plan may still be "undoing"
            assert "undoing" not in statuses(e2).values(), f"crash before undo operation {k}: undo was left unfinished by recovery"
            result = e2.undo()
            assert result.status in ("undone", "noop"), (k, result)
            assert before.diff(take(s2), "E3") == [], f"crash before undo operation {k}: scope not restored"
            assert state_is_clean(base, e2) == [], f"crash before undo operation {k}"
        finally:
            e2.close()
            s2.close()


def test_a_vault_orphan_that_no_journal_record_mentions_is_removed_on_start(world):
    """Defence in depth: a half-written copy with an id nobody journaled (so no step can discard it) is still removed."""
    base, root = world
    scope, engine = make_engine(base)
    engine.close()
    scope.close()
    stray = base / "state" / "vault" / ("ab" * 16 + ".partial")
    (stray / "data").mkdir(parents=True)
    (stray / "data" / "half").write_bytes(b"half")
    scope, engine = restart(base)
    assert not stray.exists() and engine.vault.orphans() == []
    assert any("half-written vault copy" in a for a in engine.last_recovery.actions)


def test_a_committed_vault_copy_that_no_plan_needs_is_removed_on_start(world):
    base, root = world
    scope, engine = make_engine(base)
    engine.vault.stash("cd" * 16, scope.root_fd, "top.txt")        # a complete copy nobody asked for
    engine.close()
    scope.close()
    scope, engine = restart(base)
    assert engine.vault.items() == [] and any("unreferenced vault copy" in a for a in engine.last_recovery.actions)
    assert (root / "top.txt").exists(), "the original is never touched by this cleanup"


def test_a_vault_copy_a_plan_can_still_undo_is_never_removed_by_cleanup(world):
    base, root = world
    scope, engine = make_engine(base)
    assert engine.apply(plan(TRASH_PHOTOS)).status == "applied"
    kept = engine.vault.items()
    engine.close()
    scope.close()
    scope, engine = restart(base)
    assert engine.vault.items() == kept and engine.undo().fully_restored


def test_a_new_plan_is_accepted_right_after_restarting_over_an_interrupted_undo(world):
    base, root = world
    from bones.crashsim import CrashSimOps
    ops = CrashSimOps()
    scope, engine = make_engine(base, ops)
    engine.apply(plan(MKDIR, MOVE))
    ops.arm()
    ops.crash_at = 6
    try:
        engine.undo()
    except SimulatedCrash:
        pass
    ops.disarm()
    engine.journal.close()
    scope.close()
    scope, engine = restart(base)
    assert "undoing" not in statuses(engine).values()
    assert engine.apply(plan({"op": "mkdir", "path": "next"})).status == "applied"


# --- found by P5 on Python 3.10: a crash between creating a file and chmod-ing it, under a restrictive umask -------------------

def test_a_stale_read_only_anchor_temp_file_does_not_block_the_next_write(world):
    base, root = world
    scope, engine = make_engine(base)
    stale = base / "state" / "journal.head.tmp"
    stale.write_text("left by a crash")
    os.chmod(stale, 0o400)                       # what a file created under umask 0o222 looks like before its chmod
    assert engine.apply(plan(MKDIR)).status == "applied"
    assert not stale.exists() or stale.read_text() != "left by a crash"


def test_a_journal_created_read_only_by_a_crash_can_be_opened_again(world):
    base, root = world
    scope, engine = make_engine(base)
    engine.close()
    scope.close()
    os.chmod(base / "state" / "journal.jsonl", 0o400)      # created under umask 0o222, crashed before the chmod
    scope, engine = restart(base)
    assert engine.apply(plan(MKDIR)).status == "applied"
    assert (os.stat(base / "state" / "journal.jsonl").st_mode & 0o600) == 0o600


def test_restrictive_umask_and_a_crash_at_every_operation_of_the_first_plan(tmp_path):
    """The P5 failure, made exhaustive for one small plan: umask 0o222 and a crash before every disk operation."""
    import shutil
    probe = tmp_path / "probe"
    probe.mkdir()
    build_world(probe)
    old = os.umask(0o222)
    try:
        _, count = dry_run(probe, plan(TRASH_PHOTOS))
    finally:
        os.umask(old)
    shutil.rmtree(probe)
    for k in range(count + 1):
        base = tmp_path / f"r{k}"
        base.mkdir()
        build_world(base)
        with __import__("bones.scope", fromlist=["Scope"]).Scope(base / "tree") as s0:
            before = take(s0)
        old = os.umask(0o222)
        try:
            crash_apply(base, plan(TRASH_PHOTOS), crash_at=k)
            scope, engine = restart(base)
        finally:
            os.umask(old)
        try:
            assert engine.last_recovery.needs_attention == (), f"crash before operation {k}"
            assert engine.undo().status in ("undone", "noop")
            assert before.diff(take(scope), "E3") == [], f"crash before operation {k} under umask 0o222"
        finally:
            engine.close()
            scope.close()
