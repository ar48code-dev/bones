# BONES: the skeleton for AI agents you can undo (Kiroween 2026, Skeleton Crew)

**Idea:** every action an AI agent takes gets the control that matches how undoable it is: journal + verified undo, staged commit with a cancel window, or a hard gate.

## Hosted Apps (Judges Start Here)

| App | What it does | URL |
|---|---|---|
| ORBIT | Organizes files from plain-English goals. Plan shown as a diff, approve, run, verified undo. | https://bones-orbit.onrender.com |
| Second Chance (hosted as `bones-staged-pay`) | Payments with a cancel window. Simulated provider: no money moves. | https://bones-staged-pay.onrender.com |

Both apps are set up to run on Render (`render.yaml`). The addresses above are the planned ones and are not confirmed live until the deploy is checked. No credentials needed. Wallets and sandboxes sit on the container's temporary disk, so a restart or redeploy forgets them.

## Repository Structure

- `bones/`: the reusable runtime (journal, vault, engine, masking, planners, receipts).
- `apps/orbit/`: ORBIT, the file organizer app.
- `apps/second_chance/`: Second Chance, the payments app with a cancel window (simulated provider).
- `mcp/`: MCP server exposing the verifier to Kiro.
- `tests/`: unit, property, and end-to-end tests.
- `docs/`: contract, demo script, build log, known issues.

## Quick Start

```bash
# Run ORBIT locally
make orbit

# Run Second Chance locally
make second-chance

# Run the full test suite (RAM temp, both Pythons)
make test-all

# Run the final disk-based gate
make test-disk
```

## Test Results

Numbers come from real runs in this repository (`make test-all` -> `docs/BUILD_LOG.md`):

- **2437 tests passed** on Python 3.10 and 3.11 (batch gate, commit ff73c15).
- Mutation and fuzz evidence is regenerated on the final commit; until then see `docs/CONTRACT.md` section 11 for the commit it was measured on.

See `docs/BUILD_LOG.md` for commands, counts, and exit codes.

## What Was Built

The BONES runtime plus two apps:

| Component | Description |
|---|---|
| Journal | Hash-chained, verified, replayable. |
| Vault | Content-addressed file storage. |
| Engine | Dry-run simulator, action validator. |
| Masking | Secrets and personal data filtered. |
| Planners | Keyword-based rules (no language model). |
| Receipts | Ed25519-signed, hash-chained. |
| Access Control | Sessions, CSRF, Origin checks. |
| MCP Server | Read-only verifier tools for Kiro. |

## Disclosure

- `_reference/`: an earlier prototype written outside Kiro, **design reference only**. Git-ignored, not shipped, no code copied.
- First drafts of specs, steering, and hook scripts were written with an AI assistant (Claude, in a chat) before the build. Kiro revised them; see `docs/BUILD_LOG.md`.
- The payment provider in Second Chance is simulated. No money moves, no bank or card is involved.

## Limits

Listed in `docs/CONTRACT.md` section 10. Key points:

- Linux only.
- Tamper-evident, not tamper-proof.
- Crash results are against our disk model.
- Random testing is evidence, not proof.
- No language model is connected (planners are keyword rules).
- Wallets are lost on restart or redeploy.
- `make test-disk` not yet run.

Nothing here claims voice, screen reading, a desktop installer, or real-money payments.
