"""T20 (R23): the canonical manifest and the single SHA-256 state root.

A state root is one hash over a canonical description of the whole scope: for every entry, sorted by path bytes, its path, kind,
size, permission bits, modification time in nanoseconds, and its symlink text or content hash.
  deep  every file is hashed. This is the default for the hosted sandbox, the fuzz harness and the tests.
  stat  the whole scope is described from stat() alone and only the objects a plan touches are hashed (cached by inode, size and
        modification time). THE LIMIT, stated next to the numbers: in `stat` mode an untouched file edited with the same size and the
        same modification time is not detected (a touched one is not either, when it is served from the cache).
Caps: 100,000 entries and 512 MiB hashed per plan; above a cap the plan is rejected with the reason."""
import os

import pytest

import bones.manifest as manifest
from bones.actions import validate_plan
from bones.errors import Rejected
from bones.fsstate import take
from bones.manifest import HashCache, Limits, build_manifest, manifest_from_snapshot, state_root, touched_by
from bones.scope import Scope


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "tree"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.txt").write_text("alpha")
    (root / "docs" / "b.txt").write_text("beta")
    (root / "photos").mkdir()
    (root / "photos" / "p.jpg").write_bytes(b"\xff\xd8jpeg")
    (root / "top.txt").write_text("top")
    os.symlink("docs/a.txt", root / "alias")
    os.symlink("../outside", root / "out_link")
    for n, p in enumerate(["docs/a.txt", "docs/b.txt", "photos/p.jpg", "top.txt", "docs", "photos", "."], start=1):
        path = root if p == "." else root / p
        os.utime(path, ns=(10**18 + n, 10**18 + n * 7919), follow_symlinks=False)
    return Scope(str(root), "fdwalk"), root


def root_of(scope, mode="deep", **kw):
    return state_root(build_manifest(scope, mode, **kw))


# --- deep mode -------------------------------------------------------------------------------------------------------------
def test_a_state_root_is_a_sha256_hex_digest_and_is_stable(world):
    scope, _ = world
    first = root_of(scope)
    assert len(first) == 64 and int(first, 16) >= 0
    assert root_of(scope) == first


def test_the_deep_manifest_agrees_with_the_independent_snapshot_traversal(world):
    """fsstate.take is a separate implementation of the same walk; the two must describe the same tree."""
    scope, _ = world
    deep = build_manifest(scope, "deep")
    oracle = manifest_from_snapshot(take(scope))
    assert deep.entries == oracle.entries and state_root(deep) == state_root(oracle)


def test_the_manifest_lists_the_root_and_every_entry_sorted_by_path_bytes(world):
    scope, _ = world
    paths = [os.fsencode(e.path) for e in build_manifest(scope, "deep").entries]
    assert paths == sorted(paths)
    assert b"." in paths and b"docs/a.txt" in paths and b"alias" in paths and len(paths) == 9


def test_symlinks_are_described_by_their_text_and_never_followed(world):
    scope, root = world
    by = {e.path: e for e in build_manifest(scope, "deep").entries}
    assert by["alias"].kind == "symlink" and by["alias"].detail == "docs/a.txt" and by["alias"].size is None and by["alias"].mode is None
    assert by["out_link"].detail == "../outside"


def test_directories_and_links_carry_no_size_so_the_root_survives_a_folder_that_grew_and_shrank(world):
    scope, root = world
    before = root_of(scope)
    for i in range(300):
        (root / "docs" / f"tmp{i:03d}.txt").write_text("x")
    for i in range(300):
        os.remove(root / "docs" / f"tmp{i:03d}.txt")
    os.utime(root / "docs", ns=(10**18 + 5, 10**18 + 5 * 7919))      # put the folder's time back: the only thing that legitimately changed
    assert root_of(scope) == before


def test_files_carry_their_size_directories_do_not(world):
    scope, _ = world
    by = {e.path: e for e in build_manifest(scope, "deep").entries}
    assert by["docs/a.txt"].size == 5 and by["docs"].size is None and by["."].size is None


