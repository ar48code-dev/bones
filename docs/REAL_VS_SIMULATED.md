# What is real and what is simulated

Status words: **Real** = built here and tested; the test files are named in `docs/CONTRACT.md` and the numbers are in its section 11 (from `docs/scorecard.json` and `docs/mutants.json`, with command, seed and commit). **Simulated** = a stand-in, labelled as such wherever a user sees it. **Not built** = does not exist in this repository yet. Nothing here is "real when built".

| Part | Status | Notes |
|---|---|---|
| Typed actions, closed schema, validator, risk badges | Real | `bones/actions.py`; 5 file actions; permanent delete, shell and network write are not expressible |
| Scope enforcement | Real | two implementations (`kernel`: openat2 with RESOLVE_BENEATH, `fdwalk`: directory descriptors); Linux only |
| Dry-run simulator | Real | parity with the real executor is tested (P2) and counted in the scorecard |
| Journal (JSONL, fsync, hash chain, head anchor), vault, undo, conflict handling, recovery | Real | on a real local disk |
| Journal hash chain | Real | detects modified, reordered, removed and truncated records. **Not detected:** someone who rewrites both files and recomputes every hash; one forged record appended while the journal is one record ahead of its anchor. Tamper-evident, not tamper-proof |
| Crash tests (random: P5, `make fuzz`; exhaustive: P15) | Real tests, **simulated disk** | "against our disk model, not real hardware": no reordered writes, torn sectors or lost directory entries. `make test-disk` runs the suite on the real disk; it has not been run yet |
| Randomized proof harness (`bones.fuzz`) | Real | small random worlds (about 16 entries, depth 3); evidence, not proof |
| Planted-bug (mutation) runs | Real | hand-written bugs, each run against its own test files; the proof harness sees only some of the eight headline bugs (table in CONTRACT section 11) |
| Signed policy, receipts | Real | Ed25519 in pure Python (`bones/ed25519.py`, RFC 8032 vectors, cross-checked against the `cryptography` package in tests); keys on the same machine, so tamper-evident, not tamper-proof |
| Standalone receipt verifier | Real | `scripts/verify_receipt.py`, standard library only; cannot show that the last receipts were cut off unless told how many to expect |
| Approval tokens | Real | HMAC-SHA256, single use, expiring, bound to the plan hash and the state root; a same-user process that can read memory could read the secret (not claimed to be prevented) |
| Access rules for the approve route | Real, wired in ORBIT | `bones/access.py` (agent credential gets 403, session cookie, CSRF, Origin); ORBIT's run and undo routes are tested over HTTP, including 403 for the agent credential. Staged Pay does the same: every route that moves a payment or changes the policy returns 403 to the agent credential in its HTTP tests |
| Masking of secrets and personal data; consent for file contents | Real filter | patterns only: names and addresses pass through; hides many long numbers that are not cards. **No language model is connected**, so what is tested is what a planner is shown |
| Planner: `RuleBasedOrganizer` | Real, deterministic | keyword rules (type or month); no AI model; it refuses what it does not understand |
| Planner: language model | **Not built** | the runtime enforces every rule for any planner (P14) |
| Evil planner | Real fake adversary | a scripted malicious planner (66 attacks in `EVIL_CORPUS`) used by tests, the proof harness and the apps' panel |
| Staged-commit state machine (`bones/commit.py`) | Real | stage, commit, cancel window, void, refund; tested with a **test double** provider in `bones.fuzz` and with the app's simulated provider in Staged Pay |
| Payment provider: SimulatedProvider (Staged Pay, `apps/second_chance/`) | **Simulated** | an in-memory model of authorize, capture, void, expiry and refund with injectable failures (timeout before or after, error, duplicate); windows compressed; no money moves; a badge says so on every screen |
| Staged Pay app | Real code around a simulated provider | schema, signed policy, approval, journal, receipts, exactly-one capture and the journal-versus-provider parity check are real and tested (HTTP routes, property test over random lives, real headless Chrome with real 10-second windows). The planner is keyword rules, not a language model |
| Payment provider: PayPal Sandbox (`apps/second_chance/providers/paypal_sandbox.py`) | **Real code, optional, off by default; proven against a stand-in only** | The adapter calls PayPal's Orders v2 and Payments v2 (authorize, capture, void, refund) and refuses any host except the sandbox. Its tests run against `tests/unit/fake_paypal.py`, a stand-in written from PayPal's published OpenAPI files; that is our reading of PayPal, not PayPal. It is checked against the real sandbox only by `scripts/paypal_sandbox_check.py`, run by a person with sandbox credentials. A buyer must approve each order at PayPal first. The hosted Staged Pay uses the simulation unless the host sets `SC_PROVIDER=paypal_sandbox` and the credentials. Test money only |
| MCP server `bones-verifier` | Real | five read-only tools; no approval, apply or undo tool; Kiro loading it in the IDE has not been checked yet |
| Kiro hooks | Real files and scripts | hooks 3 and 4 seen firing in the IDE; hooks 1, 2, 5, 6 not yet seen (`docs/KIRO_HOOKS.md`) |
| Project page `docs/site/` | Real page, **simulated demos** | three clearly labelled simulations in the browser; it reads `scorecard.json` and `mutants.json` |
| ORBIT app (`apps/orbit/`) | Real | the real engine behind real HTTP routes and a plain-JavaScript page; tested through the routes and in a real headless Chrome (all 66 attacks, run, undo). The planner is keyword rules, not a language model. Local mode (your own folders) is **not built** |
| Hosted Staged Pay | Container image builds and runs (checked locally: a real 10-second window, one capture, parity, receipts verified by the standalone script); **not deployed yet** (host not chosen) | no real money, no credentials; the provider is simulated |
| Hosted ORBIT | Container image builds and runs (checked locally, Python 3.11, non-root, restart recovery checked); **not deployed yet** (host not chosen) | real engine on a per-session generated folder with caps; never touches host files; `/api/info` reports what the host's kernel supports |
| Voice input, screen reading | Not built | not planned |
| Desktop installer | Not built | web app and a hosted sandbox only |
| Chaos panel and replay (both apps) | Real | a bounded run of the real randomized trials in temporary folders on the hosting machine (ORBIT: the engine; Staged Pay: the runtime's commit check and random payment lives on the SIMULATED provider); capped trials, checks and time; failures listed with a key, never hidden |
| Hosted scorecard page (both apps) | Real data, shown as written | reads `docs/scorecard.json`, `docs/mutants.json` and section 10 of the contract; adds no number; a missing file is an error |
| Numbers in docs and UI | Real runs only | each with its command, seed and commit |

## Disclosures
- **Earlier prototype.** A prototype written outside Kiro lives in `_reference/` (git-ignored, not shipped). It was used as design reference only; no code was copied from it, and none of its numbers appear in this repository's documents.
- **First drafts of the specs, steering and hook scripts** in `.kiro/` were written with an AI assistant outside Kiro before this build. What Kiro changed in them is recorded in `docs/BUILD_LOG.md` (for example the hook matchers, the invalid `askAgent` action type and the stale property baseline fixed in T17).
