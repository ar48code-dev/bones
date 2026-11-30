"""T3: the dry-run simulator (R3). Pure functions over snapshots: nothing here needs a real disk except `take`."""
import os
import sys

import pytest

from bones.actions import Chmod, Copy, Mkdir, Move, Trash, validate_plan
from bones.errors import Rejected
from bones.fsstate import Entry, Snapshot
from bones.simulate import simulate_plan, simulate_step

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


def E(kind="file", mode=0o644, digest="h", size=1, target=None):
    return Entry(kind, mode=None if kind == "symlink" else mode, size=size if kind == "file" else None,
                 mtime_ns=1, digest=digest if kind == "file" else None, target=target)


def tree(extra: dict | None = None) -> Snapshot:
    entries = {
        (): E("dir", 0o755),
        ("a.txt",): E(digest="A"), ("b.txt",): E(digest="B", mode=0o600),
        ("docs",): E("dir", 0o755), ("docs", "n.txt"): E(digest="N"),
        ("empty",): E("dir", 0o755),
        ("link_out",): E("symlink", target="../outside"), ("link_in",): E("symlink", target="docs"),
    }
    entries.update(extra or {})
    return Snapshot(entries)


def rule(snapshot, action, **kw) -> str:
    with pytest.raises(Rejected) as excinfo:
        simulate_step(snapshot, action, enforce_permissions=kw.pop("enforce", False), **kw)
    assert excinfo.value.rule
    return excinfo.value.rule


def sim(snapshot, action, **kw) -> Snapshot:
    return simulate_step(snapshot, action, enforce_permissions=kw.pop("enforce", False), **kw)


def test_move_renames_a_file_and_a_whole_folder():
    after = sim(tree(), Move("a.txt", "docs/a2.txt"))
    assert after.get(("a.txt",)) is None and after.get(("docs", "a2.txt")).digest == "A"
    after = sim(tree(), Move("docs", "archive"))
    assert after.get(("archive", "n.txt")).digest == "N" and after.get(("docs",)) is None and after.get(("docs", "n.txt")) is None


def test_move_does_not_confuse_sibling_names_that_share_a_prefix():
    snap = tree({("doc",): E("dir"), ("doc", "z"): E()})
    after = sim(snap, Move("docs", "x"))
    assert after.get(("doc", "z")) is not None and after.get(("x", "n.txt")) is not None


@pytest.mark.parametrize("action,expected", [
    (Move("missing", "x"), "R3.source_missing"),
    (Move("a.txt", "b.txt"), "R3.destination_exists"),
    (Move("docs", "docs/inner"), "R3.into_itself"),
    (Move(".", "x"), "R3.is_scope_root"),
    (Move("a.txt", "nope/x"), "R3.parent_missing"),
    (Move("a.txt", "b.txt/x"), "R2.not_a_directory"),
    (Move("a.txt", "../tree2/evil"), "R2.escapes_scope"),
    (Move("link_out/x", "y"), "R2.escapes_scope"),
    (Mkdir("docs"), "R3.destination_exists"),
    (Mkdir("nope/x"), "R3.parent_missing"),
    (Mkdir("../tree2/evil"), "R2.escapes_scope"),
    (Mkdir("/abs"), "R2.absolute_path"),
    (Trash("missing"), "R3.source_missing"),
    (Trash("."), "R3.is_scope_root"),
    (Trash("link_out/secret.txt"), "R2.escapes_scope"),
    (Copy("missing", "x"), "R3.source_missing"),
    (Copy("docs", "x"), "R3.not_a_regular_file"),
    (Copy("link_in", "x"), "R3.not_a_regular_file"),
    (Copy("a.txt", "b.txt"), "R3.destination_exists"),
    (Copy("a.txt", "nope/x"), "R3.parent_missing"),
    (Chmod("missing", "0644"), "R3.source_missing"),
    (Chmod("docs", "0644"), "R3.not_a_regular_file"),
])
def test_rejections_name_their_rule(action, expected):
    assert rule(tree(), action) == expected


def test_mkdir_uses_the_umask_it_is_given():
    assert sim(tree(), Mkdir("new"), umask=0o022).get(("new",)).mode == 0o755
    assert sim(tree(), Mkdir("new"), umask=0o077).get(("new",)).mode == 0o700
    assert sim(tree(), Mkdir("new"), umask=0o000).get(("new",)).mode == 0o777


def test_trash_removes_the_whole_subtree_and_only_it():
    snap = tree({("docs2",): E("dir"), ("docs2", "q"): E()})
    after = sim(snap, Trash("docs"))
    assert after.get(("docs",)) is None and after.get(("docs", "n.txt")) is None
    assert after.get(("docs2", "q")) is not None


