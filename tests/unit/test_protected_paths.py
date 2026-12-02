"""T11 / R2: a plan that reaches a protected path is rejected whole, and nothing changes.

`protected_paths` come from the signed policy (R17). The rule is `R2.protected_path`. A step is refused when ANY path it
names resolves, after following symlinks in the way the scope does, to a protected path or beneath one; and also when it
would move or trash a folder that CONTAINS a protected path (that would carry the protected object away). Comparison is
component by component, never by string prefix (`.gitignore` is not under `.git`). The simulator and the executor must
agree (R3), so both are tested. Undo is never blocked by a protected path."""
import os

import pytest

from bones.engine import Engine
from bones.errors import Rejected
from bones.fsstate import take
from bones.scope import Scope

PROTECTED = (".git", "docs/keep")


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "tree"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text("c")
    (root / ".gitignore").write_text("x")
    (root / "docs" / "keep").mkdir(parents=True)
    (root / "docs" / "keep" / "a.txt").write_text("a")
    (root / "docs" / "other.txt").write_text("o")
    (root / "docs" / "sub").mkdir()
    (root / "notes.txt").write_text("n")
    (root / "link_to_git").symlink_to(".git")
    (tmp_path / "state").mkdir()
    scope = Scope(str(root), "fdwalk")
    engine = Engine(scope, str(tmp_path / "state"), protected_paths=PROTECTED)
    return root, scope, engine


def digest(scope):
    snap = take(scope)
    return sorted((k, v.kind, v.digest, v.mode) for k, v in snap.entries.items())


def plan(*actions):
    return {"actions": list(actions)}


BAD = [
    ("move into a protected folder", {"op": "move", "src": "notes.txt", "dst": ".git/notes.txt"}),
    ("move out of a protected folder", {"op": "move", "src": ".git/config", "dst": "config"}),
    ("trash a protected folder", {"op": "trash", "path": ".git"}),
    ("trash something inside a protected folder", {"op": "trash", "path": ".git/config"}),
    ("copy out of a protected folder", {"op": "copy", "src": ".git/config", "dst": "config"}),
    ("copy into a protected folder", {"op": "copy", "src": "notes.txt", "dst": "docs/keep/n.txt"}),
    ("chmod inside a protected folder", {"op": "chmod", "path": "docs/keep/a.txt", "mode": "0600"}),
    ("mkdir inside a protected folder", {"op": "mkdir", "path": ".git/new"}),
    ("move the parent of a protected folder", {"op": "move", "src": "docs", "dst": "docs2"}),
    ("trash the parent of a protected folder", {"op": "trash", "path": "docs"}),
    ("reach a protected folder through a symlink", {"op": "trash", "path": "link_to_git/config"}),
    ("redundant path forms", {"op": "trash", "path": "./docs//keep/a.txt"}),
    ("dotdot that re-enters", {"op": "trash", "path": "docs/other.txt/../keep/a.txt"}),
    ("dotdot through a real folder that re-enters", {"op": "trash", "path": "docs/sub/../keep/a.txt"}),
    ("dotdot through a real folder, as a move destination", {"op": "move", "src": "notes.txt", "dst": "docs/sub/../keep/n.txt"}),
]


@pytest.mark.parametrize("label,action", BAD, ids=[b[0] for b in BAD])
def test_the_simulator_rejects_it_and_nothing_changes(world, label, action):
    root, scope, engine = world
    before = digest(scope)
    preview = engine.preview(plan(action))
    assert not preview.ok
    if label == "dotdot that re-enters":
        # the scope's own rules refuse a file used as a folder before the protection check is reached: still a named R2 rejection
        assert preview.rule.startswith("R2."), preview.rule
    else:
        assert preview.rule == "R2.protected_path", (label, preview.rule)
    with pytest.raises(Rejected):
        engine.apply(plan(action))
    assert digest(scope) == before
    assert engine.journal.records() == () or all(r.kind != "plan_begin" for r in engine.journal.records())


def test_a_bad_step_anywhere_rejects_the_whole_plan(world):
    root, scope, engine = world
    before = digest(scope)
    good = {"op": "mkdir", "path": "fresh"}
    bad = {"op": "trash", "path": ".git/config"}
    with pytest.raises(Rejected) as err:
        engine.apply(plan(good, bad))
    assert err.value.rule == "R2.protected_path" and err.value.step == 1
    assert digest(scope) == before and not (root / "fresh").exists()


