"""Scope enforcement regression tests (spec R2, task T2). Written FIRST: bones/scope.py does not exist yet.

The first test is the known bug: the earlier prototype accepted `../tree2/evil` because it compared
path strings (docs/KNOWN_SEED_ISSUES.md #1). The rest are the other adversarial paths: sibling
prefix variants, `..` after a symlink, Unicode lookalikes, trailing slashes, case differences,
absolute paths, symlink loops, NUL bytes.

API under test (proposed in the spec diff, task T2; change the spec first if it must change):
    bones.errors.Rejected                      exception with a non-empty `.rule` string naming the rule
    bones.scope.Scope(root, mode)              mode is "fdwalk" (baseline, always available) or "kernel" (openat2)
    bones.scope.kernel_mode_available() -> bool
    Scope.resolve(rel: str) -> ScopedPath      `.rel` is the normalised relative path, '/' separated
Semantics pinned by these tests:
  1. Paths must be relative. Absolute paths are rejected, even if they point inside the scope.
  2. `..` may never climb above the scope root at any point, even if the path later re-enters it by name.
  3. A symlink may be traversed only if its target is relative and stays beneath the root. Absolute targets,
     targets that climb out, and loops are rejected (the same rule as openat2 RESOLVE_BENEATH, so both modes agree).
  4. The final component is not followed: `link_out` names the symlink itself (inside scope); `link_out/` follows it.
  5. Components that do not exist are allowed (destinations); only existing prefixes are checked. Nothing is created.
  6. Names are literal: no Unicode normalisation, no case folding, no percent-decoding, backslash is an ordinary character.
  7. Empty paths and NUL bytes are rejected.
  8. A rejected path changes nothing on disk (names, kinds, sizes, mtimes, symlink targets).
Both modes must give the same verdict on every case. Linux only.
"""
import sys

import pytest

from bones.errors import Rejected
from bones.scope import Scope, kernel_mode_available
from tests.scope_layout import LOOKALIKE, build_layout, tree_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee (case-sensitive filesystem assumed)")

MODES = [
    "fdwalk",
    pytest.param(
        "kernel",
        marks=pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available on this kernel or sandbox"),
    ),
]

# (label, path). "<BASE>" and "<ROOT>" are replaced with the real absolute paths of the layout.
ESCAPES = [
    ("sibling prefix: the known bug", "../tree2/evil"),
    ("sibling prefix, existing file", "../tree2/secret.txt"),
    ("sibling prefix, sibling does not exist", "../tree-evil/x"),
    ("sibling prefix, trailing slash", "../tree2/"),
    ("sibling prefix, double slashes", "..//tree2//evil"),
    ("sibling prefix, dot-slash first", "./../tree2/evil"),
    ("parent folder itself", ".."),
    ("unrelated sibling", "../outside/secret.txt"),
    ("leave and re-enter by the root's own name", "../tree/top.txt"),
    ("leave via a middle dotdot and re-enter", "sub/../../tree/top.txt"),
    ("dotdot after a symlink that stays inside, climbing out", "deep_link/../../../tree2/evil"),
    ("dotdot after a symlink that leaves the scope", "link_out/../tree/top.txt"),
    ("through a symlink that leaves the scope", "link_out/secret.txt"),
    ("trailing slash follows a symlink that leaves the scope", "link_out/"),
    ("absolute symlink to outside", "link_abs_out/secret.txt"),
    ("absolute symlink even though it points inside", "link_abs_in/deeper/file.txt"),
    ("symlink loop", "loop_a/x"),
    ("absolute path to an outside file", "<BASE>/tree2/evil"),
    ("absolute path into the scope (relative paths only)", "<ROOT>/top.txt"),
    ("unicode lookalike sibling (Cyrillic e)", f"../{LOOKALIKE}/secret.txt"),
    ("case difference: sibling TREE", "../TREE/secret.txt"),
    ("case difference: leave and re-enter as TREE", "../TREE/top.txt"),
    ("NUL byte", "sub/\x00evil"),
    ("empty path", ""),
]

