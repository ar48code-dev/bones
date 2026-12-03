"""`make mutants` (R25, T19): the headline planted bugs and the runner that checks the tests notice every one.

    python tests/mutation/run_mutants.py [--out docs/mutants.json] [--fuzz-trials 12] [--only M3,M4] [--timeout 1500]

Each mutant is a small exact text patch applied to a THROWAWAY copy of `bones/` and `tests/` in a temporary folder (the repository
is never touched). The tests that should notice it are run against the copy. A mutant is KILLED only if one of those tests fails
with an assertion (or with an error the runtime itself raises); a collection error, a timeout or any other crash is reported as an
ERROR and is never counted as a kill. A mutant nobody notices SURVIVED, and every survivor is a gap in the tests.

What this does and does not show: the mutants are hand-written, and each runs against a SUBSET of the tests (the files named in the
table), not the whole suite. Killed/total says these eight bugs are noticed; it does not say every bug would be. The other
tests/mutation/run_*_mutants.py scripts hold more planted bugs, one runner per area (journal, crash recovery, atomic plans, policy, planners,
timeline, approval, receipts, access, masking ...). The result file counts them from the source files (`other_planted`); no number is typed in.

Each mutant is also run through `python -m bones.fuzz` for a few trials. That result is reported on its own (`fuzz_detects`) and never
changes the kill count: it answers a different question (would the proof harness show it?)."""
from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEMA = 1
ENGINE, JOURNAL, SIMULATE = "bones/engine.py", "bones/journal.py", "bones/simulate.py"
ENGINE_TESTS = ("tests/unit/test_engine.py", "tests/properties/test_engine_properties.py")


@dataclass(frozen=True)
class Mutant:
    id: str
    name: str                    # the bug, in plain words
    why: str                    # why it matters to a user
    path: str
    old: str
    new: str
    tests: Sequence[str]
    count: int = 1               # how many times `old` occurs in the file; ALL of them are replaced (a bug of this kind is everywhere)


MUTANTS: Sequence[Mutant] = (
    Mutant("M1", "undo does not restore folder modification times",
           "The files come back but every folder looks changed: undo says it restored everything while it did not reach E3 (the earlier prototype got E3 in only 10 of 400 undos).",
           ENGINE, "    def _restore_touched_mtimes(self, touched: dict[str, int]) -> None:\n",
           "    def _restore_touched_mtimes(self, touched: dict[str, int]) -> None:\n        return\n", ENGINE_TESTS),
    Mutant("M2", "the intent record is written after the effect instead of before the effect",
           "A crash between the effect and the record leaves a change nobody wrote down, so recovery cannot know how to put it back.",
           ENGINE, '            self.journal.append("intent", prepared)                  # inverse information is durable before the effect\n'
           "            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n"
           "                return self._fail(plan_id, index, done, exc)\n",
           "            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n"
           "                return self._fail(plan_id, index, done, exc)\n            self.journal.append(\"intent\", prepared)\n",
           ENGINE_TESTS + ("tests/unit/test_recovery.py",)),
    Mutant("M3", "the check that the state folder is outside the scope compares text prefixes instead of path components",
           "The earlier prototype's worst bug: a folder called tree2 counts as inside tree. With a text-prefix check a harmless sibling is refused, and the same mistake in a scope check would let a plan escape into it.",
           ENGINE, "        if state[:n] == root[:n]:  # one contains the other (or they are equal); component-wise, never a string prefix\n",
           "        if os.path.realpath(self.state_dir).startswith(self.scope.root_path) or self.scope.root_path.startswith(os.path.realpath(self.state_dir)):\n",
           ("tests/unit/test_engine.py", "tests/unit/test_scope_regression.py")),
    Mutant("M4", "undo does not check whether the file changed since the plan ran (it overwrites the user's edit)",
           "The user's later work is silently destroyed by an undo.",
           ENGINE, "found != post", "False", ENGINE_TESTS + ("tests/unit/test_recovery.py",), count=4),
    Mutant("M5", "the simulator ignores 'the destination already exists' for a move",
           "The preview says a move is fine and the real move then fails or overwrites: the simulator and the executor disagree (R3).",
           SIMULATE, '        if dst.exists:\n            raise Rejected("R3.destination_exists", f"{action.dst!r} already exists")\n        if dst.parts[:len(src.parts)] == src.parts:',
           '        if False:\n            raise Rejected("R3.destination_exists", f"{action.dst!r} already exists")\n        if dst.parts[:len(src.parts)] == src.parts:',
           ("tests/unit/test_simulate.py", "tests/properties/test_p2_simulator_executor_parity.py")),
    Mutant("M6", "the journal's record hash leaves out the previous record's hash",
           "The chain is no longer a chain: a record can be removed or reordered and every remaining hash still matches.",
           JOURNAL, "    return hashlib.sha256(HASH_PREFIX + canonical(record_without_hash)).hexdigest()",
           '    return hashlib.sha256(HASH_PREFIX + canonical({k: v for k, v in record_without_hash.items() if k != "prev"})).hexdigest()',
           ("tests/unit/test_journal.py", "tests/properties/test_p8_journal_tamper_is_detected.py")),
    Mutant("M7", "an atomic plan does not roll back when a step fails",
           "A plan that stops half way leaves the folder half changed, and nothing puts it back.",
           ENGINE, "        return self._roll_back(plan_id, step, done, text)\n",
           '        return ApplyResult(plan_id, "failed", done, failed_step=step, error=text, reason="no rollback")\n',
           ("tests/unit/test_atomic_plans.py", "tests/properties/test_p4_failed_plan_rolls_back.py")),
    Mutant("M8", "a second undo is not a no-op (undone plans are undone again)",
           "Pressing undo twice moves things again: the second press damages what the first one restored.",
           ENGINE, '        live = [pid for pid in order if states[pid].status not in ("undone", "aborted")]\n', "        live = list(order)\n",
           ENGINE_TESTS),
)


