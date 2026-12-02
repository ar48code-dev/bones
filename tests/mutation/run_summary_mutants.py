"""Planted bugs for grouped summaries and confirmation thresholds (T9), on throwaway copies in /tmp (the repository is never touched).

    python tests/mutation/run_summary_mutants.py

Killed = the summary unit tests FAIL WITH AN ASSERTION OR A RUNTIME ERROR (anything else is reported as ERROR and not counted)."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

SUMMARY, ENGINE = "bones/summary.py", "bones/engine.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "S1 grouping starts at N instead of above N": (SUMMARY, "total > config.group_above, total > config.confirm_above", "total >= config.group_above, total > config.confirm_above"),
    "S2 confirmation starts at M instead of above M": (SUMMARY, "total > config.group_above, total > config.confirm_above", "total > config.group_above, total >= config.confirm_above"),
    "S3 the engine ignores the confirmation requirement": (ENGINE, "        if summary.needs_confirmation and not confirmed:", "        if False:"),
    "S4 the engine asks for confirmation even when confirmed": (ENGINE, "        if summary.needs_confirmation and not confirmed:", "        if summary.needs_confirmation:"),
    "S5 the top-level folder is a string prefix of the path (tree matches tree2)": (SUMMARY,
        "    return stack[0] if len(stack) >= 2 else ROOT_LABEL", "    return (stack[0][:4] if len(stack[0]) > 4 else stack[0]) if len(stack) >= 2 else ROOT_LABEL"),
    "S6 '..' is not resolved, so docs/../x counts under docs": (SUMMARY,
        "            if not stack:\n                return OUTSIDE_LABEL\n            stack.pop()", "            stack.append(part)"),
    "S7 the risk-badge counts are taken from the control instead": (SUMMARY, "by_badge = Counter(a.risk_badge.value for a in actions)", "by_badge = Counter(a.control.value for a in actions)"),
    "S8 destinations are left out of the folders a plan touches": (SUMMARY,
        'return tuple(getattr(action, name) for name in ("src", "dst", "path") if hasattr(action, name))', 'return tuple(getattr(action, name) for name in ("src", "path") if hasattr(action, name))'),
    "S9 the confirmation is not recorded in the journal": (ENGINE, '"confirmed": bool(confirmed),', '"confirmed": False,'),
    "S10 the preview does not carry the summary": (ENGINE, "                       summary=summarize(plan, self.summary_config))", "                       summary=None)"),
}


def main() -> int:
    target = ["tests/unit/test_summary.py"]
    killed = 0
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-summary-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        code, reason = run_tests(work, target, [])
        status = "KILLED" if (code != 0 and reason) else ("ERROR?" if code else "SURVIVED")
        killed += status == "KILLED"
        print(f"{status:8} {label}", flush=True)
    print(f"\nkilled: {killed} of {len(MUTANTS)}")
    shutil.rmtree("/tmp/bones-summary-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
