# BONES: the skeleton for AI agents you can undo (Kiroween 2026, Skeleton Crew)
Working names (BONES, ORBIT, Second Chance) may change before submission.

**Idea:** every action an AI agent takes gets the control that matches how undoable it is: journal + verified undo, staged commit with a cancel window, or a hard gate.

- `bones/`: the reusable runtime (to be built from scratch in Kiro).
- `apps/orbit/`: App A, organizes files from plain-English goals, plan as a diff, verified undo.
- Second Chance (payments you can still cancel) was **cut on 2026-11-30**: not built, not claimed. ORBIT is the single app.
- `.kiro/`: steering, specs, settings. `docs/`: contract, hooks, write-up outline, real-vs-simulated table, demo script, checklist, build log, known issues.
- `_reference/`: an earlier prototype written outside Kiro, **design reference only**. Git-ignored, not shipped, no code copied. Disclosed here and in the write-up, together with the first drafts of the specs, steering and hook scripts, which were written with an AI assistant (Claude, in a chat) before the build. Kiro revised them; see `docs/BUILD_LOG.md`.

## Status
Built so far (see `docs/BUILD_LOG.md` for commands and counts): the closed action schema, scope enforcement in two modes, and their tests. No apps, journal, vault, engine or MCP server yet. Python 3.10 or newer. Numbers in this README must come from real runs in this repository (`make fuzz` -> `docs/scorecard.json`). The earlier prototype's numbers are not evidence for this repo. The prototype's review also found a real scope-check bug, described in `docs/KNOWN_SEED_ISSUES.md`; the first task is a failing regression test for it.

## How to use with Kiro
1. Fill the LICENSE name, open this folder in Kiro, confirm `.kiro/steering` and `.kiro/specs` load.
2. Paste `KIRO_MASTER_PROMPT.md`.
3. Create the hooks from `docs/KIRO_HOOKS.md`. Keep `docs/BUILD_LOG.md` current. Commit often.
4. Before submitting, walk `docs/SUBMISSION_CHECKLIST.md`.

Limits are listed in `docs/CONTRACT.md` section 10. Nothing here claims voice, screen reading, a desktop installer or real-money payments.
