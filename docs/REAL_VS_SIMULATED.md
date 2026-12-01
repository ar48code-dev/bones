# What is real and what is simulated (update from real runs before submitting)
> Nothing in this repo has been built or measured yet. Any numbers that appear below or in `docs/CONTRACT.md` are **earlier prototype results, not evidence for this repo**, until `docs/scorecard.json` (from `make fuzz`, with seed and commit) replaces them. The "Real" column describes what will be real once built, not what exists today.

| Part | Status | Notes |
|---|---|---|
| File actions, journal, vault, undo, crash recovery, conflict handling | Real when built (not built yet) | Earlier prototype results only (not evidence for this repo; its result files are not in the repo). Replace with `docs/scorecard.json` |
| Dry-run simulator | Real when built (not built yet) | parity to be tested against the real executor; earlier prototype claimed parity, not evidence for this repo |
| Signed policy and receipts | Real when built (Ed25519; tamper-evident, not tamper-proof) | key stored on the same machine |
| Journal hash chain | Real when built | Detects modified, reordered, removed and truncated records (head anchor `journal.head`). **Not detected:** someone who rewrites both files and recomputes every hash; one forged record appended while the journal is one record ahead of its anchor. Tamper-evident, not tamper-proof. |
| Second Chance app, STAGED_COMMIT control, payment provider | **Cut (not built, not claimed)** | owner decision 2026-11-30 |
| Exhaustive crash-point tests (T7b) | Built only if time remains | when built, labelled "against our disk model, not real hardware" |
| Hosted ORBIT | Real engine on a per-session sandbox folder | never touches host files |
| Planner: RuleBasedOrganizer | Real, deterministic | no AI model involved |
| Planner: language model | [fill in: none / which model / optional] | the runtime enforces every rule for any planner |
| Evil planner | Real fake adversary | a scripted malicious planner used to test the rules |
| Payment provider: SimulatedProvider | **Simulated** | modeled on authorize/capture/void; windows compressed; no money moves |
| Payment provider: PayPal sandbox | [fill in: built / not built] | sandbox only, off by default |
| Voice input | [fill in: built / not built] | |
| Screen reading | Not built | |
| Desktop installer | Not built (local web app + hosted sandbox) | |
| Numbers on the scorecard | Real runs only | with date, seed, commit |