@pytest.mark.parametrize("change", [
    "content_same_size", "content_other_size", "mode", "mtime", "rename", "new_file", "removed_file", "link_text", "kind_file_to_dir",
    "root_mtime", "folder_mtime", "case_only_rename",
])
def test_changing_any_field_of_any_entry_changes_the_deep_root(world, change):
    scope, root = world
    before = root_of(scope)
    a = root / "docs" / "a.txt"
    if change == "content_same_size":
        st = a.stat()
        a.write_text("ALPHA")
        os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))
    elif change == "content_other_size":
        a.write_text("alpha!")
    elif change == "mode":
        os.chmod(a, 0o600)
    elif change == "mtime":
        os.utime(a, ns=(1, 2))
    elif change == "rename":
        os.rename(a, root / "docs" / "c.txt")
    elif change == "case_only_rename":
        os.rename(a, root / "docs" / "A.txt")
    elif change == "new_file":
        (root / "new.txt").write_text("n")
    elif change == "removed_file":
        os.remove(a)
    elif change == "link_text":
        os.remove(root / "alias")
        os.symlink("docs/b.txt", root / "alias")
    elif change == "kind_file_to_dir":
        os.remove(root / "top.txt")
        os.mkdir(root / "top.txt")
    elif change == "root_mtime":
        os.utime(root, ns=(1, 2))
    elif change == "folder_mtime":
        os.utime(root / "photos", ns=(1, 2))
    assert root_of(scope) != before


def test_names_with_odd_characters_cannot_make_two_different_trees_look_the_same(tmp_path):
    """Newlines, colons, digits and NUL-lookalikes in names and link texts: the encoding is length-prefixed, so no ambiguity."""
    roots = set()
    for i, names in enumerate([("a\nb", "c"), ("a", "b\nc"), ("a:1", "b"), ("a", "1:b"), ("a\\0b", "c"), ("ab", "c")]):
        base = tmp_path / f"w{i}"
        (base / "tree").mkdir(parents=True)
        for n in names:
            (base / "tree" / n).write_text("x")
        os.utime(base / "tree", ns=(5, 5))
        for n in names:
            os.utime(base / "tree" / n, ns=(5, 5))
        roots.add(root_of(Scope(str(base / "tree"), "fdwalk")))
    assert len(roots) == 6


def test_the_root_does_not_depend_on_where_the_scope_lives(tmp_path):
    roots = []
    for name in ("one", "two/deeper"):
        base = tmp_path / name
        (base / "tree").mkdir(parents=True)
        (base / "tree" / "f.txt").write_text("same")
        os.utime(base / "tree" / "f.txt", ns=(7, 7))
        os.utime(base / "tree", ns=(7, 7))
        roots.append(root_of(Scope(str(base / "tree"), "fdwalk")))
    assert roots[0] == roots[1]


def test_unknown_modes_are_refused(world):
    scope, _ = world
    with pytest.raises(ValueError):
        build_manifest(scope, "fast")


def test_a_special_file_is_refused_with_the_same_rule_as_a_snapshot(world):
    scope, root = world
    os.mkfifo(root / "pipe")
    with pytest.raises(Rejected) as err:
        build_manifest(scope, "deep")
    assert err.value.rule == "R3.unsupported_object"


# --- stat mode -------------------------------------------------------------------------------------------------------------------
def test_stat_roots_and_deep_roots_never_compare_equal_even_for_the_same_tree(world):
    scope, _ = world
    assert root_of(scope, "stat") != root_of(scope, "deep")


def test_stat_mode_hashes_only_the_objects_the_plan_touches(world, monkeypatch):
    scope, root = world
    hashed = []
    real = manifest._hash_file
    monkeypatch.setattr(manifest, "_hash_file", lambda dir_fd, name, st: hashed.append(name) or real(dir_fd, name, st))
    root_of(scope, "stat", touched=[("docs", "a.txt")])
    assert hashed == ["a.txt"]
    hashed.clear()
    root_of(scope, "deep")
    assert sorted(hashed) == ["a.txt", "b.txt", "p.jpg", "top.txt"]


def test_a_touched_folder_hashes_every_file_beneath_it(world, monkeypatch):
    scope, _ = world
    hashed = []
    real = manifest._hash_file
    monkeypatch.setattr(manifest, "_hash_file", lambda dir_fd, name, st: hashed.append(name) or real(dir_fd, name, st))
    root_of(scope, "stat", touched=[("docs",)])
    assert sorted(hashed) == ["a.txt", "b.txt"]


