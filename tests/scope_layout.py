"""Shared on-disk layout and helpers for the scope tests (standard library only).

Layout created under `base` (the approved scope is `base/tree`):

    base/
      tree/                      <- scope root
        top.txt
        sub/other.txt
        sub/deeper/file.txt
        link_in_dir  -> sub                 (relative symlink, stays inside)
        deep_link    -> sub/deeper          (relative symlink, stays inside)
        link_out     -> ../outside          (relative symlink that leaves the scope)
        link_abs_out -> <base>/outside      (absolute symlink to outside)
        link_abs_in  -> <base>/tree/sub     (absolute symlink that points inside)
        loop_a -> loop_b, loop_b -> loop_a  (symlink loop)
      tree2/secret.txt           <- sibling sharing the prefix "tree" (the known bug)
      <lookalike>/secret.txt     <- sibling whose name uses a Cyrillic "e" instead of Latin "e"
      TREE/secret.txt            <- sibling differing from "tree" only by case (Linux is case-sensitive)
      outside/secret.txt         <- unrelated sibling
      (no "tree-evil": it must not exist, to test nonexistent siblings)
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

LOOKALIKE = "tre\u0435"  # "tre" + CYRILLIC SMALL LETTER IE (U+0435), looks like "tree" minus one letter


@dataclass(frozen=True)
class Layout:
    base: Path
    root: Path


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def build_layout(base: Path) -> Layout:
    root = base / "tree"
    _write(root / "top.txt")
    _write(root / "sub" / "other.txt")
    _write(root / "sub" / "deeper" / "file.txt")
    os.symlink("sub", root / "link_in_dir")
    os.symlink("sub/deeper", root / "deep_link")
    os.symlink("../outside", root / "link_out")
    os.symlink(str(base / "outside"), root / "link_abs_out")
    os.symlink(str(root / "sub"), root / "link_abs_in")
    os.symlink("loop_b", root / "loop_a")
    os.symlink("loop_a", root / "loop_b")
    for sibling in ("tree2", LOOKALIKE, "TREE", "outside"):
        _write(base / sibling / "secret.txt", "secret")
    return Layout(base=base, root=root)


def tree_state(base: Path) -> dict[str, tuple]:
    """Everything under `base` that a scope check must never change: names, kinds, sizes,
    mtimes (files, folders, symlinks) and symlink targets. Reading it follows no symlinks."""
    state: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        here = os.lstat(dirpath)
        state[os.path.relpath(dirpath, base) + "/."] = (stat.S_IFMT(here.st_mode), here.st_mtime_ns)
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            target = os.readlink(p) if stat.S_ISLNK(st.st_mode) else None
            state[os.path.relpath(p, base)] = (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, target)
    return state
