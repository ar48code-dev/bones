"""Planted bugs for atomic plans (T8), on throwaway copies in /tmp (the repository is never touched).

    python tests/mutation/run_atomic_mutants.py

Includes the design's mutant M7 ("atomic plan does not roll back"). Killed = the unit tests or P4 FAIL WITH AN ASSERTION OR A RUNTIME ERROR
(anything else is reported as ERROR and not counted). Unit tests and P4 are reported separately. T19 generalises this into `make mutants`."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

ENGINE = "bones/engine.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "A1 (design M7) an atomic plan does not roll back": (ENGINE,
        "        return self._roll_back(plan_id, step, done, text)\n",
        '        return ApplyResult(plan_id, "failed", done, failed_step=step, error=text, reason="no rollback")\n'),
    "A2 the rollback claims E3 without checking": (ENGINE, "        rolled_back = level == \"E3\"\n", "        rolled_back = True\n        level = \"E3\"\n"),
    "A3 the failing step itself is not cleaned up before the rollback": (ENGINE,
        '        if failing is not None and failing.intent is not None and failing.done is None and not failing.recovered:',
        '        if False:'),
    "A4 the rollback runs first-to-last instead of last-to-first": (ENGINE,
        "        todo = sorted((i for i, s in state.steps.items() if s.done is not None and not s.undone), reverse=True)   # last to first\n        for index in todo:\n            outcome = self._undo_step(state, index, state.steps[index])",
        "        todo = sorted((i for i, s in state.steps.items() if s.done is not None and not s.undone), reverse=False)\n        for index in todo:\n            outcome = self._undo_step(state, index, state.steps[index])"),
    "A5 the rollback continues past a conflict": (ENGINE,
        "            if outcome.result == \"conflict\":\n                return outcomes, True\n            self.journal.append(\"undone\"",
        "            if outcome.result == \"conflict\":\n                pass\n            self.journal.append(\"undone\""),
    "A6 plan_aborted is written even when the rollback was blocked by a conflict": (ENGINE,
        "        if blocked:                                                          # someone changed what the plan left: keep their change\n",
        "        if False:\n"),
    "A7 the reported failing step is off by one": (ENGINE,
        "        return ApplyResult(plan_id, \"aborted\", done, failed_step=step, error=text, rolled_back=rolled_back, level=level, reason=reason)",
        "        return ApplyResult(plan_id, \"aborted\", done, failed_step=step + 1, error=text, rolled_back=rolled_back, level=level, reason=reason)"),
    "A8 a failed step is not journaled": (ENGINE,
        '        self.journal.append("step_failed", {"plan_id": plan_id, "step": step, "error": text})\n        if not self.rollback_on_failure:', "        if not self.rollback_on_failure:"),
}


def main() -> int:
    unit, props = ["tests/unit/test_atomic_plans.py"], ["tests/properties/test_p4_failed_plan_rolls_back.py"]
    by_unit = by_props = by_either = 0
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-atomic-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        u_code, u_reason = run_tests(work, unit, [])
        p_code, p_reason, attempts = 0, "", 0
        for attempts in (1, 2, 3):
            p_code, p_reason = run_tests(work, props, [])
            if p_code != 0 and p_reason:
                break
        u_kill, p_kill = u_code != 0 and bool(u_reason), p_code != 0 and bool(p_reason)
        by_unit += u_kill
        by_props += p_kill
        by_either += u_kill or p_kill
        status = "KILLED" if (u_kill or p_kill) else ("ERROR?" if (u_code or p_code) else "SURVIVED")
        print(f"{status:8} {label}\n         unit tests: {'killed' if u_kill else ('error' if u_code else 'passed')}"
              f"   P4: {'killed (run %d of up to 3)' % attempts if p_kill else ('error' if p_code else 'passed (3 runs)')}", flush=True)
    print(f"\nkilled by either: {by_either} of {len(MUTANTS)}; by unit tests: {by_unit}; by P4: {by_props}")
    shutil.rmtree("/tmp/bones-atomic-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
