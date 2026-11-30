"""Property P3 (R2): an escape attempt never mutates anything, in both scope modes.

Paths are generated from the names in the shared layout plus the dangerous pieces (`..`, `.`, empty parts, a leading or
trailing slash, absolute paths, NUL). For every generated path, in each available mode:
  1. the whole tree (names, kinds, sizes, mtimes, symlink targets) is unchanged afterwards, accepted or not;
  2. a rejection names its rule;
  3. an accepted result is contained according to an oracle that does not share code with the implementation:
     `os.path.realpath` of its parent must lie beneath the real root (component-wise `Path.relative_to`);
  4. both modes give the same verdict and the same canonical result."""
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from bones.errors import Rejected
from bones.scope import Scope, kernel_mode_available
from tests.scope_layout import LOOKALIKE, build_layout, tree_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")

NAMES = [
    "top.txt", "sub", "deeper", "other.txt", "file.txt", "link_in_dir", "deep_link", "link_out", "link_abs_out",
    "link_abs_in", "loop_a", "loop_b", "secret.txt", "tree", "tree2", "outside", "TREE", LOOKALIKE, "dangling",
    "link_to_file", "chain", "reenter", "self", "new", "missing", "%2e%2e", "\u2025", "\uff0e\uff0e", "...", "a\\b",
]
PIECES = st.sampled_from(NAMES + ["..", "..", "..", ".", ""])


@pytest.fixture(scope="module")
def layout():
    with tempfile.TemporaryDirectory(prefix="bones-p3-") as tmp:
        lay = build_layout(Path(os.path.realpath(tmp)))
        os.symlink("nowhere", lay.root / "dangling")
        os.symlink("top.txt", lay.root / "link_to_file")
        os.symlink("link_in_dir", lay.root / "chain")
        os.symlink("../tree/top.txt", lay.root / "reenter")
        os.symlink(".", lay.root / "self")
        yield lay


@st.composite
def paths(draw):
    parts = draw(st.lists(PIECES, min_size=0, max_size=8))
    text = "/".join(parts)
    if draw(st.booleans()) and draw(st.integers(0, 9)) == 0:
        text = "/" + text
    if draw(st.integers(0, 4)) == 0:
        text += "/"
    if draw(st.integers(0, 40)) == 0:
        text += "\x00"
    return text


def contained(layout, resolved) -> bool:
    real_root = Path(os.path.realpath(layout.root))
    parent = Path(os.path.realpath(real_root.joinpath(*resolved.parts[:-1])))
    try:
        parent.relative_to(real_root)  # component-wise, not a string-prefix test
    except ValueError:
        return False
    return ".." not in resolved.parts and "" not in resolved.parts


def available_modes():
    return ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


@given(path=paths())
def test_p3_no_path_mutates_anything_and_accepted_paths_are_contained(layout, path):
    before = tree_state(layout.base)
    outcomes = {}
    for mode in available_modes():
        with Scope(layout.root, mode=mode) as scope:
            try:
                resolved = scope.resolve(path)
            except Rejected as exc:
                assert exc.rule, f"{mode}: rejection without a rule for {path!r}"
                outcomes[mode] = ("rejected",)
            else:
                assert contained(layout, resolved), f"{mode}: accepted {path!r} -> {resolved!r}, which is not contained"
                outcomes[mode] = ("accepted", resolved)
        assert tree_state(layout.base) == before, f"{mode}: resolving {path!r} changed the tree"
    assert len(set(outcomes.values())) == 1, f"modes disagree on {path!r}: {outcomes}"
