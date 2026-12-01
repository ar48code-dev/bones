# Plan: ordered tasks and quality gates

Source of truth for requirements stays `.kiro/specs/*`; where this file and a spec differ, the spec wins and this file is wrong. The rules for how work is done are in `.kiro/steering/working-agreement.md` and `.kiro/steering/honesty.md`. A task is finished when its gate is met, and nothing is cut, reordered or lowered on its own. If a gate cannot be met, say so, give options and wait for the owner.

## 1. Done (evidence: `docs/BUILD_LOG.md`, `make test-all`)
| Task | What exists | Gate that was met |
|---|---|---|
| T0 | `bones/errors.py`, Hypothesis profiles (`default`, `fast`, `ci`) | `Rejected` refuses an empty rule |
| T1 | `bones/actions.py`: closed schema, control and risk badge per action | Property P9; HARD_GATE not expressible |
| T2 | `bones/platform.py`, `bones/scope.py`: fdwalk and kernel modes, race test | 87 regression tests green in both modes; Property P3 |
| T3 | `bones/fsstate.py`, `bones/simulate.py` | Property P2 (generator produces `..`, sibling prefixes, symlinks, long names, Unicode, umask); 7 of 7 planted simulator bugs killed |
| T4 | canonical journal format in design.md, `bones/ioops.py`, `bones/journal.py` | Property P8: edit, delete, reorder and truncate all fail verification; 8 of 8 planted journal bugs killed (7 by P8, 1 by a unit test) |
| T17 | hook files and scripts | Only the shell guard has been seen firing in the IDE; the rest are open until the Hooks panel's Test output is seen |

## 2. Order of work
Each task: failing test first, implementation, `make test-all`, mutation check where the spec asks, BUILD_LOG row, commit. Edit and commit are separate steps.

### BONES core (P0)
| # | Task | What | Quality gate |
|---|---|---|---|
| 1 | T5 | `vault.py`: content-kept trash, capacity check, retention, orphan cleanup | A plan that does not fit is rejected before anything changes; orphan copies are removed |
| 2 | T6 | `engine.py`: validate, simulate, apply, record; undo with conflict policy, restore folder mtimes, E3 verification with the achieved level reported, idempotent undo, last-in-first-out | Properties P1, P6, P7, P18 pass. Then P1, P2, P6 and P7 are re-pointed at the real engine; `tests/reference_executor.py` stays only as a cross-check |
| 3 | T7 | Crash recovery, including orphaned half-written vault copies; random crash points | Property P5: recover then undo restores E3 or reports a conflict |
| 4 | T7b | `CrashSimOps` disk model; every crash point of every plan of up to 3 actions | Property P15; every result is labelled "against our disk model, not real hardware" |
| 5 | T8 | Atomic plans | Property P4: a failing step rolls the whole plan back |
| 6 | T9 | `summary.py`: grouped summaries, confirmation thresholds | Unit tests |

### BONES core (P1)
| # | Task | What | Quality gate |
|---|---|---|---|
| 7 | T10 | `commit.py`: StagedCommit state machine, injectable clock, provider port (`stage`, `commit`, `cancel`, `refund`, `status`), idempotency | Property P10: commits at most once, never after cancel. A captured payment is a refund, never "undo" |
| 8 | T11a, T11 | Pure-Python Ed25519 checked against the RFC 8032 vectors; signed policy with a pinned public key | Property P12: an unsigned or modified policy is refused |
| 9 | T12 | `planners.py`: Planner interface, RuleBasedOrganizer, EvilPlanner and its corpus | Property P14: every evil-corpus plan is rejected with a named rule or is harmless |
| 10 | T14 | `timeline.py` | Unit tests |
| 11 | T15 / X1 | `python -m bones.fuzz --trials N --seed S --out FILE`; `make fuzz` writes `docs/scorecard.json` | Numbers come from a real run with seed, command and commit |
| 12 | T19 / X6 | `tests/mutation/`, `make mutants`, 5 to 8 planted bugs | killed/total goes into the scorecard; every survivor is reported as a test gap |
| 13 | T20 to T23 | Manifest and state root; plan linter; approval token; receipts and standalone verifier | Properties P17, P16 and the receipt tests pass |
| 14 | T16 | `mcp/bones_mcp.py` (check the current MCP docs for the SDK name and API first) | No approval tool in the tool list; the agent credential gets 403 on the approve route; Origin and CSRF checks pass |

### Apps and proof
| # | Task | What | Quality gate |
|---|---|---|---|
| 15 | ORBIT (O1 to O7, O11, O12, O14) | Plan as a diff, approve, run, verified undo, hosted sandbox, evil planner panel, crash recovery on start, README, Dockerfile (Python 3.11) | The app runs with one command; the deployed URL is tested, not just the local one; keyboard operable, high contrast, reduced motion respected, a persistent "Sandbox" badge |
| 16 | Second Chance (B-tasks) | Payments with a cancel window on the simulated provider | **Done when the simulated provider works end to end, its property tests pass, and the app runs with one command.** Every simulated part is labelled "Simulated provider". If it cannot meet this, tell the owner and propose options |
| 17 | X2, X3, X4, X5 | Chaos endpoint, attack panel, scorecard page with limits beside the numbers, replay by seed | Pages show real runs only |
| 18 | Hosting and T18 | Free host, Dockerfile, probe of `openat2` and `renameat2` on the host; update CONTRACT, REAL_VS_SIMULATED and BUILD_LOG from real results; replace or remove every "earlier prototype" number | No unlabelled prototype number remains |

### P2
Masking (T13), local mode (O8), consent (O9), the Auditor custom agent.

## 3. Not built (and not claimed)
Adapter conformance kit; SQLite adapter; selective undo; second restore path; Merkle tree; diagnose view; voice; PayPal sandbox provider; the "third app" idea (externally registered executors would weaken the closed schema of R1 and R10).

## 4. Open items for the owner
1. `LICENSE` holder name: the copyright line currently reads `<<FILL your name>>`, a placeholder. A real name is needed.
2. Hooks: create hooks 4, 6, 1, 2 and 5 in the Hooks panel and report what its Test panel shows (payload shape; the trigger names `PostFileSave` and `PostTaskExec`; the `askAgent` action type).
3. Hosting: which free host stays up for the whole judging period stated in the rules.
4. Final project names.
5. Confirm from your own records that the prototype and the first spec drafts fall inside the window the rules allow.
6. Linter defaults (R26): 40% of entries or 25% of bytes.
7. `.kiro/settings/mcp.json` exists but is untracked and disabled; T16 says it should not exist before the server does. Keep or delete?

## 5. Environments
`.venv` (Python 3.10) and `.venv311` (Python 3.11), both git-ignored. Create them with `python3.10 -m venv .venv` and `~/.local/bin/python3.11 -m venv .venv311`, then `pip install -r requirements.txt` in each. `make test-all` runs both; `make test` and `make props` use `.venv` when it exists.