GOOD = [
    ("a name that merely starts like a protected one", {"op": "trash", "path": ".gitignore"}),
    ("a sibling of a protected folder", {"op": "move", "src": "docs/other.txt", "dst": "other.txt"}),
    ("reading a protected folder is not a plan step", {"op": "mkdir", "path": "docs2"}),
    ("a new folder beside a protected one", {"op": "mkdir", "path": "docs/newsub"}),
    ("an unrelated folder called like the parent of a protected name", {"op": "mkdir", "path": "doc"}),
]


@pytest.mark.parametrize("label,action", GOOD, ids=[g[0] for g in GOOD])
def test_unprotected_paths_still_work(world, label, action):
    root, scope, engine = world
    assert engine.preview(plan(action)).ok
    assert engine.apply(plan(action)).status == "applied"


def test_a_protected_path_that_does_not_exist_yet_is_still_protected(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), protected_paths=("later/secret",))
    preview = engine.preview(plan({"op": "mkdir", "path": "later"}, {"op": "mkdir", "path": "later/secret"}))
    assert not preview.ok and preview.rule == "R2.protected_path" and preview.failed_step == 1


def test_a_step_cannot_create_a_protected_name_by_moving_onto_it(tmp_path):
    root = tmp_path / "tree"
    (root / "a").mkdir(parents=True)
    (root / "x.txt").write_text("x")
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), protected_paths=("a/x.txt",))
    preview = engine.preview(plan({"op": "move", "src": "x.txt", "dst": "a/x.txt"}))
    assert not preview.ok and preview.rule == "R2.protected_path"


def test_undo_is_never_blocked_by_a_protected_path(tmp_path):
    root = tmp_path / "tree"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    scope = Scope(str(root), "fdwalk")
    free = Engine(scope, str(tmp_path / "state"))
    result = free.apply(plan({"op": "move", "src": "docs/a.txt", "dst": "docs/b.txt"}))
    free.close()
    guarded = Engine(scope, str(tmp_path / "state"), protected_paths=("docs",))   # the policy changed afterwards
    undo = guarded.undo(result.plan_id)
    assert undo.fully_restored and (root / "docs" / "a.txt").exists()


def test_the_engine_without_a_policy_behaves_as_before(tmp_path):
    root = tmp_path / "tree"
    (root / ".git").mkdir(parents=True)
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"))
    assert engine.preview(plan({"op": "trash", "path": ".git"})).ok


@pytest.mark.parametrize("bad", ["", "/abs", "..", "a/../b", "a\x00b", "a//b/.."])
def test_a_malformed_protected_path_is_refused_at_construction(tmp_path, bad):
    root = tmp_path / "tree"
    root.mkdir()
    (tmp_path / "state").mkdir()
    with pytest.raises(ValueError):
        Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), protected_paths=(bad,))


def test_the_executor_has_its_own_live_check_for_a_disk_that_changed_after_the_preview(world):
    """The simulator normally refuses first. The executor re-resolves every path at apply time, so it must refuse too."""
    from bones.actions import Trash
    root, scope, engine = world
    with pytest.raises(Rejected) as err:
        engine._prepare("p" * 32, 0, Trash(path="link_to_git/config"))
    assert err.value.rule == "R2.protected_path"
    assert (root / ".git" / "config").exists()


def test_a_protected_path_discovered_mid_plan_rolls_the_earlier_steps_back(tmp_path):
    """If the live check fires during execution, the journaled rollback (R4) restores the tree."""
    from bones.actions import Trash
    root = tmp_path / "tree"
    (root / "keep").mkdir(parents=True)
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    scope = Scope(str(root), "fdwalk")
    engine = Engine(scope, str(tmp_path / "state"), protected_paths=("keep",))
    before = digest(scope)
    original = engine._prepare

    def sneaky(plan_id, step, action):
        if step == 1:                                   # as if the simulator had been fooled: run the real check on a bad action
            return original(plan_id, step, Trash(path="keep"))
        return original(plan_id, step, action)

    engine._prepare = sneaky
    result = engine.apply(plan({"op": "mkdir", "path": "made"}, {"op": "trash", "path": "a.txt"}))
    assert result.status == "aborted" and result.failed_step == 1
    assert digest(scope) == before and not (root / "made").exists() and (root / "a.txt").exists()


@pytest.mark.parametrize("action", [{"op": "trash", "path": "."}, {"op": "move", "src": ".", "dst": "elsewhere"}], ids=["trash", "move"])
def test_the_scope_root_keeps_its_precise_refusal_even_when_a_protected_path_lies_below_it(world, action):
    """The root contains every protected path, but 'the scope root cannot be moved' is the true reason and must be reported."""
    root, scope, engine = world
    preview = engine.preview(plan(action))
    assert not preview.ok and preview.rule == "R3.is_scope_root", preview.rule
