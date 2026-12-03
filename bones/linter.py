"""Plan linter (R26, T21): three rules evaluated on the SIMULATED final state, shown before the person approves.

  L1 blast radius  The plan changes more than a share of the scope's entries (default 40%) or trashes more than a share of the
                   scope's bytes (default 25%). Needs an EXTRA CONFIRMATION; it does not forbid.
                   "Changes" counts the entries of the scope as it is now that will not survive unchanged at the same path (moved,
                   removed, replaced, chmod-ed), over all entries of the scope except the root. A moved folder counts every entry in
                   it. Entries the plan creates are not counted. Modification times are ignored. "Trashes bytes" counts the content
                   (by SHA-256) that no longer exists anywhere after the plan: a file that is only moved or copied loses nothing.
                   Both comparisons are strict ("more than") and exact (no floating-point rounding).
  L2 never-touch   A step touches a path that matches a glob the person declared. BLOCKS approval.
  L3 must-exist    A path the person declared would not exist after the plan. BLOCKS approval.
Each finding names its rule and the steps (0-based, as everywhere else in BONES).

The glob language (small on purpose, matched against the path AFTER it is resolved through the scope, one component at a time):
  *  and  ?  and  [set]   match inside ONE path component and never cross a `/`.  (Python's fnmatch lets * cross `/`; this does not.)
  **                       as a whole component matches zero or more components.
  a pattern that matches a folder also covers everything beneath it (`docs` covers `docs/a/b.txt`; `docs/*.txt` does not cover `docs/a/b.txt`).
  Matching is literal: case-sensitive, no Unicode normalisation, no substring or prefix matching (`keep` does not match `keep2`).
  Like fnmatch, `*` also matches names that start with a dot.
  `must_exist` entries are LITERAL paths: a `*`, `?` or `[` in one is an ordinary character of a file name, never a wildcard.

The linter is a pure function of snapshots and a plan. It reads no disk. Undo is never linted: refusing an undo would strand the user.
Standard library only."""
from __future__ import annotations

import fnmatch
import math
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .actions import Action, Plan, validate_plan
from .errors import Rejected
from .fsstate import Entry, Parts, Snapshot, rel_of, take
from .scope import Scope
from .simulate import Simulation, default_enforce_permissions, simulate_plan

MAX_PATTERN_LEN = 1000
MAX_PATTERNS = 256
MAX_MESSAGE = 500
_SEVERITY_ORDER = {"block": 0, "confirm": 1}


def _share(value: Any, name: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 1:
        raise ValueError(f"{name} must be a number greater than 0 and at most 1")
    return Fraction(value).limit_denominator(10**6)


def _components(text: Any, what: str, *, wildcards: bool) -> Tuple[str, ...]:
    if not isinstance(text, str) or not text or len(text) > MAX_PATTERN_LEN:
        raise ValueError(f"{what} must be a non-empty text of at most {MAX_PATTERN_LEN} characters")
    if "\x00" in text or text.startswith("/"):
        raise ValueError(f"{what} must be relative to the scope root and contain no NUL byte")
    parts = tuple(text.split("/"))
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"{what} must not contain empty, '.' or '..' components")
    return parts


@dataclass(frozen=True)
class LintSettings:
    blast_entries: float = 0.40
    blast_bytes: float = 0.25
    never_touch: Tuple[str, ...] = ()
    must_exist: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _share(self.blast_entries, "blast_entries")
        _share(self.blast_bytes, "blast_bytes")
        for name, wildcards in (("never_touch", True), ("must_exist", False)):
            value = getattr(self, name)
            if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)) or len(value) > MAX_PATTERNS:
                raise ValueError(f"{name} must be a list of at most {MAX_PATTERNS} texts")
            for item in value:
                _components(item, f"a {name} entry", wildcards=wildcards)
            object.__setattr__(self, name, tuple(value))


