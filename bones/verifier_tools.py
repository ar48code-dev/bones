"""T16 (R27, R29): the logic behind the MCP server's five tools. Standard library only; the MCP SDK is not needed here.

The server in `mcp/bones_mcp.py` is a thin shell around these functions. They read, check and report. They never change a user's files:
there is no function here that applies, undoes, commits or approves a plan, and this module does not import the engine or the approver.

Folders come from the server's configuration (environment variables read once at start), never from the caller, and every path the caller
names is resolved with realpath and checked to be inside the configured folder. Results are plain JSON values."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .actions import validate_plan
from .errors import Rejected
from .fsstate import Entry, Snapshot, rel_of, take
from .fuzz import KINDS, run_fuzz as _run_fuzz
from .journal import verify_journal
from .scope import Scope
from .simulate import default_enforce_permissions, simulate_plan

SCOPE_ENV, STATE_ENV, REPO_ENV = "BONES_MCP_SCOPE", "BONES_MCP_STATE", "BONES_MCP_REPO"
MAX_FUZZ_TRIALS = 200
MAX_SEED = 2**63 - 1
MAX_LISTED = 200
REQUIREMENTS = tuple(range(1, 30))
PYTEST_TIMEOUT_S = 1500
EXHAUSTIVE_SWEEP = "tests/properties/test_p15_exhaustive_crash_points.py"
_R_TAG = re.compile(r"(?<![A-Za-z0-9_])R([1-9][0-9]?)(?![0-9A-Za-z_])")
FUZZ_LABEL = "Random testing is evidence, not proof. This run uses the real engine in temporary folders and writes no file."
SIM_LABEL = "Simulation only: nothing was changed"
COVERAGE_BASIS = ("A requirement counts as covered when its number appears in the docstring of a test file and that file's tests pass. "
                  "This shows tests exist and pass. It does not show they are sufficient.")


class ToolError(Exception):
    """The request itself is wrong (bad argument, missing configuration). `.code` is a short word the server returns to the caller."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code, self.message = code, message
        super().__init__(f"{code}: {message}" if message else code)


@dataclass(frozen=True)
class ToolConfig:
    scope_root: str | None = None      # the folder a plan is simulated against (read only)
    state_root: str | None = None      # the folder that holds journals to verify (read only)
    repo_root: str | None = None       # this repository, for contract_status


