"""P17: changing any manifest field changes the state root (R23).

Part 1 works on in-memory manifests: for random manifests, changing ANY ONE field of ANY ONE entry (path, kind, size, mode,
modification time, content hash or link text), adding an entry, removing an entry or reordering the encoding of two entries gives a
different root. This is the injectivity the approval token relies on. Part 2 works on real random trees on a real disk: `deep` agrees
with the independent snapshot traversal, is stable, and changes after each kind of real edit. Part 3 measures the documented `stat`
limit instead of only asserting it."""
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import assume, given, settings, strategies as st

from bones.fsstate import take
from bones.manifest import Manifest, ManifestEntry, build_manifest, manifest_from_snapshot, state_root
from bones.scope import Scope
from tests.fs_helpers import build, make_removable, readable_tree_specs

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")

path_part = st.text(alphabet=st.characters(min_codepoint=1, max_codepoint=0x2FF, blacklist_characters="/"), min_size=1, max_size=8)
sha = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
big = st.integers(0, 2**63)


@st.composite
def entries(draw):
    kind = draw(st.sampled_from(["file", "dir", "symlink"]))
    path = "/".join(draw(st.lists(path_part, min_size=1, max_size=3)))
    mtime = draw(big)
    if kind == "file":
        return ManifestEntry(path, "file", draw(st.integers(0, 10**9)), draw(st.integers(0, 0o7777)), mtime, draw(sha))
    if kind == "dir":
        return ManifestEntry(path, "dir", None, draw(st.integers(0, 0o7777)), mtime, None)
    return ManifestEntry(path, "symlink", None, None, mtime, draw(st.text(max_size=12)))


@st.composite
def manifests(draw):
    items = draw(st.lists(entries(), min_size=1, max_size=8, unique_by=lambda e: e.path))
    items.sort(key=lambda e: os.fsencode(e.path))
    return Manifest(draw(st.sampled_from(["deep", "stat"])), (ManifestEntry(".", "dir", None, 0o755, 1, None), *items))


def other(value, data):
    """Some value different from `value` of the same sort."""
    if isinstance(value, int):
        return value + data.draw(st.integers(1, 10**6))
    if isinstance(value, str):
        return value + data.draw(st.sampled_from(["x", "0", "\n", ":", "1:"]))
    raise AssertionError(value)


# --- part 1: the encoding is injective on every field -------------------------------------------------------------------------
@settings(max_examples=300)
@given(m=manifests(), data=st.data())
def test_changing_any_one_field_of_any_one_entry_changes_the_root(m, data):
    index = data.draw(st.integers(1, len(m.entries) - 1))
    e = m.entries[index]
    fields = [f for f in ("path", "kind", "size", "mode", "mtime_ns", "detail") if getattr(e, f) is not None]
    field = data.draw(st.sampled_from(fields))
    new = other(getattr(e, field), data) if field != "kind" else data.draw(st.sampled_from([k for k in ("file", "dir", "symlink") if k != e.kind]))
    changed = replace(e, **{field: new})
    items = list(m.entries)
    items[index] = changed
    items.sort(key=lambda x: os.fsencode(x.path))                    # a real manifest is always sorted by path bytes
    assume(len({x.path for x in items}) == len(items))                # and has one entry per path
    assert state_root(Manifest(m.mode, tuple(items))) != state_root(m), f"changing {field} of {e.path!r} did not change the root"


@settings(max_examples=200)
@given(m=manifests(), extra=entries())
def test_adding_or_removing_an_entry_changes_the_root(m, extra):
    assume(extra.path not in {e.path for e in m.entries})
    added = Manifest(m.mode, (*m.entries, extra))
    assert state_root(added) != state_root(m)
    assert state_root(Manifest(m.mode, m.entries[:-1])) != state_root(m)


@settings(max_examples=200)
@given(m=manifests())
def test_the_mode_is_part_of_the_root(m):
    flipped = Manifest("stat" if m.mode == "deep" else "deep", m.entries)
    assert state_root(flipped) != state_root(m)


SEPARATOR_RICH = st.text(alphabet=st.sampled_from(list(":\n\t,| 0123456789ab")), min_size=1, max_size=6)