# --- globs -------------------------------------------------------------------------------------------------------------------
def glob_matches(pattern: str, parts: Sequence[str]) -> bool:
    """Does `pattern` match the path `parts` (components, already resolved) or one of its ancestors?"""
    pat = _components(pattern, "pattern", wildcards=True)
    path = tuple(parts)
    return any(_match(pat, 0, path[:k], 0) for k in range(1, len(path) + 1))


@lru_cache(maxsize=4096)
def _match_cached(pat: Tuple[str, ...], i: int, path: Tuple[str, ...], j: int) -> bool:
    if i == len(pat):
        return j == len(path)
    if pat[i] == "**":
        return _match_cached(pat, i + 1, path, j) or (j < len(path) and _match_cached(pat, i, path, j + 1))
    return j < len(path) and fnmatch.fnmatchcase(path[j], pat[i]) and _match_cached(pat, i + 1, path, j + 1)


def _match(pat: Tuple[str, ...], i: int, path: Tuple[str, ...], j: int) -> bool:
    return _match_cached(pat, i, path, j)


# --- results -----------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Finding:
    rule: str                          # "L1", "L2" or "L3"
    severity: str                      # "block" (cannot be approved) or "confirm" (needs an extra yes)
    steps: Tuple[int, ...]             # 0-based indexes of the steps involved (empty: the problem exists before the plan)
    message: str
    data: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {"rule": self.rule, "severity": self.severity, "steps": list(self.steps), "message": self.message, "data": dict(self.data)}


@dataclass(frozen=True)
class LintReport:
    findings: Tuple[Finding, ...]

    @property
    def blocked(self) -> bool:
        return any(f.severity == "block" for f in self.findings)

    @property
    def needs_confirmation(self) -> bool:
        return any(f.severity == "confirm" for f in self.findings)

    def to_dict(self) -> Dict[str, Any]:
        return {"blocked": self.blocked, "needs_confirmation": self.needs_confirmation, "findings": [f.to_dict() for f in self.findings]}

    def explain(self) -> str:
        return "; ".join(f"{f.rule}: {f.message}" for f in self.findings)[:MAX_MESSAGE * 2]


def _clip(text: str, limit: int = 120) -> str:
    shown = repr(text)
    return shown if len(shown) <= limit else shown[: limit - 1] + "\u2026'"


def _percent(share: Fraction) -> str:
    return f"{float(share) * 100:g}%"


def _same(a: Entry, b: Entry) -> bool:
    """Equal except for modification times (a simulated state carries none)."""
    return (a.kind, a.mode, a.size, a.digest, a.target) == (b.kind, b.mode, b.size, b.digest, b.target)


def _unchanged_count(before: Snapshot, after: Snapshot) -> int:
    return sum(1 for p, e in before.entries.items() if p and p in after.entries and _same(e, after.entries[p]))


def _content_bytes(snapshot: Snapshot) -> Counter:
    counter: Counter = Counter()
    for parts, e in snapshot.entries.items():
        if parts and e.kind == "file" and e.digest is not None:
            counter[(e.digest, e.size or 0)] += 1
    return counter


def _lost_bytes(before: Snapshot, after: Snapshot) -> int:
    b, a = _content_bytes(before), _content_bytes(after)
    return sum(max(0, n - a.get(key, 0)) * key[1] for key, n in b.items())


def _step_paths(before: Snapshot, action: Action, enforce: bool) -> List[Tuple[str, Parts]]:
    out: List[Tuple[str, Parts]] = []
    for name in ("src", "dst", "path"):
        rel = getattr(action, name, None)
        if rel is not None:
            out.append((rel, before.resolve(rel, enforce).parts))
    return out