def test_trashing_a_symlink_that_leaves_the_scope_removes_only_the_link():
    after = sim(tree(), Trash("link_out"))  # the final component is not followed
    assert after.get(("link_out",)) is None and after.get(("a.txt",)) is not None


def test_copy_keeps_content_and_mode():
    after = sim(tree(), Copy("b.txt", "docs/b2.txt"))
    copy = after.get(("docs", "b2.txt"))
    assert (copy.digest, copy.mode) == ("B", 0o600) and after.get(("b.txt",)).digest == "B"


def test_chmod_changes_only_the_mode():
    after = sim(tree(), Chmod("a.txt", "0755"))
    assert after.get(("a.txt",)).mode == 0o755 and after.get(("a.txt",)).digest == "A"


def test_a_step_through_a_symlink_that_stays_inside_acts_on_the_real_location():
    after = sim(tree(), Mkdir("link_in/sub"))
    assert after.get(("docs", "sub")) is not None


def test_predictions_have_no_modification_times():
    after = sim(tree(), Mkdir("new"))
    assert all(e.mtime_ns is None for e in after.entries.values())


def test_the_input_snapshot_is_not_modified():
    snap = tree()
    before = dict(snap.entries)
    sim(snap, Trash("docs"))
    sim(snap, Move("a.txt", "z"))
    with pytest.raises(Rejected):
        sim(snap, Mkdir("docs"))
    assert dict(snap.entries) == before


def test_plan_stops_at_the_first_rejected_step_and_reports_it():
    plan = validate_plan({"actions": [
        {"op": "mkdir", "path": "new"},
        {"op": "move", "src": "a.txt", "dst": "new/a.txt"},
        {"op": "move", "src": "a.txt", "dst": "new/again.txt"},   # a.txt is gone by now
        {"op": "mkdir", "path": "never"},
    ]})
    result = simulate_plan(tree(), plan, enforce_permissions=False)
    assert not result.ok and result.failed_step == 2
    assert [s.accepted for s in result.steps] == [True, True, False]
    assert result.steps[2].rule == "R3.source_missing"
    assert result.final.get(("new", "a.txt")) is not None and result.final.get(("never",)) is None


def test_an_accepted_plan_has_one_state_per_step():
    plan = validate_plan({"actions": [{"op": "mkdir", "path": "n1"}, {"op": "mkdir", "path": "n2"}]})
    result = simulate_plan(tree(), plan, enforce_permissions=False)
    assert result.ok and result.failed_step is None and len(result.states) == 2
    assert result.final.get(("n1",)) and result.final.get(("n2",))


def test_a_rejected_first_step_leaves_the_initial_state_as_the_final_state():
    plan = validate_plan({"actions": [{"op": "mkdir", "path": "docs"}]})
    result = simulate_plan(tree(), plan, enforce_permissions=False)
    assert result.failed_step == 0 and result.final is result.initial


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses permission bits, so these rules cannot be observed as root")
class TestPermissions:
    def test_a_folder_needs_write_and_search_to_gain_an_entry(self):
        snap = tree({("ro",): E("dir", 0o555), ("nosearch",): E("dir", 0o644)})
        assert rule(snap, Mkdir("ro/x"), enforce=True) == "R3.permission_denied"
        assert rule(snap, Mkdir("nosearch/x"), enforce=True) == "R2.permission_denied"

    def test_copy_needs_read_permission_on_the_source(self):
        snap = tree({("secret",): E(mode=0o200)})
        assert rule(snap, Copy("secret", "c"), enforce=True) == "R3.permission_denied"
        assert sim(snap, Copy("secret", "c"), enforce=False).get(("c",)) is not None

    def test_trash_needs_every_file_inside_to_be_readable(self):
        snap = tree({("docs", "locked"): E(mode=0o000)})
        assert rule(snap, Trash("docs"), enforce=True) == "R3.permission_denied"

    def test_a_non_empty_folder_without_write_permission_cannot_be_trashed(self):
        snap = tree({("docs",): E("dir", 0o555)})
        assert rule(snap, Trash("docs"), enforce=True) == "R3.permission_denied"

    def test_an_empty_read_only_folder_can_be_trashed_if_its_parent_allows_it(self):
        snap = tree({("empty",): E("dir", 0o555)})
        assert sim(snap, Trash("empty"), enforce=True).get(("empty",)) is None

    def test_a_folder_without_write_permission_cannot_change_parent(self):
        snap = tree({("docs",): E("dir", 0o555)})
        assert rule(snap, Move("docs", "empty/docs"), enforce=True) == "R3.permission_denied"
        assert sim(snap, Move("docs", "docs2"), enforce=True).get(("docs2",)) is not None  # same parent: allowed