def test_stat_mode_notices_a_changed_size_or_time_or_mode_of_any_file_even_untouched(world):
    scope, root = world
    before = root_of(scope, "stat")
    (root / "top.txt").write_text("topper")
    assert root_of(scope, "stat") != before
    before = root_of(scope, "stat")
    os.chmod(root / "photos" / "p.jpg", 0o600)
    assert root_of(scope, "stat") != before


def test_the_stat_mode_limit_is_real_an_untouched_file_edited_with_the_same_size_and_time_is_not_detected(world):
    """THE DOCUMENTED LIMIT (R23). This test states it so nobody believes `stat` is as strong as `deep`."""
    scope, root = world
    f = root / "top.txt"
    st = f.stat()
    stat_before, deep_before = root_of(scope, "stat", touched=[("docs",)]), root_of(scope, "deep")
    f.write_text("TOP")                                                       # same size (3 bytes), different content
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))                          # same modification time
    assert root_of(scope, "stat", touched=[("docs",)]) == stat_before         # stat mode cannot see it
    assert root_of(scope, "deep") != deep_before                              # deep mode does


def test_a_touched_file_is_hashed_again_when_its_size_or_time_changes_but_served_from_the_cache_when_they_do_not(world, monkeypatch):
    scope, root = world
    cache = HashCache()
    calls = []
    real = manifest._hash_file
    monkeypatch.setattr(manifest, "_hash_file", lambda dir_fd, name, st: calls.append(name) or real(dir_fd, name, st))
    touched = [("docs", "a.txt")]
    first = root_of(scope, "stat", touched=touched, cache=cache)
    assert calls == ["a.txt"]
    assert root_of(scope, "stat", touched=touched, cache=cache) == first and calls == ["a.txt"]      # cache hit: no second hash
    (root / "docs" / "a.txt").write_text("alpha, longer")
    assert root_of(scope, "stat", touched=touched, cache=cache) != first and calls == ["a.txt", "a.txt"]


def test_the_hash_cache_is_bounded(tmp_path):
    cache = HashCache(max_items=3)
    for i in range(10):
        cache.put((1, i, 1, 1), "h")
    assert len(cache) <= 3


def test_touched_by_a_plan_lists_every_path_it_names_resolved_through_the_scope(world):
    scope, root = world
    plan = validate_plan({"actions": [{"op": "move", "src": "docs/./a.txt", "dst": "photos/a.txt"}, {"op": "trash", "path": "alias"},
                                       {"op": "chmod", "path": "top.txt", "mode": "0600"}, {"op": "mkdir", "path": "newdir"}]})
    assert touched_by(scope, plan) == {("docs", "a.txt"), ("photos", "a.txt"), ("alias",), ("top.txt",), ("newdir",)}


# --- caps ------------------------------------------------------------------------------------------------------------------------
def test_more_entries_than_the_cap_is_rejected_with_the_reason(world):
    scope, _ = world
    with pytest.raises(Rejected) as err:
        build_manifest(scope, "deep", limits=Limits(max_entries=5))
    assert err.value.rule == "R23.too_many_entries" and "5" in err.value.message


def test_exactly_the_cap_is_allowed(world):
    scope, _ = world
    n = len(build_manifest(scope, "deep").entries)
    assert len(build_manifest(scope, "deep", limits=Limits(max_entries=n)).entries) == n
    with pytest.raises(Rejected):
        build_manifest(scope, "deep", limits=Limits(max_entries=n - 1))


def test_more_bytes_to_hash_than_the_cap_is_rejected_before_anything_is_hashed(world, monkeypatch):
    scope, _ = world
    monkeypatch.setattr(manifest, "_hash_file", lambda *a: pytest.fail("hashing started although the cap was exceeded"))
    with pytest.raises(Rejected) as err:
        build_manifest(scope, "deep", limits=Limits(max_hash_bytes=10))
    assert err.value.rule == "R23.too_many_bytes" and "10" in err.value.message


def test_in_stat_mode_only_the_bytes_that_would_be_hashed_count_toward_the_cap(world):
    scope, _ = world
    limits = Limits(max_hash_bytes=6)                                          # a.txt is 5 bytes; the whole scope is more than 6
    build_manifest(scope, "stat", touched=[("docs", "a.txt")], limits=limits)
    with pytest.raises(Rejected):
        build_manifest(scope, "deep", limits=limits)


