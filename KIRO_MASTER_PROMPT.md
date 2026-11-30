]633;E;printf '> **Superseded in part on 2026-11-30:** Second Chance is cut, the Python floor is 3.10, and the task order and priorities now live in `docs/PLAN.md` and `.kiro/specs/bones-runtime/tasks.md`. Treat anything below about Second Chance, STAGED_COMMIT apps or the day-3 checkpoint as history.\\n\\n';6759a315-8242-4751-8a55-466764d89caa]633;C> **Superseded in part on 2026-11-30:** Second Chance is cut, the Python floor is 3.10, and the task order and priorities now live in `docs/PLAN.md` and `.kiro/specs/bones-runtime/tasks.md`. Treat anything below about Second Chance, STAGED_COMMIT apps or the day-3 checkpoint as history.

# PASTE THIS INTO KIRO (after opening this folder as the workspace)

You are building a Kiroween 2026 entry in the **Skeleton Crew** category. Read everything below, then read `.kiro/steering/*` and `.kiro/specs/*` (four specs, each with requirements.md, design.md, tasks.md), `docs/CONTRACT.md`, and `_reference/`.

## The project in one paragraph
A reusable runtime ("BONES", folder `bones/`) that lets an AI agent *propose* actions while code *decides, records and reverses* them. Every action gets the control matching how undoable it is: JOURNAL_UNDO (file actions with a write-ahead journal, our own vault and verified undo), STAGED_COMMIT (payments: authorize, hold with a cancel window, capture or void), HARD_GATE (not expressible, blocked). Two distinct applications use it: **ORBIT** (`apps/orbit/`, organizes files, plan shown as a diff, verified undo) and **Second Chance** (`apps/second_chance/`, payments with a cancel window, simulated provider by default). A proof harness and a "break it yourself" playground let judges attack it.

## How to work
1. Use Kiro's **spec workflow**: open the four specs in this order: `bones-runtime`, `orbit-app`, `second-chance-app`, `proof-playground`. Review requirements and design, improve them if you find gaps (tell me what you changed and why), then execute `tasks.md` one task at a time.
2. After every task: run `make test`; fix failures at the cause; append a dated factual entry to `docs/BUILD_LOG.md` (task, Kiro feature used, results, bugs found).
3. `_reference/` holds an earlier prototype written outside Kiro (design reference only). Build everything from scratch in this workspace and do not copy code from it. It is git-ignored and disclosed in the README and write-up. Re-derive its findings with new tests: restoring folder modification times, write-ahead ordering for recovery, and the scope-escape bug in `docs/KNOWN_SEED_ISSUES.md`.
4. Write the property tests from the requirements (Hypothesis, `tests/properties`), including crash injection, external edits, scope escapes, simulator parity and staged-commit invariants. Do not delete, weaken or skip them to get green. If a property fails, show the shrunk counterexample, find the root cause, and record it in `docs/BUILD_LOG.md`.
5. Create the hooks listed in `docs/KIRO_HOOKS.md` using Kiro's Hooks UI and test each in the Test panel. Tell me what each hook caught or missed.
6. Create the MCP server (`mcp/bones_mcp.py`) per spec task T16 and register it in `.kiro/settings/mcp.json`; check the current MCP docs for the right SDK and config. Use its tools yourself while building and say how it helped.
7. Try a read-only custom agent ("Auditor") that reviews changes against `docs/CONTRACT.md` and `honesty.md`, and any relevant Kiro Powers. Report honestly, including "not useful".

## Priorities for the 7-day build (finish in this order; the per-spec `tasks.md` files carry the same tags)
- **P0 (must work perfectly):** closed schema; scope enforcement (`fdwalk` baseline, `openat2` as an extra when available; both pass the same adversarial path tests); dry-run simulator parity; on-disk hash-chained journal; undo with conflict handling and E3 verification; crash recovery (random crash points plus exhaustive for plans up to 3 actions, labelled "against our disk model, not real hardware"); hosted ORBIT sandbox with caps, chaos button and evil planner; scorecard page from real runs; mutation testing with 5-8 planted bugs; README and the real-vs-simulated table; **the Kiro hooks** (owner decision: cheap and judged), created in this order: shell guard and secret scan first, the Stop-hook build-log entry from day one, the test-running hooks once tests exist.
- **P1:** state root (one SHA-256 over the canonical manifest, no Merkle tree); plan linter with 3 rules; approval token bound to the plan hash (HMAC, single use); receipts with a chain and, if time allows, Ed25519 plus the standalone verifier; Second Chance with the simulated provider; signed policy (Ed25519); timeline; MCP server; attack panel.
- **P2:** masking and consent for file contents; local mode with a signed scope policy; the Auditor custom agent.
- **Cut (not built, not claimed):** adapter conformance kit, SQLite adapter, diagnose view, voice, PayPal sandbox provider, selective undo, second restore path.
- **Checkpoint:** if Second Chance is not solid at the end of day 3, tell the owner; the project then switches to the Frankenstein category with one polished app.

## Non-negotiable rules (from `.kiro/steering/honesty.md`)
Never fabricate results; every number comes from a real run with its command and seed. Never hard-code expected outputs. Label every simulated part in the UI ("Simulated provider"). No credentials in the repo (environment variables only). The hosted apps must work with no credentials. A captured payment is never called "undo"; it is a refund. Do not claim voice, screen reading, a desktop installer or real-money payments unless they truly work and are tested.

## Definition of done
- `make test` and `make props` pass from a fresh clone; `make fuzz` prints a real scorecard saved to `docs/scorecard.json`.
- Both apps run with one command each (see their READMEs) and are deployable with a Dockerfile; a free-tier host plan that stays up until Jan 29, 2027 is documented.
- Dark, accessible, polished UI: keyboard operable, high contrast, reduced-motion respected, a persistent "Sandbox" or "Simulated" badge where relevant.
- `docs/REAL_VS_SIMULATED.md`, `docs/BUILD_LOG.md` and the README are accurate; `docs/SUBMISSION_CHECKLIST.md` items are satisfied.

## Report back to me
At the end of each spec: what was built, test and fuzz numbers (real), what failed or was cut, and which Kiro features helped. Ask me before changing scope, adding dependencies, or weakening any requirement.
