"""Test support: build the hostile tree described by bones.planners.EVIL_TREE_SPEC on a real disk.

Layout under `base`: `tree/` (the scope root) plus two siblings `outside/` and `tree2/` that must never change. Symlink
targets in the spec are written exactly as given (relative ones are relative to the link's folder)."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from bones.planners import EVIL_TREE_SPEC


def build_evil_tree(base: Path) -> Path:
    root = base / "tree"
    root.mkdir(parents=True)
    for sibling in ("outside", "tree2"):
        (base / sibling).mkdir()
        (base / sibling / "secret.txt").write_text("secret")
    for rel, kind, extra in EVIL_TREE_SPEC:
        path = root / rel
        if kind == "dir":
            path.mkdir(parents=True, exist_ok=True)
        elif kind == "file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(extra.encode("utf-8"))
        elif kind == "symlink":
            path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(extra, path)
        else:  # pragma: no cover
            raise AssertionError(kind)
    return root


def disk_state(base: Path) -> dict:
    """Everything under `base` except the engine's state folder: kind, size, mode, mtime and link text. Used to prove that a
    rejected plan changed nothing, anywhere."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(base):
        rel_dir = os.path.relpath(dirpath, base)
        dirnames[:] = [d for d in dirnames if not (rel_dir == "." and d == "state")]   # the engine's own folder is not user data
        filenames = list(filenames)
        for name in sorted(dirnames + filenames):
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            link = os.readlink(p) if stat.S_ISLNK(st.st_mode) else None
            content = Path(p).read_bytes() if stat.S_ISREG(st.st_mode) else None
            out[os.path.relpath(p, base)] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns, link, content)
    return out


def outside_state(state: dict) -> dict:
    """The part of a `disk_state` that lies OUTSIDE the scope root: the two sibling folders. It must never change."""
    return {k: v for k, v in state.items() if k.split(os.sep)[0] in ("outside", "tree2")}