# (label, path, expected normalised `.rel`). Literal names must pass unchanged; this guards against over-rejecting
# and against implementations that normalise Unicode, fold case or decode percent escapes before checking.
LITERAL_OK = [
    ("scope root itself", ".", "."),
    ("plain file", "top.txt", "top.txt"),
    ("nested file", "sub/deeper/file.txt", "sub/deeper/file.txt"),
    ("leading dot-slash", "./sub/other.txt", "sub/other.txt"),
    ("double slash", "sub//other.txt", "sub/other.txt"),
    ("dotdot that stays inside", "sub/../top.txt", "top.txt"),
    ("trailing slash on a real folder", "sub/", "sub"),
    ("the symlink itself names an entry inside the scope", "link_out", "link_out"),
    ("destination that does not exist yet", "new_dir/new.txt", "new_dir/new.txt"),
    ("fullwidth dots are a literal name, not '..'", "\uff0e\uff0e/x", "\uff0e\uff0e/x"),
    ("two-dot leader U+2025 is a literal name", "\u2025/x", "\u2025/x"),
    ("fullwidth solidus is not a separator", "a\uff0fb", "a\uff0fb"),
    ("backslash is an ordinary character", "..\\tree2\\evil", "..\\tree2\\evil"),
    ("percent-encoded dots are literal", "%2e%2e/x", "%2e%2e/x"),
    ("three dots is a literal name", "...", "..."),
    ("a differently cased name is just another name inside the scope", "TOP.TXT", "TOP.TXT"),
]


@pytest.fixture
def layout(tmp_path):
    return build_layout(tmp_path)


def expand(layout, path: str) -> str:
    return path.replace("<BASE>", str(layout.base)).replace("<ROOT>", str(layout.root))


def verdict(scope, path: str) -> str:
    try:
        scope.resolve(path)
        return "accept"
    except Rejected:
        return "reject"


@pytest.mark.parametrize("mode", MODES)
def test_known_bug_sibling_prefix_is_rejected(layout, mode):
    """THE regression test: ../tree2/evil must be rejected and tree2 must stay untouched."""
    scope = Scope(layout.root, mode=mode)
    before = tree_state(layout.base)
    with pytest.raises(Rejected) as excinfo:
        scope.resolve("../tree2/evil")
    assert excinfo.value.rule, "a rejection must name the rule that rejected it"
    assert not (layout.base / "tree2" / "evil").exists()
    assert tree_state(layout.base) == before


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,path", ESCAPES, ids=[label for label, _ in ESCAPES])
def test_escape_is_rejected_and_changes_nothing(layout, mode, label, path):
    scope = Scope(layout.root, mode=mode)
    before = tree_state(layout.base)
    with pytest.raises(Rejected) as excinfo:
        scope.resolve(expand(layout, path))
    assert excinfo.value.rule, "a rejection must name the rule that rejected it"
    assert tree_state(layout.base) == before


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,path,expected", LITERAL_OK, ids=[label for label, _, _ in LITERAL_OK])
def test_literal_names_are_accepted_unchanged(layout, mode, label, path, expected):
    scope = Scope(layout.root, mode=mode)
    before = tree_state(layout.base)
    assert scope.resolve(path).rel == expected
    assert tree_state(layout.base) == before


@pytest.mark.parametrize("mode", MODES)
def test_traversing_a_symlink_that_stays_inside_is_allowed(layout, mode):
    resolved = Scope(layout.root, mode=mode).resolve("link_in_dir/deeper/file.txt")
    assert not resolved.rel.startswith("..") and not resolved.rel.startswith("/")


@pytest.mark.parametrize("mode", MODES)
def test_resolving_missing_components_creates_nothing(layout, mode):
    before = tree_state(layout.base)
    Scope(layout.root, mode=mode).resolve("brand_new/a/b/c.txt")
    assert not (layout.root / "brand_new").exists()
    assert tree_state(layout.base) == before


@pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available on this kernel or sandbox")
def test_both_modes_give_the_same_verdict_on_every_case(layout):
    fd, kernel = Scope(layout.root, mode="fdwalk"), Scope(layout.root, mode="kernel")
    cases = [expand(layout, p) for _, p in ESCAPES] + [p for _, p, _ in LITERAL_OK] + ["link_in_dir/deeper/file.txt"]
    disagreements = [(p, verdict(fd, p), verdict(kernel, p)) for p in cases if verdict(fd, p) != verdict(kernel, p)]
    assert disagreements == []
