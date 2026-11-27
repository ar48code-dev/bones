# Requirements: ORBIT (App A: organize files, with verified undo)

## Introduction
Non-technical people say what they want done with their files; ORBIT proposes a plan from the closed action set, shows it as a readable diff, runs it after approval, and can undo it with proof. Built on `bones/`. Runs locally (user picks folders) and as a hosted sandbox (seeded messy folder, no access to real files).

## Scope for the 7-day build
- **P0:** A1-A7, A11, A12, A13 (hosted sandbox with caps, plan diff, run, verified undo, evil planner panel, crash recovery on start). The chaos button belongs to `proof-playground` P-2 (P0).
- **P2 (only if solid):** A8 (local mode with a signed scope policy), A9 (consent and masking for file contents; the default planner already uses names, types, sizes and dates only, so A9 holds by construction until a content-reading planner exists).
- **CUT (kept here for traceability, not built):** A10 (diagnose view), A14 (voice input).

## User stories
1. As a non-technical user, I want to type "organize my Downloads" and see exactly what will move where before anything happens.
2. As a user, I want one prominent Undo after every run and an honest report of what was restored.
3. As a user, I want to know which steps are safe, which have side effects, and which are blocked.
4. As a judge, I want to try ORBIT in my browser without installing anything or touching real files.
5. As a user, I want to understand why my computer feels slow, with evidence, and optionally a cleanup plan.

## Acceptance criteria (EARS)
A1. WHEN the user enters a goal THEN ORBIT SHALL produce a plan using only the closed action set, via a Planner, and SHALL show intent, steps, risk class and a before -> after diff.
A2. WHEN a goal cannot be mapped to allowed actions THEN ORBIT SHALL say so plainly and propose nothing.
A3. WHEN a plan has many steps THEN ORBIT SHALL show grouped summaries (by action, type, folder) with expandable detail, and SHALL let the user remove or reorder steps before approval.
A4. WHEN the user approves THEN ORBIT SHALL run the plan with live progress, write the journal and a receipt, and show "What just happened".
A5. WHEN a plan finishes THEN an Undo button SHALL be visible; after undo ORBIT SHALL show per-step results and whether E3 verification passed.
A6. IF a conflict prevents part of an undo THEN ORBIT SHALL keep the user's changes and explain exactly what could not be restored.
A7. WHERE the app runs in hosted mode THEN all file operations SHALL happen inside a per-session temporary folder with size, file-count and time caps, and SHALL never touch the host's real files.
A8. WHERE the app runs locally THEN the user SHALL explicitly choose scope folders, the scope policy SHALL be signed, and protected paths SHALL be refused.
A9. The default planner SHALL use only file names, types, sizes and dates; file contents SHALL be read only with explicit per-session consent, and masked before any model sees them.
A10. WHEN "why is my computer slow?" is asked THEN ORBIT SHALL show CPU, memory, disk and large-folder evidence with plain explanations and SHALL NOT claim certainty it lacks; it MAY offer a cleanup plan from the same action set.
A11. WHERE the "evil planner" demo is enabled THEN ORBIT SHALL still enforce every rule and SHALL show which rule rejected each dangerous step.
A12. The interface SHALL show a visible badge for hosted sandbox mode, SHALL be keyboard accessible, and SHALL teach the trust model in under 60 seconds on first use.
A13. IF the app stops during a run THEN on next start it SHALL recover and offer undo or resume (R6).
A14. Voice input is OPTIONAL (stretch); IF voice fails THEN text input SHALL still work. Screen reading is NOT in scope unless it works and is tested.