def _folder(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if not value:
        return None
    real = os.path.realpath(value)
    if not os.path.isdir(real):
        raise ToolError("bad_config", f"{name} is not a folder")
    return real


def config_from_env(env: Mapping[str, str]) -> ToolConfig:
    return ToolConfig(_folder(env, SCOPE_ENV), _folder(env, STATE_ENV), _folder(env, REPO_ENV))


# --- validate_plan -------------------------------------------------------------------------------------------------------
def validate_plan_tool(plan: Any) -> dict[str, Any]:
    try:
        typed = validate_plan(plan)
    except Rejected as exc:
        return {"ok": False, "rule": exc.rule, "message": exc.message, "failed_step": exc.step}
    return {"ok": True, "risk_badge": typed.risk_badge.value, "controls": sorted({c.value for c in typed.controls}), "actions": len(typed.actions)}


# --- simulate_plan -------------------------------------------------------------------------------------------------------
def _current_umask() -> int:
    old = os.umask(0)
    os.umask(old)
    return old


def _same_at_e2(a: Entry, b: Entry) -> bool:
    return (a.kind, a.mode, a.size, a.digest, a.target) == (b.kind, b.mode, b.size, b.digest, b.target)


def _listed(paths: list[str]) -> list[str]:
    return paths[:MAX_LISTED]


def simulate_plan_tool(config: ToolConfig, plan: Any) -> dict[str, Any]:
    if config.scope_root is None:
        raise ToolError("no_scope", f"the server was started without {SCOPE_ENV}")
    try:
        typed = validate_plan(plan)
    except Rejected as exc:
        return {"ok": False, "rule": exc.rule, "message": exc.message, "failed_step": exc.step, "label": SIM_LABEL}
    with Scope(config.scope_root, "fdwalk") as scope:
        before = take(scope)
    sim = simulate_plan(before, typed, umask=_current_umask(), enforce_permissions=default_enforce_permissions())
    if not sim.ok:
        step = sim.steps[sim.failed_step]
        return {"ok": False, "rule": step.rule or "R3.rejected", "message": step.message, "failed_step": sim.failed_step, "label": SIM_LABEL}
    after: Snapshot = sim.final
    old, new = before.entries, after.entries
    added = sorted(rel_of(p) for p in new if p not in old)
    removed = sorted(rel_of(p) for p in old if p not in new)
    changed = sorted(rel_of(p) for p in new if p in old and p != () and not _same_at_e2(old[p], new[p]))
    return {"ok": True, "risk_badge": typed.risk_badge.value, "controls": sorted({c.value for c in typed.controls}), "actions": len(typed.actions),
            "added": _listed(added), "removed": _listed(removed), "changed": _listed(changed),
            "truncated": max(len(added), len(removed), len(changed)) > MAX_LISTED, "label": SIM_LABEL}


# --- verify_journal ------------------------------------------------------------------------------------------------------
def _inside(root: str, path: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def verify_journal_tool(config: ToolConfig, name: Any = None) -> dict[str, Any]:
    if config.state_root is None:
        raise ToolError("no_state_root", f"the server was started without {STATE_ENV}")
    root = config.state_root
    if name is None:
        target = root
    else:
        if not isinstance(name, str) or not name or "\0" in name or os.path.isabs(name) or ".." in name.split("/"):
            raise ToolError("bad_argument", "give the name of a folder inside the state root, with no '..' and no absolute path")
        target = os.path.realpath(os.path.join(root, name))
        if not _inside(root, target):
            raise ToolError("outside_state_root", "that folder is not inside the state root")
    if not os.path.isdir(target):
        raise ToolError("not_found", "no such journal folder")
    result = verify_journal(target)
    return {"ok": result.ok, "records": result.count, "head": result.head, "unanchored": result.unanchored, "torn_tail": result.torn_tail,
            "explanation": result.explain(), "problems": [{"index": p.index, "reason": p.reason} for p in result.problems[:10]],
            "label": "Read only: the journal files were not changed"}


# --- run_fuzz -------------------------------------------------------------------------------------------------------------
def _int(value: Any, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ToolError("bad_argument", f"{what} must be a whole number from {low} to {high}")
    return value


def run_fuzz_tool(trials: Any = 20, seed: Any = 20261127, kinds: Any = None) -> dict[str, Any]:
    trials = _int(trials, 1, MAX_FUZZ_TRIALS, "trials")
    seed = _int(seed, 0, MAX_SEED, "seed")
    if kinds is None:
        kinds = list(KINDS)
    if not isinstance(kinds, list) or not kinds or any(not isinstance(k, str) or k not in KINDS for k in kinds) or len(set(kinds)) != len(kinds):
        raise ToolError("bad_argument", f"kinds must be a non-empty list of distinct names from {list(KINDS)}")
    command = f"python -m bones.fuzz --trials {trials} --seed {seed} --kinds {','.join(kinds)}"
    card = _run_fuzz(seed, trials, tuple(kinds), command=command)
    checks: dict[str, dict[str, int]] = {}
    for kind, rows in card["checks"].items():
        group = {kind: rows} if "passed" in rows else {f"{kind}/{m}": r for m, r in rows.items() if isinstance(r, dict)}
        for key, row in group.items():
            checks[key] = {n: int(row.get(n, 0)) for n in ("passed", "failed", "skipped")}
    out: dict[str, Any] = {"ok": bool(card["ok"]), "command": command, "seed": seed, "trials_per_check": trials, "checks": checks,
                           "failures_total": card["failures_total"], "failures": card["failures"][:5], "duration_s": card["duration_s"],
                           "python": card["environment"]["python"], "commit": card["commit"].get("hash"), "limits": card["limits"], "label": FUZZ_LABEL}
    if card["failures"]:
        out["replay"] = "python -m bones.fuzz --replay " + card["failures"][0]["key"]
    return out


# --- contract_status ------------------------------------------------------------------------------------------------------
def index_tests(tests_dir: str) -> dict[int, list[str]]:
    """{requirement number: test files whose MODULE DOCSTRING names it}. Paths are relative to the folder above `tests_dir`."""
    base = os.path.dirname(os.path.abspath(tests_dir))
    found: dict[int, set[str]] = {}
    for folder, dirs, files in os.walk(tests_dir):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if not (name.startswith("test_") and name.endswith(".py")):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8") as handle:
                    doc = ast.get_docstring(ast.parse(handle.read())) or ""
            except (SyntaxError, ValueError, OSError):
                continue
            for number in {int(m) for m in _R_TAG.findall(doc)}:
                if number in REQUIREMENTS:
                    found.setdefault(number, set()).add(os.path.relpath(path, base).replace(os.sep, "/"))
    return {n: sorted(v) for n, v in found.items()}


def _module(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def _run_pytest(repo: str, files: Sequence[str]) -> tuple[dict[str, dict[str, int]], int]:
    """Run the files once. Returns (counts per file, number of failures that could not be tied to a file)."""
    flags = ["-q", "-p", "no:cacheprovider"]
    if os.path.exists(os.path.join(repo, "tests", "conftest.py")):
        flags.append("--hypothesis-profile=fast")
    with tempfile.TemporaryDirectory(prefix="bones-status-") as tmp:
        xml_path = os.path.join(tmp, "junit.xml")
        try:
            subprocess.run([sys.executable, "-m", "pytest", *flags, "--junitxml", xml_path, *files], cwd=repo, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=PYTEST_TIMEOUT_S, check=False)
            root = ET.parse(xml_path).getroot()
        except (subprocess.TimeoutExpired, ET.ParseError, OSError) as exc:
            raise ToolError("pytest_failed", f"the test run did not produce a result ({type(exc).__name__})") from None
    counts = {f: {"passed": 0, "failed": 0, "skipped": 0} for f in files}
    by_module = {_module(f): f for f in files}
    stray = 0
    for case in root.iter("testcase"):
        ident = case.get("classname") or case.get("name") or ""
        owner = next((by_module[m] for m in by_module if ident == m or ident.startswith(m + ".")), None)
        verdict = "failed" if (case.find("failure") is not None or case.find("error") is not None) else ("skipped" if case.find("skipped") is not None else "passed")
        if owner is None:
            stray += verdict == "failed"
        else:
            counts[owner][verdict] += 1
    return counts, stray


def contract_status_tool(config: ToolConfig, ids: Any = None, run: bool = True) -> dict[str, Any]:
    if config.repo_root is None:
        raise ToolError("no_repo_root", f"the server was started without {REPO_ENV}")
    if ids is None:
        wanted = list(REQUIREMENTS)
    elif isinstance(ids, list) and all(type(i) is int and i in REQUIREMENTS for i in ids):
        wanted = sorted(set(ids))
    else:
        raise ToolError("bad_argument", "ids must be a list of whole numbers from 1 to 29")
    repo = config.repo_root
    index = index_tests(os.path.join(repo, "tests"))
    to_run = sorted({f for n in wanted for f in index.get(n, []) if f != EXHAUSTIVE_SWEEP})
    counts: dict[str, dict[str, int]] = {}
    stray = 0
    if run and to_run:
        counts, stray = _run_pytest(repo, to_run)
    requirements: dict[str, dict[str, Any]] = {}
    tally = {"passing": 0, "failing": 0, "no_passing_tests": 0, "no_tagged_tests": 0, "tagged_not_run": 0}
    for n in wanted:
        files = index.get(n, [])
        entry: dict[str, Any] = {"files": files}
        if not files:
            status = "no_tagged_tests"
        elif not run:
            status = "tagged_not_run"
        else:
            ran = [f for f in files if f in counts]
            total = {k: sum(counts[f][k] for f in ran) for k in ("passed", "failed", "skipped")}
            entry.update(total)
            status = "failing" if total["failed"] else ("passing" if total["passed"] else "no_passing_tests")
        entry["status"] = status
        tally[status] += 1
        requirements[f"R{n}"] = entry
    return {"ran": bool(run), "requirements": requirements, "summary": tally, "unattributed_failures": stray, "basis": COVERAGE_BASIS,
            "profile": "fast Hypothesis profile; the exhaustive crash sweep is not run here" if run else None}
