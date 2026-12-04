# BONES: give every AI action the control that fits how undoable it is

Kiroween 2026, category **Skeleton Crew**: one reusable skeleton, two different apps.

An AI agent should be able to *propose* things. Ordinary code should *decide, record and reverse* them. BONES is a small Python runtime that does this, and it picks the control by how undoable the action is:

| Control | Used for | What it does |
|---|---|---|
| **Journal and undo** | moving, renaming, copying, trashing files | writes the plan to a journal first, keeps its own copy of what it changes, and undoes with proof that the folder is back as it was |
| **Staged commit** | payments | authorize now, hold for a cancel window, capture exactly once when the window ends; cancel before that and nothing is taken |
| **Hard gate** | permanent delete, shell commands, unknown network writes | cannot be written in a plan at all; the plan is refused and the rule is named |

Two apps use the same skeleton and never import each other:

- **ORBIT** (`apps/orbit/`): organizes a messy folder from a plain sentence. You see the plan as a before-and-after list, approve it, and can undo it. Undo says "restored and verified" only if the whole folder matches the original, including contents, permissions and modification times.
- **Staged Pay** (`apps/second_chance/`): payments you can still cancel. A **simulated** provider; no money moves.

## Try it

You need Python 3.10 or newer on Linux.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
make orbit            # ORBIT           http://127.0.0.1:8000
make second-chance    # Staged Pay   http://127.0.0.1:8001
```

No account, key or network access is needed. Each app opens with a generated sandbox (ORBIT: a messy folder of about 60 files on the server; Staged Pay: a wallet with a simulated provider). Nothing on your computer is touched.

What to click in each app is written in `apps/orbit/README.md` and `apps/second_chance/README.md`. Both pages also have:

- **Evil planner:** a planner built to cheat. Every attack goes through the same gate and shows the named rule that stopped it.
- **Break it yourself:** write your own plan as JSON, run a bounded chaos test (crashes, conflicts, provider failures), and replay any failure from its key.
- **Scorecard** (`/scorecard.html`): the results of the real proof run and the planted-bug run, with command, seed and commit, and the list of what is **not** guaranteed.

## One skeleton, two apps

Both apps import the same `bones/` folder and copy none of it. The proof is generated from the code, not written by hand: each app serves it at `/skeleton.html` (data at `/api/skeleton`, file `docs/skeleton.json`). It lists which `bones` modules each app's own code imports, which ones both share, which only one uses, and checks the two boundary rules: `bones` imports no app, and the apps do not import each other. Regenerate it with `python3 scripts/render_skeleton.py --write`; a test fails if the file is out of date. It counts imports and lines; it does not judge the code.

## How it works

1. A **planner** turns a request into a plan made only of allowed steps. The planners here are keyword rules; no language model is connected. The safety does not depend on the planner.
2. The **validator** checks the plan against a closed schema and a scope or signed policy. The **simulator** shows what would change without changing anything.
3. A person **approves**. The approval is a single-use token tied to the exact plan and the state the person saw.
4. The **engine** journals first, then acts. A crash in the middle recovers from the journal.
5. Every decision goes into a hash-chained journal, and finished actions get Ed25519-signed receipts. `scripts/verify_receipt.py` checks a receipt chain on its own, with no help from the app.

The runtime is in `bones/`: typed actions, validator, dry-run simulator, journal, vault, undo, staged commits, signed policy, approval tokens, masking of secrets and personal data, planners, receipts, access control, chaos runner and scorecard. It uses the standard library plus `jsonschema`. An MCP server in `mcp/` lets Kiro itself run the verifier.

## What is real and what is simulated

Full table: `docs/REAL_VS_SIMULATED.md`. In short:

- **Real:** the runtime, both apps' logic, the pages, the journal, undo, receipts, the signed policy and the proof harness.
- **Simulated:** the payment provider in Staged Pay (an in-memory model; the badge says so on every screen). A real provider can differ in fees, timing and errors. An optional **PayPal Sandbox** provider exists (off by default, PayPal's test environment only, never live PayPal). It is tested against a stand-in of PayPal's published API, and against the real sandbox only when the owner runs `make paypal-check` with their own sandbox credentials; see `apps/second_chance/README.md`.
- **Not AI:** the planners are keyword rules.

## Check it yourself

```bash
make test-fast        # whole suite, temp files in RAM, quick property profile
make test-all         # whole suite on Python 3.10 and 3.11
make test-disk        # whole suite on the real disk (slowest)
make fuzz             # randomized proof run -> docs/scorecard.json
make mutants          # planted bugs; shows the tests catch them -> docs/mutants.json
```

Tests use pytest and Hypothesis. The browser tests need `node` and Chrome. Numbers for each run, with the command, are in `docs/BUILD_LOG.md`; the proof numbers and the commit they were measured on are in `docs/CONTRACT.md` section 11 and on each app's scorecard page.

## Limits

The full list is `docs/CONTRACT.md` section 10. The main ones:

- Linux only.
- Receipts and policies are tamper-evident, not tamper-proof.
- Crash tests run against our model of a disk, not real hardware.
- Random testing is evidence, not proof.
- Sandboxes and wallets last 10 minutes, and a restart forgets them.
- ORBIT works on its own sandbox folder only. Choosing your own folders (local mode) is not built.

## Repository map

| Path | Contents |
|---|---|
| `bones/` | the reusable runtime |
| `apps/orbit/`, `apps/second_chance/` | the two apps, each with its own README, server and static page |
| `mcp/` | MCP server that exposes the verifier to Kiro |
| `tests/` | unit, property, mutation and browser tests |
| `scripts/` | receipt verifier, hook scripts, evidence renderer |
| `docs/` | contract, real-vs-simulated table, demo script, project page (`docs/site/`) |
| `.kiro/` | steering, specs and hooks used to build it |
| `render.yaml`, `Dockerfile*` | hosting files |

## How it was built, and what came before

- Built in Kiro with specs (`.kiro/specs/`), steering (`.kiro/steering/`), hooks (`docs/KIRO_HOOKS.md`), an MCP server and property tests. The task-by-task record, with the bugs the tests found, is `docs/BUILD_LOG.md`. The files in `docs/` named `HANDOFF`, `PLAN`, `FIRST_TIME_WITH_KIRO` and `KIRO_MASTER_PROMPT` are build-process records, kept for history.
- An **earlier prototype** was written outside Kiro (folder `_reference/`, git-ignored and not shipped). It was used as a design reference only; no code was copied from it.
- The **first drafts of the specs, steering files and hook scripts** were written with an AI assistant (Claude, in a chat) before the build. Kiro revised them; the changes are in `docs/BUILD_LOG.md`.

## License

MIT, see `LICENSE`.