# --- what counts as a kill ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Verdict:
    status: str                         # "killed", "survived" or "error"
    killed_by: Optional[str]
    detail: str


@dataclass(frozen=True)
class Outcome:
    mutant: Mutant
    verdict: Verdict
    seconds: float
    fuzz_detects: Optional[bool]        # None = not asked


_ASSERTION_MARKERS = ("AssertionError", "DID NOT RAISE", "Failed: ", "bones.errors.")        # "Failed: " is pytest.fail(), an explicit test failure
_FAILED_LINE = re.compile(r"^FAILED (\S+::\S+)(?: - (.*))?$", re.M)
_COLLECTION = re.compile(r"^ERROR (\S+)", re.M)


def classify(returncode: Optional[int], output: str) -> Verdict:
    """returncode None means a timeout. Only a test that FAILED with an assertion (or a runtime error) is a kill."""
    if returncode is None:
        return Verdict("error", None, "timed out")
    if returncode == 0:
        return Verdict("survived", None, "every test passed")
    if returncode != 1:
        return Verdict("error", None, f"pytest exited with {returncode} (collection or usage error), not a test failure")
    failed = _FAILED_LINE.findall(output)
    if not failed:
        return Verdict("error", None, "pytest reported a failure but no failed test could be identified")
    for name, reason in failed:
        text = f"{reason or ''}\n{_context(output, name)}"
        if any(marker in text for marker in _ASSERTION_MARKERS) or (reason or "").startswith("assert "):
            return Verdict("killed", name, (reason or "assertion")[:160])
    return Verdict("error", None, f"tests failed with something other than an assertion: {failed[0][1] or failed[0][0]}"[:200])


def _context(output: str, test: str) -> str:
    short = test.split("::")[-1]
    lines = [ln for ln in output.splitlines() if ln.startswith("E ") or short in ln]
    return "\n".join(lines[:60])


# --- running -------------------------------------------------------------------------------------------------------------------
def _copy(work: str) -> None:
    for folder in ("bones", "tests"):
        shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))


def _apply(work: str, m: Mutant) -> None:
    target = os.path.join(work, m.path)
    source = open(target, encoding="utf-8").read()
    found = source.count(m.old)
    if found != m.count:
        raise RuntimeError(f"{m.id}: the patch text occurs {found} times in {m.path}, the mutant declares {m.count}")
    open(target, "w", encoding="utf-8").write(source.replace(m.old, m.new))


def run_one(m: Mutant, fuzz_trials: int, timeout: int) -> Outcome:
    started = time.time()
    work = tempfile.mkdtemp(prefix="bones-mutant-")
    try:
        _copy(work)
        _apply(work, m)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", *m.tests], cwd=work, env=env,
                                  capture_output=True, text=True, timeout=timeout)
            verdict = classify(done.returncode, done.stdout + done.stderr)
        except subprocess.TimeoutExpired:
            verdict = classify(None, "")
        fuzz = None
        if fuzz_trials > 0:
            try:
                f = subprocess.run([sys.executable, "-m", "bones.fuzz", "--trials", str(fuzz_trials), "--seed", "20261127"], cwd=work, env=env,
                                   capture_output=True, text=True, timeout=timeout)
                fuzz = f.returncode == 1                       # 1 = the harness reported failures; 0 = it saw nothing wrong
            except subprocess.TimeoutExpired:
                fuzz = None
        return Outcome(m, verdict, round(time.time() - started, 1), fuzz)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _commit() -> Dict[str, Any]:
    """Same rule as bones.fuzz: untracked files in the source folders make the tree dirty; documents do not."""
    def git(*a: str) -> Optional[str]:
        try:
            d = subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True, timeout=20)
            return d.stdout.strip() if d.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    head, dirty = git("rev-parse", "HEAD"), git("status", "--porcelain", "--", "bones", "tests", "scripts", "apps", "Makefile")
    return {"hash": head if head and len(head) == 40 else "unknown", "dirty": bool(dirty) if dirty is not None else None}


