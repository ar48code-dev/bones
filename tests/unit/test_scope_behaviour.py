"""T2: behaviour of Scope beyond the pinned regression suite (R2, R22). Both modes must agree on every case."""
import os
import sys

import pytest

from bones.errors import Rejected, UnsupportedPlatform
from bones.scope import Scope, kernel_mode_available
from tests.scope_layout import build_layout, tree_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = [
    "fdwalk",
    pytest.param("kernel", marks=pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available on this kernel or sandbox")),
]


@pytest.fixture
def layout(tmp_path):
    lay = build_layout(tmp_path)
    os.symlink("nowhere", lay.root / "dangling")                 # relative link to a missing target
    os.symlink("top.txt", lay.root / "link_to_file")             # link to a regular file
    os.symlink("link_in_dir", lay.root / "chain")                # link to a link to a folder
    os.symlink("sub/new_name", lay.root / "link_to_missing_dir_entry")
    os.symlink("../tree/top.txt", lay.root / "reenter")          # climbs out and comes back by the root's name
    os.symlink(".", lay.root / "self")                           # link to the folder it lives in
    return lay


def check(layout, mode, path):
    scope = Scope(layout.root, mode=mode)
    before = tree_state(layout.base)
    try:
        return scope.resolve(path)
    finally:
        assert tree_state(layout.base) == before, f"resolving {path!r} changed the tree"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("path,rule", [
    ("dangling/x", "R2.dangling_symlink"),
    ("dangling/", "R2.dangling_symlink"),
    ("link_to_missing_dir_entry/", "R2.dangling_symlink"),
    ("top.txt/x", "R2.not_a_directory"),
    ("top.txt/", "R2.not_a_directory"),
    ("top.txt/..", "R2.not_a_directory"),
    ("link_to_file/", "R2.not_a_directory"),
    ("reenter/x", None),
    ("reenter/", None),
    ("sub/../..", None),
    ("sub/new/../../..", None),
    ("a/b/../../..", None),
    (".." + "/x", None),
])
def test_rejections_name_a_rule(layout, mode, path, rule):
    with pytest.raises(Rejected) as excinfo:
        check(layout, mode, path)
    assert excinfo.value.rule
    if rule:
        assert excinfo.value.rule == rule


@pytest.mark.parametrize("mode", MODES)
def test_a_named_symlink_is_accepted_as_itself(layout, mode):
    for name in ("dangling", "link_to_file", "chain", "reenter", "self", "link_abs_out", "loop_a"):
        resolved = check(layout, mode, name)
        assert resolved.rel == name and resolved.exists, name


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("path,rel,exists", [
    ("link_in_dir/other.txt", "sub/other.txt", True),                 # a middle symlink is replaced by its target
    ("chain/other.txt", "sub/other.txt", True),                       # a chain of links
    ("chain/", "sub", True),                                          # trailing slash follows the link to the folder
    ("chain/.", "sub", True),                                         # so does a trailing "/."
    ("self/self/top.txt", "top.txt", True),
    ("deep_link/../other.txt", "sub/other.txt", True),                # ".." is physical: after deep_link it is sub
    ("link_in_dir/new_file.txt", "sub/new_file.txt", False),          # destination below a link
    ("link_in_dir/new/../x", "sub/x", False),
    ("new/../sub/other.txt", "sub/other.txt", True),                  # absent names cancel, then physical again
    ("new/..", ".", True),
    ("link_in_dir/new/..", "sub", True),
    ("a/b/c/../../d", "a/d", False),
    ("top.txt", "top.txt", True),
    ("sub/./deeper//file.txt", "sub/deeper/file.txt", True),
])
def test_canonical_form(layout, mode, path, rel, exists):
    resolved = check(layout, mode, path)
    assert (resolved.rel, resolved.exists) == (rel, exists)
    assert resolved.parts == tuple(p for p in rel.split("/") if p != ".")


@pytest.mark.parametrize("mode", MODES)
def test_identity_is_that_of_the_existing_object(layout, mode):
    resolved = check(layout, mode, "link_in_dir/other.txt")
    st = os.stat(layout.root / "sub" / "other.txt")
    assert resolved.identity == (st.st_dev, st.st_ino)
    missing = check(layout, mode, "sub/not_yet.txt")
    st = os.stat(layout.root / "sub")
    assert not missing.exists and missing.identity == (st.st_dev, st.st_ino)


@pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available on this kernel or sandbox")
@pytest.mark.parametrize("path", [
    "dangling/x", "dangling/", "dangling", "top.txt/x", "link_to_file/", "chain/other.txt", "chain/", "self/self/top.txt",
    "deep_link/../other.txt", "link_in_dir/new/..", "new/../sub/other.txt", "a/b/c/../../d", "link_in_dir/new/../x",
    "reenter", "reenter/x", "link_abs_in/deeper", "sub/../..", "sub/.", "./", "loop_a", "loop_a/", "link_out/..",
])
def test_modes_agree_on_edge_cases(layout, path):
    def outcome(mode):
        try:
            r = Scope(layout.root, mode=mode).resolve(path)
            return ("ok", r.rel, r.exists, r.identity)
        except Rejected:
            return ("rejected",)
    assert outcome("fdwalk") == outcome("kernel")


def test_mode_must_be_known(layout):
    with pytest.raises(ValueError):
        Scope(layout.root, mode="magic")


def test_kernel_mode_is_refused_when_unavailable(layout, monkeypatch):
    monkeypatch.setattr("bones.scope.kernel_mode_available", lambda: False)
    with pytest.raises(UnsupportedPlatform):
        Scope(layout.root, mode="kernel")


@pytest.mark.parametrize("mode", MODES)
def test_non_string_paths_are_rejected(layout, mode):
    scope = Scope(layout.root, mode=mode)
    for bad in (None, 1, b"top.txt", ["a"], layout.root / "top.txt"):
        with pytest.raises(Rejected) as excinfo:
            scope.resolve(bad)  # type: ignore[arg-type]
        assert excinfo.value.rule == "R2.not_a_string"


@pytest.mark.parametrize("mode", MODES)
def test_unencodable_names_are_rejected_not_crashed(layout, mode):
    with pytest.raises(Rejected) as excinfo:
        Scope(layout.root, mode=mode).resolve("bad\ud800name")
    assert excinfo.value.rule == "R2.bad_encoding"


@pytest.mark.parametrize("mode", MODES)
def test_non_utf8_names_round_trip(layout, mode):
    name = os.fsdecode(b"caf\xe9.txt")  # a byte sequence that is not UTF-8
    (layout.root / name).write_text("x")
    assert check(layout, mode, name).rel == name


@pytest.mark.parametrize("mode", MODES)
def test_very_long_names_are_rejected_with_a_rule(layout, mode):
    with pytest.raises(Rejected) as excinfo:
        check(layout, mode, "x" * 5000)
    assert excinfo.value.rule


@pytest.mark.parametrize("mode", MODES)
def test_paths_of_4096_bytes_or_more_are_rejected_the_same_way_in_both_modes(layout, mode):
    # 4095 bytes made of short components passes the length rule (and is simply a missing destination)
    ok = "/".join(["ab"] * 1365)  # 1365 * 2 + 1364 = 4094 bytes
    assert len(ok.encode()) < 4096
    assert not check(layout, mode, ok).exists
    for too_long in ("/".join(["ab"] * 1366), "d/" * 2048, "\u00e9" * 2048):  # 4097, 4096 and 4096 bytes
        assert len(too_long.encode()) >= 4096
        with pytest.raises(Rejected) as excinfo:
            check(layout, mode, too_long)
        assert excinfo.value.rule == "R2.path_too_long"


@pytest.mark.parametrize("mode", MODES)
def test_symlink_hop_limit(layout, mode):
    for i in range(45):
        os.symlink(f"hop{i + 1}", layout.root / f"hop{i}")
    os.symlink("sub", layout.root / "hop45")
    with pytest.raises(Rejected) as excinfo:
        check(layout, mode, "hop0/other.txt")
    assert excinfo.value.rule == "R2.symlink_loop"


@pytest.mark.parametrize("mode", MODES)
def test_closed_scope_refuses_to_resolve(layout, mode):
    scope = Scope(layout.root, mode=mode)
    scope.close()
    scope.close()  # idempotent
    with pytest.raises(ValueError):
        scope.resolve("top.txt")


@pytest.mark.parametrize("mode", MODES)
def test_context_manager_closes(layout, mode):
    with Scope(layout.root, mode=mode) as scope:
        fd = scope.root_fd
        assert scope.resolve("top.txt").rel == "top.txt"
    with pytest.raises(OSError):
        os.fstat(fd)


@pytest.mark.parametrize("mode", MODES)
def test_scope_survives_the_root_being_given_as_a_symlink(layout, mode, tmp_path):
    os.symlink(layout.root, tmp_path / "root_link")
    assert Scope(tmp_path / "root_link", mode=mode).resolve("sub/other.txt").rel == "sub/other.txt"


def test_modes_reports_what_the_journal_records(layout):
    info = Scope(layout.root, mode="fdwalk").modes()
    assert info["scope_mode"] == "fdwalk" and info["rename_mode"] in ("atomic", "locked")


@pytest.mark.parametrize("mode", MODES)
def test_no_file_descriptors_leak(layout, mode):
    scope = Scope(layout.root, mode=mode)
    count = lambda: len(os.listdir("/proc/self/fd"))
    scope.resolve("top.txt")
    before = count()
    for path in ("sub/deeper/file.txt", "link_in_dir/x", "new/a/b", "../tree2/evil", "loop_a/x", "dangling/x", "top.txt/x", "chain/"):
        try:
            scope.resolve(path)
        except Rejected:
            pass
    assert count() == before
