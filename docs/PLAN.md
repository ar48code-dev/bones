# Plan (corrected 2026-11-30, from the real repository state)

This replaces the proposed "fix, change and add plan". Source of truth for requirements stays `.kiro/specs/*`; where this file and a spec differ, the spec wins and this file is wrong. Decisions below are the owner's, recorded in `docs/BUILD_LOG.md` (row "Spec change").

## 1. State at the start of this plan
| Item | State | Evidence |
|---|---|---|
| T0 errors, Hypothesis profiles | done | commit `2d09c03` |
| T1 closed action schema, Property P9 | done | commit `6098f72` |
| T2 platform probe, Scope (fdwalk and kernel), race test, Property P3 | done | commit `108c7f3`; 87 regression tests green in both modes |
| T17 hooks | files and scripts done; only the shell guard has been seen firing in the IDE | `docs/BUILD_LOG.md` rows of 2026-11-30 |
| Spec change (floor 3.10, Second Chance cut, T7b conditional, truncation limit) | done | commit `47c42fb` |
| Test suite | 366 passed on Python 3.10.12 and on 3.11.16 | `make test-all` |
| Nothing else | no simulator, journal, vault, engine, planners, fuzz, apps, MCP server, Dockerfile | `ls bones apps mcp` |

## 2. Ground rules (from `.kiro/steering/honesty.md`, unchanged)
- Every number comes from a real run, with its command and seed. Earlier prototype numbers are not evidence for this repo.
- `_reference/` is design reference only: no copied code.
- Never delete, weaken or skip a property test to get green. If a requirement is wrong, change the spec first and say why in the BUILD_LOG.
- Ask before changing scope, adding a dependency or weakening a requirement.
- Python floor 3.10. No feature newer than 3.10. Run the suite on 3.10 and 3.11 (`make test-all`).
- Each task: failing test first, implementation, `make test`, a BUILD_LOG row with real counts, commit, report.
- Do not "Always allow" broad shell patterns.

## 3. Order of work (P0)
Time budget: the stated deadline is 2026-12-04, 2:00 PM Pacific (not verified by me). That is about 3.3 days from the evening of 2026-11-30. The order below is fixed; if time runs short, cut from the bottom of the list, not from the gates.

| # | Task | What | Gate (must be true before the next task) |
|---|---|---|---|
| 1 | T3 | `fsstate.py` (E1-E3 snapshots, deep), `simulate.py` (umask injection) | Property P2: the generator produces `..`, sibling-prefix, symlinks, long names, Unicode, existing targets and umask variation; simulator and executor agree on accept/reject and final state. The executor does not exist yet, so P2 first runs against a minimal reference executor written for the test (labelled as such) and is re-pointed at the engine in T6 |
| 2 | T4 | Write the canonical journal-entry serialisation into design.md FIRST. Then `ioops.py` (all disk effects), `journal.py` (JSONL, fsync, hash chain, `verify_journal`, scope and rename mode per entry) | Property P8: editing, reordering or removing a MIDDLE entry fails verification. Removing the LAST entries is not detected (documented limit, see CONTRACT section 10) |
| 3 | T5 | `vault.py`: content-kept trash, capacity check, retention, orphan cleanup | Unit tests; capacity-exceeded refuses before changing anything |
| 4 | T6 | `engine.py`: validate, simulate, apply, record; undo with conflict policy, folder-mtime restore, E3 verification with the achieved level reported, idempotent undo, LIFO rule | Properties P1, P6, P7, P18; P2 re-pointed at the engine |
| 5 | T7 | Crash recovery, including orphaned half-written vault copies; random crash points; Property P5 | Recovery plus undo restores E3 or reports a conflict, for random plans and random crash points |
| 6 | T8 | Atomic plans, Property P4 | A failing step rolls the whole plan back |
| 7 | T9 | `summary.py`: grouped summaries, confirmation thresholds | Unit tests |
| 8 | T12 | `planners.py`: RuleBasedOrganizer, EvilPlanner with the evil corpus, Property P14 | Every evil-corpus plan is rejected with a named rule or is harmless |
| 9 | T15 / X1 | `bones/fuzz.py`, `make fuzz` writes `docs/scorecard.json` (date, command, seed, commit, scope mode, rename mode) | The scorecard numbers come from a real run |
| 10 | T19 / X6 | 5 to 8 planted bugs, `make mutants`, killed/total in the scorecard | Survivors reported as test gaps |
| 11 | ORBIT O1-O7, O11, O12, O14 | One polished app: diff view, approve, run, verified undo, hosted sandbox, evil planner panel, crash recovery on start, README, Dockerfile (Python 3.11), deploy | The deployed URL is tested, not just local |
| 12 | X2, X4 | Chaos endpoint, scorecard page with limits beside the numbers | |
| 13 | T18 | Update CONTRACT, REAL_VS_SIMULATED, BUILD_LOG from real results; replace or remove every "earlier prototype" number | No unlabelled prototype number remains |

## 4. If time remains (in this order)
1. T7b: `CrashSimOps` and exhaustive crash points for plans up to 3 actions, Property P15. Results are labelled "against our disk model, not real hardware". Only after T7 is green. If it is not built, README and CONTRACT say so.
2. T20 state root, T21 linter, T22 approval token, T23 receipts with the journal head anchor (this is what would let `verify_journal` detect tail truncation), T11a/T11 Ed25519 and policy, T16 MCP server (check the current MCP docs before writing), T14 timeline, X3, X5.
3. P2: masking (T13), local mode (O8), consent (O9).

## 5. Cut (not built, not claimed)
Second Chance and the STAGED_COMMIT machinery (T10, R15, B-tasks); the "third app" idea; adapter conformance kit; SQLite adapter; selective undo; second restore path; Merkle tree; diagnose view; voice; PayPal sandbox provider. The STAGED_COMMIT control still exists in the action vocabulary but nothing implements it.

## 6. Open items for the owner
1. `LICENSE` still reads `[YOUR NAME]`; the reply was the literal placeholder. A real name is needed.
2. Category: with one app, is this still Skeleton Crew, or should it be submitted as Frankenstein? Re-read the rules page and tell me what it says about the number of apps.
3. Confirm from your own records that the prototype and first spec drafts date from after 2026-10-30.
4. Hosting: which free host stays up until 2027-01-29.
5. Final project names.
6. Create the hooks in the Hooks panel and report what the Test panel shows (payload shape, trigger names `PostFileSave` and `PostTaskExec`, the `askAgent` action type).
7. Linter defaults (R26) if T21 is reached; MCP SDK name before T16.

## 7. Environments
- `.venv` (Python 3.10.12) and `.venv311` (Python 3.11.16, from `~/.local/bin/python3.11`), both git-ignored. Create with `python3.10 -m venv .venv` and `~/.local/bin/python3.11 -m venv .venv311`, then `pip install -r requirements.txt` in each. `make test-all` runs both.