def count_other_planted(folder: str) -> Dict[str, Any]:
    """Planted bugs in the other runners, counted from their source (a `MUTANTS` dict, list or tuple literal), without running or importing them.
    A runner whose list is not a literal is named in `not_counted`, not guessed."""
    by_runner: Dict[str, int] = {}
    not_counted: List[str] = []
    for name in sorted(os.listdir(folder)):
        if name == "run_mutants.py" or not (name.startswith("run_") and name.endswith("_mutants.py")):
            continue                                                  # the headline runner (this file) is reported separately
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
        except (SyntaxError, ValueError, OSError):
            not_counted.append(name)
            continue
        size = None
        for node in tree.body:
            target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else getattr(node, "target", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(target, ast.Name) and target.id == "MUTANTS" and node.value is not None:
                if isinstance(node.value, ast.Dict):
                    size = len(node.value.keys)
                elif isinstance(node.value, (ast.List, ast.Tuple)):
                    size = len(node.value.elts)
        if size is None:
            not_counted.append(name)
        else:
            by_runner[name] = size
    return {"total": sum(by_runner.values()), "by_runner": by_runner, "not_counted": not_counted}
def build_report(results: Sequence[Outcome], command: str, commit: Dict[str, Any], now: float, other_planted: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    survivors = [{"id": r.mutant.id, "name": r.mutant.name, "status": r.verdict.status, "detail": r.verdict.detail,
                  "treat_as": "a test gap: no test noticed this bug" if r.verdict.status == "survived" else "a test gap until the runner can judge it: the run did not finish cleanly"}
                 for r in results if r.verdict.status != "killed"]
    return {
        "schema": SCHEMA, "command": command, "commit": commit,
        "generated_at_utc": datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(), "total": len(results), "killed": sum(r.verdict.status == "killed" for r in results),
        "survivors": survivors, "ok": not survivors,
        "mutants": [{"id": r.mutant.id, "name": r.mutant.name, "file": r.mutant.path, "why": r.mutant.why, "status": r.verdict.status,
                     "killed_by": r.verdict.killed_by, "detail": r.verdict.detail, "tests_run": list(r.mutant.tests), "seconds": r.seconds,
                     "fuzz_detects": r.fuzz_detects} for r in results],
        "other_planted": other_planted,
        "note": ("The mutants are hand-written and each runs against a subset of the tests (the files listed per mutant), so killed/total "
                 "says these planted bugs are noticed, not that every bug would be. Other runners in tests/mutation/ cover more bugs "
                 "area by area (see other_planted). A survivor is a gap in the tests. fuzz_detects is a separate question and never changes the kill count."),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run the headline planted bugs against the tests (R25).")
    parser.add_argument("--out", help="write the JSON result here (the scorecard embeds it)")
    parser.add_argument("--fuzz-trials", type=int, default=12, help="trials per check of the proof harness on each mutant (0 = skip)")
    parser.add_argument("--only", help="comma-separated mutant ids, for example M3,M4")
    parser.add_argument("--timeout", type=int, default=1500, help="seconds per test run")
    args = parser.parse_args(argv)
    chosen = [m for m in MUTANTS if not args.only or m.id in args.only.split(",")]
    if not chosen:
        parser.error("no mutant matches --only")
    results: List[Outcome] = []
    for m in chosen:
        outcome = run_one(m, args.fuzz_trials, args.timeout)
        results.append(outcome)
        v = outcome.verdict
        fz = {True: "fuzz sees it", False: "fuzz does NOT", None: "fuzz not run"}[outcome.fuzz_detects]
        print(f"{v.status.upper():9} {m.id}  {m.name}\n          by {v.killed_by or '-'}  [{fz}]  {outcome.seconds}s", flush=True)
    report = build_report(results, "python tests/mutation/run_mutants.py" + (" " + " ".join(argv) if argv else ""), _commit(), time.time(), other_planted=count_other_planted(os.path.dirname(os.path.abspath(__file__))))
    print(f"\nkilled: {report['killed']} of {report['total']}")
    for s in report["survivors"]:
        print(f"TEST GAP: {s['id']} {s['name']} ({s['status']}: {s['detail']})")
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        tmp = args.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, args.out)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
