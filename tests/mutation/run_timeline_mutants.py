"""Planted bugs for the timeline (T14) and its staged-commit view, on throwaway copies in /tmp (the repository is never touched).
    python tests/mutation/run_timeline_mutants.py
KILLED = the timeline unit tests or the property FAIL WITH AN ASSERTION OR A RUNTIME ERROR (anything else is reported as ERROR? and
never counted)."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

TL, CM = "bones/timeline.py", "bones/commit.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "T1 every live plan offers undo, not only the latest": (TL, "        can_undo = pid == latest_live                    # an interrupted", "        can_undo = pid in live                    # an interrupted"),
    "T2 an undone plan still offers undo": (TL, "            item_state, action, badge = \"undone\", None, RiskBadge.FULLY_REVERSIBLE", "            item_state, action, badge = \"undone\", \"undo\", RiskBadge.FULLY_REVERSIBLE"),
    "T3 a blocked plan never offers the retry": (TL, "            item_state, action = \"blocked\", (\"undo\" if can_undo else None)", "            item_state, action = \"blocked\", None"),
    "T4 an interrupted plan offers undo": (TL, "            item_state, action = \"failed\", None\n            detail = \"this plan was interrupted", "            item_state, action = \"failed\", \"undo\"\n            detail = \"this plan was interrupted"),
    "T5 a captured payment is shown as partly reversible": (TL, "\"committed\": RiskBadge.NO_UNDO, \"refunded\"", "\"committed\": RiskBadge.PARTIALLY_REVERSIBLE, \"refunded\""),
    "T6 a pending payment is shown as no-undo": (TL, "_STAGED_BADGE = {\"pending\": RiskBadge.PARTIALLY_REVERSIBLE", "_STAGED_BADGE = {\"pending\": RiskBadge.NO_UNDO"),
    "T7 cancel is still offered at the deadline": (TL, "        action = \"cancel\" if now_ns < view.expires_at else None", "        action = \"cancel\" if now_ns <= view.expires_at else None"),
    "T8 the countdown is not clamped at zero": (TL, "        countdown = max(0, view.expires_at - now_ns)", "        countdown = view.expires_at - now_ns"),
    "T9 a committed payment offers cancel": (TL, "    elif state == \"committed\":\n        detail", "    elif state == \"committed\":\n        action = \"cancel\"\n        detail"),
    "T10 a refund is described as an undo": (TL, "detail = f\"refunded {view.amount}; the capture still happened and stays in the history\"", "detail = f\"undone: {view.amount} returned\""),
    "T11 refusals are not sorted into time order": (TL, "    rows.sort(key=lambda r: r[0])\n", "    pass\n"),
    "T12 equal times are ordered by source in reverse": (TL, "_SOURCE_ORDER = {\"journal\": 0, \"staged\": 1, \"blocked\": 2}", "_SOURCE_ORDER = {\"journal\": 2, \"staged\": 1, \"blocked\": 0}"),
    "T13 a hard-gate refusal is shown under the journal control": (TL, "    control = Control.HARD_GATE if entry.rule == \"R10.hard_gate\" else Control.JOURNAL_UNDO", "    control = Control.JOURNAL_UNDO"),
    "T14 a failed rollback is shown as safe": (TL, "ok = bool(end and end.data.get(\"rolled_back\"))", "ok = True"),
    "T15 the blocked log keeps the oldest entries instead of the newest": (TL, "        del self._entries[: max(0, len(self._entries) - self._capacity)]", "        del self._entries[self._capacity:]"),
    "T16 hostile text is not shortened": (TL, "    return text if len(text) <= limit else text[: limit - 1] + \"\\u2026\"", "    return text"),
    "T17 a staged view shares the live payload object": (CM, "StagedView(r.ref, copy.deepcopy(r.payload),", "StagedView(r.ref, r.payload,"),
    "T18 staged views come out in reverse order": (CM, "        return tuple(StagedView(", "        return tuple(reversed(tuple(StagedView("),
}
# T18 needs the closing parenthesis too; handled below by patching the generator end.


def main() -> int:
    groups = {"unit": ["tests/unit/test_timeline.py", "tests/unit/test_staged_commit.py"],
              "prop": ["tests/properties/test_timeline_matches_the_engine.py"]}
    killed = 0
    survivors: list[str] = []
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-timeline-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            survivors.append(label + " (patch not applied)")
            continue
        patched = source.replace(old, new, 1)
        if label.startswith("T18"):
            patched = patched.replace("for r in self._records.values())\n", "for r in self._records.values())))\n", 1)
        open(os.path.join(work, path), "w", encoding="utf-8").write(patched)
        verdicts = {}
        for name, targets in groups.items():
            code, reason = run_tests(work, targets, [])
            verdicts[name] = "kill" if (code and reason) else ("ERROR?" if code else "-")
        hit = any(v == "kill" for v in verdicts.values())
        status = "KILLED" if hit else ("ERROR?" if any(v == "ERROR?" for v in verdicts.values()) else "SURVIVED")
        killed += status == "KILLED"
        if status != "KILLED":
            survivors.append(label)
        print(f"{status:8} unit={verdicts['unit']:6} prop={verdicts['prop']:6} {label}", flush=True)
    print(f"\nkilled: {killed} of {len(MUTANTS)}")
    for s in survivors:
        print(f"NOT KILLED: {s}")
    shutil.rmtree("/tmp/bones-timeline-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