def lint(initial: Snapshot, plan: Plan, simulation: Simulation, settings: LintSettings, enforce_permissions: Optional[bool] = None) -> LintReport:
    """Evaluate L1, L2 and L3 on a plan the simulator accepted. Blocking findings come first."""
    if not simulation.ok:
        raise ValueError("only a plan the simulator accepted can be linted")
    enforce = default_enforce_permissions() if enforce_permissions is None else enforce_permissions
    states = (initial, *simulation.states)               # states[i] is the state BEFORE step i; states[-1] is the final state
    final = states[-1]
    findings: List[Finding] = []

    # L1 -----------------------------------------------------------------------------------------------------------------
    total = sum(1 for p in initial.entries if p)
    if total:
        changed = total - _unchanged_count(initial, final)
        limit = _share(settings.blast_entries, "blast_entries")
        if changed > limit * total:
            steps = tuple(i for i in range(len(plan.actions)) if _unchanged_count(states[i], states[i + 1]) != sum(1 for p in states[i].entries if p) or len(states[i]) != len(states[i + 1]))
            findings.append(Finding("L1", "confirm", steps,
                                    f"this plan changes {changed} of {total} entries ({float(Fraction(changed, total)) * 100:.0f}%), more than the {_percent(limit)} limit",
                                    {"kind": "entries", "changed": changed, "total": total, "limit": float(limit)}))
    total_bytes = sum(size * n for (_, size), n in _content_bytes(initial).items())
    if total_bytes:
        lost = _lost_bytes(initial, final)
        limit_b = _share(settings.blast_bytes, "blast_bytes")
        if lost > limit_b * total_bytes:
            steps = tuple(i for i in range(len(plan.actions)) if _lost_bytes(states[i], states[i + 1]) > 0)
            findings.append(Finding("L1", "confirm", steps,
                                    f"this plan trashes {lost} of {total_bytes} bytes ({float(Fraction(lost, total_bytes)) * 100:.0f}%), more than the {_percent(limit_b)} limit",
                                    {"kind": "bytes", "lost": lost, "total": total_bytes, "limit": float(limit_b)}))

    # L2 -----------------------------------------------------------------------------------------------------------------
    if settings.never_touch:
        for i, action in enumerate(plan.actions):
            hit = next(((pat, rel, parts) for rel, parts in _step_paths(states[i], action, enforce) for pat in settings.never_touch
                        if glob_matches(pat, parts)), None)
            if hit:
                pat, rel, parts = hit
                findings.append(Finding("L2", "block", (i,),
                                        f"step {i + 1} touches {_clip(rel_of(parts))}, which matches the never-touch pattern {_clip(pat)}",
                                        {"pattern": pat, "path": rel_of(parts)}))

    # L3 -----------------------------------------------------------------------------------------------------------------
    for text in settings.must_exist:
        parts = tuple(text.split("/"))
        if parts in final.entries:
            continue
        if parts not in initial.entries:
            findings.append(Finding("L3", "block", (),
                                    f"the required path {_clip(text)} does not exist, and this plan does not create it (it was already missing before the plan)",
                                    {"path": text, "already_missing": True}))
            continue
        gone = next(i for i in range(len(plan.actions)) if parts not in states[i + 1].entries)
        findings.append(Finding("L3", "block", (gone,),
                                f"the required path {_clip(text)} would not exist after step {gone + 1}, and nothing puts it back",
                                {"path": text, "already_missing": False}))

    findings.sort(key=lambda f: (_SEVERITY_ORDER[f.severity], f.rule, f.steps))
    return LintReport(tuple(Finding(f.rule, f.severity, f.steps, f.message[:MAX_MESSAGE], f.data) for f in findings))


def lint_plan(scope: Scope, plan_dict: Any, settings: LintSettings) -> LintReport:
    """Validate, simulate and lint a plan against a real scope. Raises Rejected exactly as the engine's preview would."""
    plan = validate_plan(plan_dict)
    snap = take(scope)
    sim = simulate_plan(snap, plan, enforce_permissions=default_enforce_permissions())
    if not sim.ok:
        bad = sim.steps[sim.failed_step]
        raise Rejected(bad.rule or "R3.rejected", bad.message, step=sim.failed_step)
    return lint(snap, plan, sim, settings)