def test_bytes_served_from_the_cache_do_not_count_toward_the_cap(world):
    scope, _ = world
    cache = HashCache()
    build_manifest(scope, "stat", touched=[("docs", "a.txt"), ("docs", "b.txt")], cache=cache)
    build_manifest(scope, "stat", touched=[("docs", "a.txt"), ("docs", "b.txt")], cache=cache, limits=Limits(max_hash_bytes=1))


def test_the_default_caps_are_the_numbers_of_the_requirement():
    assert Limits().max_entries == 100_000 and Limits().max_hash_bytes == 512 * 1024 * 1024


def test_limits_reject_nonsense_values():
    for bad in (0, -1, True, 1.5, None):
        with pytest.raises(ValueError):
            Limits(max_entries=bad)
        with pytest.raises(ValueError):
            Limits(max_hash_bytes=bad)


# --- the encoding must be unambiguous even for names that contain the characters a separator would use ---------------------
SEPARATORS = [":", "\n", "\0", ",", "\t", " ", "|", "/"]


@pytest.mark.parametrize("sep", [s for s in SEPARATORS if s != "/"])
def test_moving_a_separator_character_from_one_field_to_the_next_cannot_give_the_same_root(sep):
    """path 'a<sep>file' + kind 'x'  versus  path 'a' + kind 'file<sep>x'. A separator-based encoding cannot tell them apart."""
    from bones.manifest import Manifest, ManifestEntry, state_root
    root = ManifestEntry(".", "dir", None, 0, 0, None)
    one = Manifest("deep", (root, ManifestEntry(f"a{sep}file", "x", 1, 0o644, 1, "h")))
    two = Manifest("deep", (root, ManifestEntry("a", f"file{sep}x", 1, 0o644, 1, "h")))
    assert state_root(one) != state_root(two)


@pytest.mark.parametrize("sep", [s for s in SEPARATORS if s not in ("/", "\0")])
def test_one_entry_with_a_separator_in_its_name_cannot_look_like_two_entries(sep):
    from bones.manifest import Manifest, ManifestEntry, state_root
    root = ManifestEntry(".", "dir", None, 0, 0, None)
    two = Manifest("deep", (root, ManifestEntry("a", "file", 1, 0o644, 1, "h"), ManifestEntry("b", "file", 1, 0o644, 1, "h")))
    fake_name = f"a{sep}file{sep}1{sep}420{sep}1{sep}h\nb"
    one = Manifest("deep", (root, ManifestEntry(fake_name, "file", 1, 0o644, 1, "h")))
    assert state_root(one) != state_root(two)


def test_the_field_boundary_is_part_of_the_bytes_numbers_and_text_cannot_swap_places():
    from bones.manifest import Manifest, ManifestEntry, state_root
    root = ManifestEntry(".", "dir", None, 0, 0, None)
    one = Manifest("deep", (root, ManifestEntry("a", "file", 12, 0o644, 3, "h")))
    two = Manifest("deep", (root, ManifestEntry("a", "file", 1, 0o644, 23, "h")))
    assert state_root(one) != state_root(two)


def test_a_cached_digest_is_never_served_for_content_that_has_changed_size(world):
    """The root also covers the size, so a stale digest would still change it; the DIGEST in the entry itself must be right too.
    The file keeps its inode AND its modification time, only its size changes: the one case where a cache key without the size collides."""
    import hashlib
    scope, root = world
    cache = HashCache()
    touched = [("docs", "a.txt")]
    a = root / "docs" / "a.txt"
    st0 = os.stat(a)
    first = {e.path: e for e in build_manifest(scope, "stat", touched=touched, cache=cache).entries}["docs/a.txt"]
    assert first.detail == hashlib.sha256(b"alpha").hexdigest()
    with open(a, "r+b") as handle:                                            # same inode (edited in place), different size ...
        handle.write(b"alpha, much longer")
    os.utime(a, ns=(st0.st_atime_ns, st0.st_mtime_ns))                        # ... and the ORIGINAL modification time put back
    assert os.stat(a).st_ino == st0.st_ino and os.stat(a).st_mtime_ns == st0.st_mtime_ns and os.stat(a).st_size != st0.st_size
    again = {e.path: e for e in build_manifest(scope, "stat", touched=touched, cache=cache).entries}["docs/a.txt"]
    assert again.detail == hashlib.sha256(b"alpha, much longer").hexdigest()
    assert again.size == len(b"alpha, much longer")
