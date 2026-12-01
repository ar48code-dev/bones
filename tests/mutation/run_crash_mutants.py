"""Planted-bug check for crash recovery (T7), on throwaway copies in /tmp (the repository is never touched).

    python tests/mutation/run_crash_mutants.py

Each mutant is one exact text replacement. It is killed if the recovery unit tests or the random-crash property P5 FAIL WITH AN
ASSERTION (a crash that is not an assertion, or a collection error, is reported as ERROR and not counted). Unit tests and P5 are
reported separately. All results are "against our disk model, not real hardware". T19 generalises this runner into `make mutants`."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

ENGINE, JOURNAL = "bones/engine.py", "bones/journal.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "C1 recovery does not repair a torn journal tail": (ENGINE,
        "        if self.journal.torn_tail or self.journal.verify().unanchored or self.journal._broken:", "        if False:"),
    "C2 recovery treats every unfinished step as taken": (ENGINE,
        '        if verdict == "unclear":\n            return verdict, note\n        if verdict == "taken":',
        '        if verdict == "unclear":\n            return verdict, note\n        verdict = "taken"\n        if verdict == "taken":'),
    "C3 recovery treats every unfinished step as not taken": (ENGINE,
        '        if verdict == "unclear":\n            return verdict, note\n        if verdict == "taken":',
        '        if verdict == "unclear":\n            return verdict, note\n        verdict = "not_taken"\n        if verdict == "taken":'),
    "C4 orphaned half-written vault copies are not removed": (ENGINE,
        "        for item_id in self.vault.remove_orphans():", "        for item_id in []:"),
    "C5 the intent record is written after the effect": (ENGINE,
        '            self.journal.append("intent", prepared)                  # inverse information is durable before the effect\n'
        '            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n'
        '                return self._fail(plan_id, index, done, exc)\n',
        '            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n'
        '                return self._fail(plan_id, index, done, exc)\n            self.journal.append("intent", prepared)\n'),
    "C6 a partial copy is left in place": (ENGINE,
        "                self.ops.remove_tree_at(parent, dst[-1])      # the destination was free before this step, so this is our partial copy\n",
        "                pass\n"),
    "C7 an interrupted undo is not resumed": (ENGINE, '            if state.status == "undoing":', '            if False:'),
    "C8 a removal cut short is not finished (reported undecided instead)": (ENGINE,
        "            if self._remaining_is_covered_by_the_vault(parts, vault_id):", "            if False:"),
    "C9 recovery does not restore folder mtimes after removing a partial copy": (ENGINE,
        '            self._restore_touched_mtimes(d["touched_dirs"])   # creating and removing it changed the folder\'s time (found by the crash sweep)\n', ""),
    "C10 stray temporary files are not removed": (ENGINE, '                    stale = name.endswith(".tmp") or', '                    stale = False and name.endswith(".tmp") or'),
}


def main() -> int:
    unit, props = ["tests/unit/test_recovery.py"], ["tests/properties/test_p5_crash_then_recover_then_undo.py"]
    by_unit = by_props = by_either = 0
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-crash-mutant"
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
            p_code, p_reason = run_tests(work, props, [])   # default profile: 100 examples
            if p_code != 0 and p_reason:
                break
        u_kill, p_kill = u_code != 0 and bool(u_reason), p_code != 0 and bool(p_reason)
        by_unit += u_kill
        by_props += p_kill
        by_either += u_kill or p_kill
        status = "KILLED" if (u_kill or p_kill) else ("ERROR?" if (u_code or p_code) else "SURVIVED")
        print(f"{status:8} {label}\n         unit tests: {'killed' if u_kill else ('error' if u_code else 'passed')}"
              f"   P5: {'killed (run %d of up to 3)' % attempts if p_kill else ('error' if p_code else 'passed (3 runs)')}", flush=True)
    print(f"\nkilled by either: {by_either} of {len(MUTANTS)}; by unit tests: {by_unit}; by P5: {by_props}")
    shutil.rmtree("/tmp/bones-crash-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