@settings(max_examples=300)
@given(left=SEPARATOR_RICH, right=SEPARATOR_RICH, cut=st.integers(0, 12))
def test_moving_the_boundary_between_neighbouring_fields_changes_the_root(left, right, cut):
    """The classic ambiguity: the same characters split differently between two fields. The alphabet is made of exactly the characters
    a separator-based encoding would use (colon, newline, tab, comma, bar, space, digits), so such an encoding would collide here."""
    joined = left + right
    k = 1 + cut % (len(joined) - 1) if len(joined) > 1 else 1
    first, second = joined[:k], joined[k:]
    assume(second and (first, second) != (left, right))
    root = ManifestEntry(".", "dir", None, 0, 0, None)
    one = Manifest("deep", (root, ManifestEntry("x", "file", 1, 0o644, 1, None),))
    # the SAME concatenated text split at different places between the link text of one symlink and the path of the entry before it
    a = Manifest("deep", (root, ManifestEntry(left, "symlink", None, None, 1, right),))
    b = Manifest("deep", (root, ManifestEntry(first, "symlink", None, None, 1, second),))
    assert state_root(a) != state_root(b)
    assert state_root(one) != state_root(a)


# --- part 2: real trees --------------------------------------------------------------------------------------------------------
@settings(max_examples=60)
@given(spec=readable_tree_specs(), data=st.data())
def test_on_real_trees_deep_matches_the_snapshot_oracle_and_every_edit_changes_the_root(spec, data):
    with tempfile.TemporaryDirectory(prefix="bones-p17-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        scope = None
        try:
            scope = Scope(root, mode="fdwalk")
            files = sorted(p for p, n in spec.items() if n.kind == "file" and p)
            assume(files)
            target = root / "/".join(data.draw(st.sampled_from(files)))
            os.chmod(target, 0o644)                                                # normalise FIRST, so the baseline below includes it
            st_before = target.stat()
            deep = build_manifest(scope, "deep")
            assert deep.entries == manifest_from_snapshot(take(scope)).entries
            before = state_root(deep)
            assert state_root(build_manifest(scope, "deep")) == before            # stable when nothing changed
            edit = data.draw(st.sampled_from(["append", "same_size_same_time", "mode", "mtime", "rename"]))
            if edit == "append":
                with open(target, "ab") as handle:
                    handle.write(b"!")
            elif edit == "same_size_same_time":
                size = st_before.st_size
                assume(size > 0)
                current = target.read_bytes()
                target.write_bytes(bytes((b + 1) % 256 for b in current))
                os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            elif edit == "mode":
                os.chmod(target, 0o600)                                                                # differs from the 0o644 the baseline saw
            elif edit == "mtime":
                os.utime(target, ns=(1, st_before.st_mtime_ns + 1_000_000_007))                     # a modification time that really is different
            else:
                os.rename(target, target.with_name("RENAMED-" + target.name)) if len(target.name) < 240 else assume(False)
            assert state_root(build_manifest(scope, "deep")) != before, f"edit {edit} did not change the deep root"
        finally:
            if scope:
                scope.close()
            make_removable(root)


# --- part 3: the documented stat limit, measured -------------------------------------------------------------------------------
@settings(max_examples=40)
@given(spec=readable_tree_specs(), data=st.data())
def test_the_stat_limit_is_exactly_what_the_documentation_says(spec, data):
    """An UNTOUCHED file edited with the same size and the same modification time: `stat` does not see it, `deep` does.
    Any other kind of edit of an untouched file IS seen by `stat`."""
    with tempfile.TemporaryDirectory(prefix="bones-p17s-") as tmp:
        base = Path(os.path.realpath(tmp))
        root = build(base, spec)
        scope = None
        try:
            scope = Scope(root, mode="fdwalk")
            files = sorted(p for p, n in spec.items() if n.kind == "file" and p and len(spec[p].content) > 0)
            assume(files)
            target = root / "/".join(data.draw(st.sampled_from(files)))
            os.chmod(target, 0o644)
            st_before = target.stat()
            stat_before, deep_before = state_root(build_manifest(scope, "stat")), state_root(build_manifest(scope, "deep"))
            target.write_bytes(bytes((b + 1) % 256 for b in target.read_bytes()))
            os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            assert state_root(build_manifest(scope, "stat")) == stat_before, "stat mode saw a same-size same-time edit (the limit is gone: update the docs)"
            assert state_root(build_manifest(scope, "deep")) != deep_before, "deep mode missed a same-size same-time edit"
            with open(target, "ab") as handle:                                   # a size change is visible even without hashing
                handle.write(b"!")
            assert state_root(build_manifest(scope, "stat")) != stat_before
        finally:
            if scope:
                scope.close()
            make_removable(root)
