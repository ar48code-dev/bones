"""Shared helpers and Hypothesis strategies for tests that need random trees on a real disk.

The trees deliberately contain what the earlier prototype's generator never produced (docs/KNOWN_SEED_ISSUES.md #1):
`..` and sibling-prefix paths (`../tree2/evil`), symlinks that stay inside, leave, loop or dangle, 255-byte and 256-byte
names, Unicode (lookalike, composed vs decomposed), literal `%2e%2e` and backslash names, existing and missing targets,
restrictive permission bits (no read, no search, no write), and umask variation.

Layout under `base`: `tree/` is the scope; `tree2/secret.txt` and `outside/secret.txt` are siblings that must never change.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path

from hypothesis import strategies as st

from bones.actions import Chmod, Copy, Mkdir, Move, Trash
from bones.fsstate import Entry, Parts, Snapshot, take
from bones.scope import Scope

LOOKALIKE = "tre\u0435"
LONG255 = "x" * 255
TOO_LONG = "y" * 256
NAMES = ["a", "b", "c", "d.txt", "e.txt", "f", "A", "tree", "tree2", "tree-evil", "\u00e9", "e\u0301", LOOKALIKE,
         "%2e%2e", "...", "a\\b", "sp ace", LONG255, "\u4e2d\u6587"]
FILE_MODES = [0o644] * 8 + [0o600] * 4 + [0o755] * 2 + [0o400, 0o200, 0o000]
DIR_MODES = [0o755] * 16 + [0o700] * 2 + [0o555, 0o500, 0o300, 0o000]
CONTENTS = [b"", b"x", b"hello", b"hello", b"same bytes", b"\x00\x01\x02"]
UMASKS = [0o022, 0o022, 0o077, 0o002, 0o027, 0o000, 0o222]


@dataclass(frozen=True)
class Node:
    kind: str                   # "file" | "dir" | "symlink"
    mode: int = 0o644
    content: bytes = b""
    target: str = ""


Spec = dict[Parts, Node]


# --- building and observing real trees -------------------------------------------------------------------------------

def build(base: Path, spec: Spec) -> Path:
    """Create `base/tree` (+ siblings) from the spec. Directories and files are created permissive, then the spec's
    modes are applied deepest-first so a restrictive parent never blocks its own children."""
    root = base / "tree"
    root.mkdir(parents=True)
    for sibling in ("tree2", "outside"):
        (base / sibling).mkdir()
        (base / sibling / "secret.txt").write_text("secret")
    for parts in sorted(spec, key=lambda p: (len(p), p)):
        node, path = spec[parts], root.joinpath(*parts)
        if node.kind == "dir":
            path.mkdir()
        elif node.kind == "file":
            path.write_bytes(node.content)
        else:
            os.symlink(node.target, path)
    for parts in sorted(spec, key=lambda p: (-len(p), p)):
        if spec[parts].kind != "symlink":
            os.chmod(root.joinpath(*parts), spec[parts].mode)
    return root


def grant_all(root: Path) -> dict[Parts, int]:
    """Make every folder and file owner-accessible (top-down) and return the real modes found. Symlinks are left alone."""
    modes: dict[Parts, int] = {}

    def visit(path: Path, parts: Parts) -> None:
        st_ = os.lstat(path)
        modes[parts] = stat.S_IMODE(st_.st_mode)
        if stat.S_ISDIR(st_.st_mode):
            os.chmod(path, 0o700)
            for child in sorted(os.listdir(path)):
                visit(path / child, (*parts, child))
        elif stat.S_ISREG(st_.st_mode):
            os.chmod(path, 0o600)
        else:
            modes.pop(parts)

    visit(root, ())
    return modes


def restore_modes(root: Path, modes: dict[Parts, int]) -> None:
    for parts in sorted(modes, key=lambda p: (-len(p), p)):
        os.chmod(root.joinpath(*parts), modes[parts])


def make_removable(root: Path) -> None:
    """Undo restrictive modes so a temporary directory can be deleted."""
    if root.exists():
        grant_all(root)


def observe(scope: Scope, root: Path) -> Snapshot:
    """`take`, but able to read trees that contain unreadable folders: grants access, reads, restores the real modes,
    and reports the real modes in the snapshot."""
    modes = grant_all(root)
    try:
        snap = take(scope)
    finally:
        restore_modes(root, modes)
    return Snapshot({p: (replace(e, mode=modes[p]) if p in modes else e) for p, e in snap.entries.items()})


def outside_state(base: Path) -> dict:
    """What must never change: the two sibling folders."""
    out = {}
    for sibling in ("tree2", "outside"):
        for dirpath, dirnames, filenames in os.walk(base / sibling):
            for name in dirnames + filenames:
                p = os.path.join(dirpath, name)
                st_ = os.lstat(p)
                out[os.path.relpath(p, base)] = (stat.S_IFMT(st_.st_mode), st_.st_size, st_.st_mtime_ns)
    return out


# --- strategies --------------------------------------------------------------------------------------------------------

names = st.sampled_from(NAMES)
SYMLINK_TARGETS = ["a", "b", "b/c", "d.txt", "..", "../tree2/secret.txt", "../outside", "../tree/a", "/etc", "/", ".",
                   "nowhere", "loop", "a/../b", "tree2", "../tree2/evil", "a/", "./a"]


@st.composite
def tree_specs(draw, max_nodes: int = 14) -> Spec:
    spec: Spec = {}
    for _ in range(draw(st.integers(0, max_nodes))):
        parts = tuple(draw(st.lists(names, min_size=1, max_size=3)))
        if parts in spec:
            continue
        ancestors = [parts[:i] for i in range(1, len(parts))]
        if any(a in spec and spec[a].kind != "dir" for a in ancestors):
            continue  # a parent is a file or a link: skip this node
        kind = draw(st.sampled_from(["file", "file", "file", "dir", "dir", "symlink", "symlink"]))
        for a in ancestors:
            spec.setdefault(a, Node("dir", draw(st.sampled_from(DIR_MODES))))
        if kind == "dir":
            spec[parts] = Node("dir", draw(st.sampled_from(DIR_MODES)))
        elif kind == "file":
            spec[parts] = Node("file", draw(st.sampled_from(FILE_MODES)), draw(st.sampled_from(CONTENTS)))
        else:
            existing = ["/".join(p) for p in spec]
            target = draw(st.sampled_from(SYMLINK_TARGETS + existing + [LONG255, "/".join(parts)]))
            spec[parts] = Node("symlink", target=target)
    return spec


PIECES = st.sampled_from(NAMES + [".."] * 4 + ["."] * 2 + [""] * 2)
ATTACKS = ["../tree2/evil", "../tree2/secret.txt", "../outside/secret.txt", "..", "../tree/a", "/etc/passwd", "",
           "a\x00b", TOO_LONG, "a/" + TOO_LONG, "../" + LOOKALIKE + "/x", "sub/../../tree2/x", ".", "./", "a/..", "a/../..",
           "%2e%2e/x", "a//b", "a/./b", "a/b/", "link/..", "loop/x"]


def path_strategy(spec: Spec):
    existing = ["/".join(p) for p in spec] or ["a"]
    decorated = st.builds(lambda p, pre, suf: pre + p + suf, st.sampled_from(existing),
                          st.sampled_from(["", "", "", "./", "../tree/", "b/../", "../tree2/", "a/../../tree/"]),
                          st.sampled_from(["", "", "", "/", "/.", "/..", "/x", "/../x"]))
    raw = st.lists(PIECES, min_size=0, max_size=5).map("/".join)
    return st.one_of(decorated, decorated, raw, st.sampled_from(ATTACKS), st.sampled_from(existing))


def hostile_action_strategy(spec: Spec):
    """Paths of every shape, mostly invalid: this is where rejection parity is tested."""
    path = path_strategy(spec)
    return st.one_of(
        st.builds(Move, src=path, dst=path),
        st.builds(Mkdir, path=path),
        st.builds(Trash, path=path),
        st.builds(Copy, src=path, dst=path),
        st.builds(Chmod, path=path, mode=st.sampled_from(["0600", "0644", "0755"])),
    )


def likely_valid_action_strategy(spec: Spec):
    """Existing sources, fresh names inside existing folders: this is where acceptance parity is tested (without it
    only about 3 steps in 100 were accepted)."""
    nodes = {"/".join(p): n for p, n in spec.items()}
    files = [p for p, n in nodes.items() if n.kind == "file"] or ["a"]
    anything = [p for p, n in nodes.items() if n.kind != "symlink"] or ["a"]
    folders = ["", *[p for p, n in nodes.items() if n.kind in ("dir", "symlink")]]
    fresh = st.sampled_from([n for n in NAMES if n not in nodes] + ["fresh", "fresh2"])
    in_folder = st.builds(lambda folder, name: f"{folder}/{name}" if folder else name, st.sampled_from(folders), fresh)
    unreadable = [p for p, n in nodes.items() if n.kind == "file" and not n.mode & 0o400]
    unsearchable = [p for p, n in nodes.items() if n.kind == "dir" and n.mode & 0o100 == 0]
    targeted = []
    if unreadable:  # found by the mutation check: copying or trashing an unreadable file was almost never generated
        targeted += [st.builds(Copy, src=st.sampled_from(unreadable), dst=in_folder), st.builds(Trash, path=st.sampled_from(unreadable))]
    if unsearchable:
        targeted += [st.builds(Move, src=st.sampled_from(unsearchable), dst=in_folder), st.builds(Trash, path=st.sampled_from(unsearchable))]
    parents = {p[:-1] for p in spec if len(p) > 1}  # folders that have children
    read_only = ["/".join(p) for p, n in spec.items() if n.kind == "dir" and n.mode & 0o200 == 0 and p in parents]
    if read_only:  # no write permission on a folder that has children: entries cannot be removed or added
        targeted += [st.builds(Trash, path=st.sampled_from(read_only)), st.builds(Move, src=st.sampled_from(read_only), dst=in_folder)]
    return st.one_of(*targeted, *targeted,
        st.builds(Move, src=st.sampled_from(anything), dst=in_folder),
        st.builds(Move, src=st.sampled_from(anything), dst=in_folder),
        st.builds(Mkdir, path=in_folder),
        st.builds(Copy, src=st.sampled_from(files), dst=in_folder),
        st.builds(Trash, path=st.sampled_from(anything)),
        st.builds(Chmod, path=st.sampled_from(files), mode=st.sampled_from(["0600", "0644", "0755"])),
    )


def action_strategy(spec: Spec):
    return st.one_of(likely_valid_action_strategy(spec), likely_valid_action_strategy(spec), hostile_action_strategy(spec))


def _readable(spec: Spec) -> Spec:
    """Same tree with owner access forced on: the engine must be able to read (hash) everything it snapshots."""
    out: Spec = {}
    for parts, node in spec.items():
        if node.kind == "file":
            out[parts] = Node("file", node.mode | 0o600, node.content)
        elif node.kind == "dir":
            out[parts] = Node("dir", node.mode | 0o700)
        else:
            out[parts] = node
    return out


def readable_tree_specs(max_nodes: int = 14):
    """Random trees the engine can snapshot: still symlinks (inside, outside, loops, dangling), long names, Unicode, odd modes."""
    return tree_specs(max_nodes).map(_readable)


def draw_valid_steps(data, spec: Spec, snapshot, *, umask: int, enforce_permissions: bool, limit: int = 4):
    """Draw candidate actions and keep, in order, those the simulator accepts on the state left by the previous ones.
    Returns (actions, predicted_final_snapshot). The generator is the hostile one plus the likely-valid one."""
    from bones.errors import Rejected
    from bones.simulate import simulate_step

    candidates = data.draw(st.lists(action_strategy(spec), min_size=1, max_size=10))
    actions, state = [], snapshot
    for candidate in candidates:
        try:
            state = simulate_step(state, candidate, umask=umask, enforce_permissions=enforce_permissions)
        except Rejected:
            continue
        actions.append(candidate)
        if len(actions) >= limit:
            break
    return actions, state
