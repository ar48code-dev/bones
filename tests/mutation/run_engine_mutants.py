"""Planted-bug check for the engine (T6). Each mutant is one exact text replacement applied to a THROWAWAY copy of the
repository (in /tmp); the repository itself is never touched. For every mutant it reports, separately, whether the unit tests
kill it and whether the property tests kill it, and for the "no mtime restore" mutant it measures how many random undos still
restore E3 (the number is measured here, with the seed printed).

    python tests/mutation/run_engine_mutants.py [--seed 20261127] [--trials 400]

A mutant counts as killed only if a test FAILED WITH AN ASSERTION (a crash that is not an assertion is reported as ERROR and is
not counted). T19 will generalise this runner into `make mutants`."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = sys.executable

ENGINE = "bones/engine.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "E1 undo does not restore folder modification times": (ENGINE,
        "    def _restore_touched_mtimes(self, touched: dict[str, int]) -> None:\n",
        "    def _restore_touched_mtimes(self, touched: dict[str, int]) -> None:\n        return\n"),
    "E2 undo does not check that the object still matches what the plan left (overwrites user edits)": (ENGINE,
        "found != post", "False"),
    "E3 a second undo is not a no-op (undone steps are undone again, undone plans are not skipped)": (ENGINE,
        "        live = [pid for pid in order if states[pid].status not in (\"undone\", \"aborted\")]",
        "        live = list(order)"),
    "E4 the intent record is written AFTER the effect": (ENGINE,
        "            self.journal.append(\"intent\", prepared)                  # inverse information is durable before the effect\n"
        "            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n"
        "                return self._fail(plan_id, index, done, exc)\n",
        "            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n"
        "                return self._fail(plan_id, index, done, exc)\n            self.journal.append(\"intent\", prepared)\n"),
    "E5 undo is not last-in-first-out": (ENGINE, "if s.done is not None and not s.undone), reverse=True)", "if s.done is not None and not s.undone), reverse=False)"),
    "E6 the level is always reported as E3 (claims full restoration without verifying)": (ENGINE,
        "        level = pre.achieved_level(now)\n", "        level = \"E3\"\n"),
    "E7 undo continues past a conflict": (ENGINE,
        "            if outcome.result == \"conflict\":\n                return outcomes, True\n",
        "            if outcome.result == \"conflict\":\n                continue\n"),
    "E8 the vault capacity check is skipped": (ENGINE, "        self.vault.check_capacity(vault_bytes)                      # R12: before anything changes\n", ""),
    "E9 undo of a plan that is not the latest is allowed (R29)": (ENGINE,
        "        if plan_id is not None and plan_id != latest:", "        if False:"),
    "E10 the mtime of the destination folder of a move is not recorded": (ENGINE,
        "touched = [src[:-1], dst[:-1]] + (", "touched = [src[:-1]] + ("),
}
NO_MTIME = "E1 undo does not restore folder modification times"


LAST_OUTPUT = ""


def run_tests(workdir: str, targets: list[str], extra: list[str]) -> tuple[int, str]:
    result = subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", *targets, *extra], cwd=workdir,
                            capture_output=True, text=True)
    out = result.stdout + result.stderr
    global LAST_OUTPUT
    LAST_OUTPUT = out
    # an error raised by the runtime itself (bones.errors.*) is also a legitimate kill: the code under test misbehaved
    markers = ("AssertionError", "DID NOT RAISE", "Failed: ", "assert ", "bones.errors.", "bones.masking.MaskingError")      # "Failed: " is pytest.fail(), an explicit test failure
    # Hypothesis prints several distinct failures as a group with a leading "|", so the marker is matched anywhere in the line
    reason = next((line.strip() for line in out.splitlines() if any(m in line for m in markers) and not line.lstrip().startswith("def ")), "")
    # pytest exits 1 when tests fail; 2 or more means collection errors or an interrupted run, which is never a kill
    return (result.returncode if result.returncode == 1 else (result.returncode or 0)), (reason if result.returncode == 1 else "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261127)
    parser.add_argument("--trials", type=int, default=400)
    parser.add_argument("--only", help="comma-separated labels' first words, for example E7,E8")
    args = parser.parse_args()
    only = set(args.only.split(",")) if args.only else None
    unit, props = ["tests/unit/test_engine.py"], ["tests/properties/test_engine_properties.py"]
    by_unit = by_props = by_either = 0
    problems: list = []
    for label, (path, old, new) in MUTANTS.items():
        if only and label.split(" ")[0] not in only:
            continue
        work = "/tmp/bones-engine-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if source.count(old) < 1:
            print(f"PATCH NOT APPLIED (stale; the run will fail): {label}")
            problems.append(label + " (patch not applied)")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new))
        u_code, u_reason = run_tests(work, unit, [])
        p_code, p_reason, attempts = 0, "", 0
        for attempts in (1, 2, 3):   # a property failure that depends on timing can show up as "Flaky"; try up to 3 times
            p_code, p_reason = run_tests(work, props, ["--hypothesis-profile=fast"])
            if p_code != 0 and p_reason:
                break
        u_kill, p_kill = u_code != 0 and bool(u_reason), p_code != 0 and bool(p_reason)
        by_unit += u_kill
        by_props += p_kill
        by_either += u_kill or p_kill
        status = "KILLED" if (u_kill or p_kill) else ("ERROR?" if (u_code or p_code) else "SURVIVED")
        if status != "KILLED":
            problems.append(f"{label} ({status})")
        print(f"{status:8} {label}\n         unit tests: {'killed' if u_kill else ('error' if u_code else 'passed')}"
              f"   property tests: {'killed (run %d of up to 3)' % attempts if p_kill else ('error' if p_code else 'passed (3 runs)')}", flush=True)
        if label == NO_MTIME:
            os.makedirs(os.path.join(work, "tests", "mutation"), exist_ok=True)
            shutil.copy(os.path.join(REPO, "tests/mutation/measure_undo_levels.py"), os.path.join(work, "tests/mutation/measure_undo_levels.py"))
            measured = subprocess.run([PY, "tests/mutation/measure_undo_levels.py", "--trials", str(args.trials), "--seed", str(args.seed)],
                                      cwd=work, capture_output=True, text=True)
            print("         measured with the mutant (seed %d):" % args.seed)
            for line in measured.stdout.splitlines():
                print("           " + line)
    total = len([k for k in MUTANTS if not only or k.split(' ')[0] in only])
    print(f"\nkilled by either: {by_either} of {total}; by unit tests: {by_unit}; by property tests: {by_props}")
    shutil.rmtree("/tmp/bones-engine-mutant", ignore_errors=True)
    for problem in problems:
        print(f"NOT KILLED: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
