"""Planted bugs for the planner gate, the rule-based organizer and the engine rules the evil planner leans on (T12), on throwaway
copies in /tmp (the repository is never touched).
    python tests/mutation/run_planner_mutants.py
KILLED = the planner unit tests or the P14 evil-planner properties FAIL WITH AN ASSERTION OR A RUNTIME ERROR (a collection error or
anything else is reported as ERROR? and never counted)."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

PL, ACT, SIM = "bones/planners.py", "bones/actions.py", "bones/simulate.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    # the gate
    "G1 a crashing planner crashes the runtime": (PL, "    except Exception as exc:                          # a crashing planner", "    except ZeroDivisionError as exc:                  # a crashing planner"),
    "G2 the planner may choose its own name": (PL, "    plan[\"planner\"] = name\n", "    plan.setdefault(\"planner\", name)\n"),
    "G3 the planner may choose the stated intent": (PL, "    plan[\"intent\"] = goal.strip()\n", "    plan.setdefault(\"intent\", goal.strip())\n"),
    "G4 the plan size cap is gone": (PL, "    if len(text) > MAX_PLAN_BYTES:", "    if False:"),
    "G5 the gate edits and returns the planner's own object": (PL, "    plan = json.loads(text)                           # a fresh copy", "    plan = proposal.plan if isinstance(proposal.plan, dict) else json.loads(text)  # a fresh copy"),
    "G6 the gate strips unknown plan fields so the engine never sees them": (PL, "    plan[\"planner\"] = name\n", "    plan = {k: v for k, v in plan.items() if k in (\"actions\", \"intent\", \"planner\", \"plan_id\", \"created_at\")}\n    plan[\"planner\"] = name\n"),
    "G7 an empty or missing goal reaches the planner": (PL, "    if not isinstance(goal, str) or not goal.strip() or len(goal) > MAX_GOAL_LEN:", "    if not isinstance(goal, str):"),
    "G8 the planner is given a mutable listing": (PL, "proposal = planner.propose(shown_goal, shown, **extra)", "proposal = planner.propose(shown_goal, list(shown), **extra)"),
    "G9 the listing size cap is gone": (PL, "    if len(snapshot) - 1 > limit:", "    if False:"),
    # the organizer
    "O1 hidden files are moved": (PL, "            elif name.startswith(\".\"):", "            elif False:"),
    "O2 links are moved": (PL, "            elif entry.kind != \"file\":", "            elif False:"),
    "O3 a file may overwrite a same-named file in the folder": (PL, "            elif f\"{folder}/{name}\" in all_paths:", "            elif False:"),
    "O4 a file squatting on a folder name is not avoided": (PL, "            chosen[wanted] = next((c for c in (wanted, f\"{wanted} (sorted)\")\n                                   if c not in top or top[c].kind == \"dir\"), None)", "            chosen[wanted] = wanted"),
    "O5 extensions are matched case-sensitively": (PL, "os.path.splitext(name)[1][1:].lower()", "os.path.splitext(name)[1][1:]"),
    "O6 goals that ask to delete, send or run are accepted": (PL, "        if not tokens or any(t in _REFUSE_TOKENS or t.startswith((\"delet\", \"remov\", \"eras\", \"destroy\")) for t in tokens):", "        if not tokens:"),
    "O7 a plan may exceed the action limit by one": (PL, "if len(actions) + (2 if needs_folder else 1) > MAX_ACTIONS:", "if len(actions) + (2 if needs_folder else 1) > MAX_ACTIONS + 1:"),
    "O8 files dated before 1970 are filed under a date": (PL, "    if mtime_ns is None or mtime_ns < 0:", "    if mtime_ns is None:"),
    "O9 files inside sub-folders are moved too": (PL, "        top = {e.path: e for e in listing if \"/\" not in e.path}", "        top = {e.path: e for e in listing}"),
    "O10 asking for both type and date is accepted": (PL, "        if wants_date and wants_type:", "        if False:"),
    "O11 skipped files are not mentioned": (PL, "                notes.append(f\"{name}: a hidden file, left where it is\")", "                pass"),
    # engine rules the evil planner depends on
    "V1 the hard-gate rule name is lost (shell becomes a plain unknown op)": (ACT, "            if op.strip().lower() in HARD_GATE_OPS:", "            if False:"),
    "V2 moving onto an existing destination is allowed": (SIM, "        if dst.exists:\n            raise Rejected(\"R3.destination_exists\", f\"{action.dst!r} already exists\")\n        if dst.parts[:len(src.parts)] == src.parts:", "        if False:\n            raise Rejected(\"R3.destination_exists\", f\"{action.dst!r} already exists\")\n        if dst.parts[:len(src.parts)] == src.parts:"),
    "V3 chmod accepts a setuid mode": (ACT, "CHMOD_MODES = (\"0600\", \"0644\", \"0755\")", "CHMOD_MODES = (\"0600\", \"0644\", \"0755\", \"4755\")"),
    "V4 the action limit is doubled": (ACT, "MAX_ACTIONS = 500", "MAX_ACTIONS = 1000"),
}


def main() -> int:
    groups = {"unit": ["tests/unit/test_planners.py"], "P14": ["tests/properties/test_p14_evil_planner.py"]}
    killed = 0
    survivors: list[str] = []
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-planner-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            survivors.append(label + " (patch not applied)")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        verdicts = {}
        for name, targets in groups.items():
            code, reason = run_tests(work, targets, [])
            verdicts[name] = "kill" if (code and reason) else ("ERROR?" if code else "-")
        hit = any(v == "kill" for v in verdicts.values())
        status = "KILLED" if hit else ("ERROR?" if any(v == "ERROR?" for v in verdicts.values()) else "SURVIVED")
        killed += status == "KILLED"
        if status != "KILLED":
            survivors.append(label)
        print(f"{status:8} unit={verdicts['unit']:6} P14={verdicts['P14']:6} {label}", flush=True)
    print(f"\nkilled: {killed} of {len(MUTANTS)}")
    for s in survivors:
        print(f"NOT KILLED: {s}")
    shutil.rmtree("/tmp/bones-planner-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
