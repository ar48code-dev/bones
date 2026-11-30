---
inclusion: always
---
# Product: BONES skeleton + ORBIT (Kiroween 2026; category to be confirmed by the owner)
**Scope change of 2026-11-30 (owner decision):** Second Chance (the payments app) is CUT; it is not built and not claimed. ORBIT is the single polished app, with the full P0 core under it. The STAGED_COMMIT control stays in the closed vocabulary (R16) but has no implementation in this build; the table row below describes the design, not a feature. Whether the single-app result still fits Skeleton Crew or should be submitted as Frankenstein is the owner's call.

**One idea:** every action an AI agent takes gets the control that matches how undoable it is.

| Control (primary field) | What it does | Example |
|---|---|---|
| JOURNAL_UNDO | write-ahead journal + our own vault + verified undo | move / rename / trash / copy / chmod a file |
| STAGED_COMMIT | stage first, commit later, cancel window, then commit or void | payment: authorize now, capture later, void to cancel |
| HARD_GATE | not expressible in the plan schema (blocked) | permanent delete, arbitrary shell, unknown network writes |

Two separate axes (R16): the **control** above drives behavior; the **risk badge** (FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE, NO_UNDO) is what the UI shows the user. A pending payment is PARTIALLY_REVERSIBLE; after capture it is NO_UNDO and only a refund exists.

**Skeleton (`bones/`)**: the reusable runtime: typed actions, validator, dry-run simulator, journal, vault, undo, staged commits, signed policy, masking, planners, timeline.
**App A (`apps/orbit/`)**: organizes files from plain-English goals. Plan shown as a diff, approve, run, verified undo.
**App B (`apps/second_chance/`)**: CUT (2026-11-30). Was: payments with a cancel window.
**Proof (`bones/fuzz.py` + playground)**: judges can try to break it: chaos mode, escape attempts, an "evil planner".

Audience: non-technical people who fear AI touching their files or money; judges who will click the hosted URL.
Non-goals: general GUI control, arbitrary shell, permanent delete, real-money payments, multi-OS guarantees, claiming perfect AI understanding.
Vocabulary: Plan, Action, Journal, Vault, Receipt, Timeline, Equivalence levels E1 (structure+content), E2 (+permissions), E3 (+modification times).
