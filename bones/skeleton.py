"""The proof that the apps stand on ONE skeleton (the Skeleton Crew idea: a lean skeleton, two distinct applications from it).

`build_report(repo)` reads the Python files with `ast` (it runs no code) and records, per app: the `bones` modules it imports directly, the ones it needs once
imports inside `bones` are followed, how many lines that is, and which control the app's own imports show (`bones.engine` = journal and undo, `bones.commit` =
staged commit). It also states the two boundary rules as facts the code can break: `bones` imports no app, and the apps import neither each other. Nothing
is typed in. `docs/skeleton.json` is this report, written by `python3 scripts/render_skeleton.py --write`; a test fails when the file is stale.

What it does not say: that the code is good, that a module is used on every path, or that two apps could not be written without a skeleton. It counts
imports and lines. Lines are the physical lines of `.py` files; tests, static files and caches are not counted. Standard library only."""
from __future__ import annotations

import ast
import json
import os
from typing import Any

SCHEMA = 1
MAX_BYTES = 1_000_000
SKIP_DIRS = {"__pycache__", "static", "tests"}
NAMES = {"apps/orbit": "ORBIT", "apps/second_chance": "Staged Pay"}
CONTROLS = {"bones.engine": "JOURNAL_UNDO", "bones.commit": "STAGED_COMMIT"}
COMMAND = "python3 scripts/render_skeleton.py --write"


class SkeletonError(Exception):
    """The folders are not what a checkout has, a file is not valid Python, or the report file is missing or not ours. The message never holds a path."""


def _py_files(folder: str) -> list[str]:
    out: list[str] = []
    for here, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        out.extend(os.path.join(here, f) for f in sorted(files) if f.endswith(".py"))
    return out


def _parse(path: str) -> tuple[ast.AST, int]:
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        return ast.parse(text), len(text.splitlines())
    except (OSError, SyntaxError, ValueError):
        raise SkeletonError(f"{os.path.basename(path)} cannot be read as Python") from None


def _module_name(folder: str, path: str) -> str | None:
    rel = os.path.relpath(path, folder)[:-3].replace(os.sep, ".")
    return None if rel.split(".")[-1] == "__init__" else "bones." + rel


def _bones_imports(tree: ast.AST, known: set[str], inside_bones: bool) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("bones."):
                    found.add(".".join(alias.name.split(".")[:2]))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == "bones" or node.level == 1 and inside_bones and not node.module:
                found.update("bones." + a.name for a in node.names)                       # `from bones import x` and `from . import x`
            elif node.level == 0 and node.module and node.module.startswith("bones."):
                found.add(".".join(node.module.split(".")[:2]))
            elif node.level == 1 and inside_bones and node.module:
                found.add("bones." + node.module.split(".")[0])                           # `from .x import y` inside bones
    return found & known


def _imported_apps(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
        for name in names:
            parts = name.split(".")
            if parts[0] == "apps":
                found.add("apps" if len(parts) == 1 else f"apps/{parts[1]}")
    return found


def build_report(repo: str) -> dict[str, Any]:
    bones_dir, apps_dir = os.path.join(repo, "bones"), os.path.join(repo, "apps")
    if not os.path.isdir(bones_dir) or not os.path.isdir(apps_dir):
        raise SkeletonError("the folders bones/ and apps/ are not both there")
    bones_files = _py_files(bones_dir)
    parsed = {p: _parse(p) for p in bones_files}
    modules = sorted(m for m in (_module_name(bones_dir, p) for p in bones_files) if m)
    if not modules:
        raise SkeletonError("bones/ holds no module")
    known = set(modules)
    lines_of = {m: parsed[p][1] for p in bones_files if (m := _module_name(bones_dir, p))}
    graph = {m: _bones_imports(parsed[p][0], known, True) - {m} for p in bones_files if (m := _module_name(bones_dir, p))}
    bones_import_apps = any(_imported_apps(tree) for tree, _ in parsed.values())

    def closure(start: set[str]) -> set[str]:
        seen, todo = set(), sorted(start)
        while todo:
            m = todo.pop()
            if m not in seen:
                seen.add(m)
                todo.extend(graph.get(m, ()))
        return seen

    app_folders = sorted(d for d in os.listdir(apps_dir) if os.path.isdir(os.path.join(apps_dir, d)) and d != "__pycache__" and _py_files(os.path.join(apps_dir, d)))
    if len(app_folders) < 2:
        raise SkeletonError("fewer than two apps under apps/")
    apps: list[dict[str, Any]] = []
    cross = False
    for name in app_folders:
        files = _py_files(os.path.join(apps_dir, name))
        direct: set[str] = set()
        lines = 0
        for path in files:
            tree, n = _parse(path)
            lines += n
            direct |= _bones_imports(tree, known, False)
            cross = cross or bool(_imported_apps(tree) - {f"apps/{name}", "apps"})
        needed = closure(direct)
        apps.append({"name": NAMES.get(f"apps/{name}", name), "folder": f"apps/{name}", "python_files": len(files), "lines": lines,
                     "bones_modules_direct": sorted(direct), "bones_modules": sorted(needed), "skeleton_lines_used": sum(lines_of[m] for m in needed),
                     "controls": sorted({CONTROLS[m] for m in direct if m in CONTROLS})})
    sets = [set(a["bones_modules"]) for a in apps]
    shared = set.intersection(*sets)
    only = {a["folder"]: sorted(set(a["bones_modules"]) - set().union(*(s for s, b in zip(sets, apps) if b is not a))) for a in apps}
    dsets = [set(a["bones_modules_direct"]) for a in apps]
    only_direct = {a["folder"]: sorted(set(a["bones_modules_direct"]) - set().union(*(s for s, b in zip(dsets, apps) if b is not a))) for a in apps}
    return {"schema": SCHEMA, "command": COMMAND,
            "method": "Python files read with ast (no code is run); imports counted directly and then through other bones modules; lines are physical lines of .py files "
                      "(tests, static files and caches excluded). It counts imports and lines; it does not judge quality.",
            "skeleton": {"folder": "bones", "python_files": len(bones_files), "modules": modules, "lines": sum(n for _, n in parsed.values()),
                         "unused_by_both": sorted(known - set().union(*sets))},
            "apps": apps, "shared": sorted(shared), "only": only, "shared_direct": sorted(set.intersection(*dsets)), "only_direct": only_direct,
            "rules": {"bones_imports_no_app": not bones_import_apps, "apps_import_each_other": cross}}


def load(folder: str) -> dict[str, Any]:
    """The committed report, for the hosted page. A missing or foreign file is an error, never a default."""
    path = os.path.join(folder, "skeleton.json")
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise SkeletonError("skeleton.json is too large")
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except OSError:
        raise SkeletonError("skeleton.json is missing or unreadable") from None
    except ValueError:
        raise SkeletonError("skeleton.json is not valid JSON") from None
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA or not isinstance(value.get("apps"), list) or not isinstance(value.get("skeleton"), dict)
            or not isinstance(value.get("shared"), list) or not isinstance(value.get("rules"), dict)):
        raise SkeletonError("skeleton.json is not a schema 1 report")
    return value
