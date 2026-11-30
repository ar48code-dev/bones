"""T3: snapshots at E1/E2/E3 and path resolution on a snapshot (R3, R7)."""
import os
import sys
import time

import pytest

from bones.errors import Rejected
from bones.fsstate import Entry, Snapshot, take
from bones.scope import Scope
from tests.scope_layout import build_layout, tree_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


@pytest.fixture
def layout(tmp_path):
    return build_layout(tmp_path)


def snap_of(layout) -> Snapshot:
    with Scope(layout.root) as scope:
        return take(scope)


def test_take_records_kinds_content_and_link_text(layout):
    snap = snap_of(layout)
    assert snap.get(()).kind == "dir"
    assert snap.get(("top.txt",)).kind == "file" and snap.get(("top.txt",)).size == 1
    assert snap.get(("sub", "deeper", "file.txt")).digest == snap.get(("top.txt",)).digest  # both contain "x"
    assert snap.get(("link_out",)) == Entry("symlink", mtime_ns=snap.get(("link_out",)).mtime_ns, target="../outside")
    assert snap.get(("loop_a",)).target == "loop_b"


def test_take_does_not_follow_symlinks_and_changes_nothing(layout):
    before = tree_state(layout.base)
    snap = snap_of(layout)
    assert tree_state(layout.base) == before
    assert not any(p[:1] == ("link_out",) and len(p) > 1 for p in snap.entries)  # nothing listed beneath a link
    assert ("secret.txt",) not in snap.entries


def test_take_refuses_special_files_with_a_named_rule(layout):
    os.mkfifo(layout.root / "pipe")
    with pytest.raises(Rejected) as excinfo:
        snap_of(layout)
    assert excinfo.value.rule == "R3.unsupported_object"


def test_take_has_a_size_cap(layout):
    with Scope(layout.root) as scope, pytest.raises(Rejected) as excinfo:
        take(scope, max_entries=3)
    assert excinfo.value.rule == "R3.too_large"


def test_subtree_and_children_are_component_wise_not_string_prefixes():
    snap = Snapshot({(): Entry("dir"), ("tree",): Entry("dir"), ("tree", "a"): Entry("file"), ("tree2",): Entry("dir"),
                     ("tree2", "x"): Entry("file")})
    assert sorted(snap.subtree(("tree",))) == [("tree",), ("tree", "a")]
    assert list(snap.children(("tree",))) == [("tree", "a")]


def test_a_snapshot_is_equivalent_to_itself_at_every_level(layout):
    snap = snap_of(layout)
    assert all(snap.equivalent(snap, level) for level in ("E1", "E2", "E3"))
    assert snap.achieved_level(snap) == "E3"


def test_levels_are_nested_content_then_mode_then_mtime(layout):
    before = snap_of(layout)
    target = layout.root / "top.txt"
    old = os.stat(target)

    os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns + 5_000_000_000))  # only the mtime differs
    after = snap_of(layout)
    assert before.achieved_level(after) == "E2" and before.equivalent(after, "E2") and not before.equivalent(after, "E3")

    os.chmod(target, 0o600)  # now the mode differs too
    after = snap_of(layout)
    assert before.achieved_level(after) == "E1" and not before.equivalent(after, "E2")

    target.write_text("changed")  # now the content differs
    after = snap_of(layout)
    assert before.achieved_level(after) is None and not before.equivalent(after, "E1")


def test_a_new_entry_is_a_difference_at_every_level(layout):
    before = snap_of(layout)
    (layout.root / "extra").mkdir()
    after = snap_of(layout)
    diffs = before.diff(after, "E1")
    assert any("extra" in d for d in diffs)
    assert before.achieved_level(after) is None


def test_symlink_text_is_content_at_e1(layout):
    before = snap_of(layout)
    os.remove(layout.root / "link_in_dir")
    os.symlink("sub/deeper", layout.root / "link_in_dir")
    assert not before.equivalent(snap_of(layout), "E1")


def test_predicted_snapshots_cannot_be_compared_at_e3(layout):
    real = snap_of(layout)
    predicted = real.without_mtimes()
    assert real.equivalent(predicted, "E2")
    with pytest.raises(ValueError):
        real.equivalent(predicted, "E3")
    assert real.achieved_level(predicted) is None or real.achieved_level(predicted) in ("E1", "E2")


def test_unknown_level_is_refused(layout):
    snap = snap_of(layout)
    with pytest.raises(ValueError):
        snap.diff(snap, "E4")


# --- Snapshot.resolve: the same verdicts as Scope.resolve on the pinned layout ----------------------------------------

@pytest.mark.parametrize("path", [
    "../tree2/evil", "..", "sub/../..", "link_out/secret.txt", "link_out/", "link_abs_out/secret.txt", "link_abs_in/deeper/file.txt",
    "loop_a/x", "/etc/passwd", "", "a\x00b", "top.txt/x", "top.txt/", "link_out/../tree/top.txt",
    "top.txt", "sub/", "link_out", "link_in_dir/deeper/file.txt", "deep_link/../other.txt", "new/../sub/other.txt",
    "brand/new/path", "sub/./deeper//file.txt", "%2e%2e/x", "..\\tree2\\evil", "x" * 255, "x" * 256, "a/" + "x" * 256,
])
def test_snapshot_resolution_matches_scope_resolution_on_the_pinned_layout(layout, path):
    snap = snap_of(layout)

    def verdict(call):
        try:
            r = call()
            return ("ok", r.rel, r.exists)
        except Rejected:
            return ("rejected",)

    with Scope(layout.root) as scope:
        assert verdict(lambda: snap.resolve(path)) == verdict(lambda: scope.resolve(path)), path


def test_snapshot_resolution_names_the_sibling_prefix_rule(layout):
    with pytest.raises(Rejected) as excinfo:
        snap_of(layout).resolve("../tree2/evil")
    assert excinfo.value.rule == "R2.escapes_scope"


def test_resolving_on_a_snapshot_never_touches_the_disk(layout):
    snap = snap_of(layout)
    before = tree_state(layout.base)
    for path in ("top.txt", "new/a", "../x", "sub/"):
        try:
            snap.resolve(path)
        except Rejected:
            pass
    assert tree_state(layout.base) == before


def test_take_is_fast_enough_for_the_hosted_sandbox(layout):
    start = time.monotonic()
    snap_of(layout)
    assert time.monotonic() - start < 2.0
