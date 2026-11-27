# What is real and what is simulated (update from real runs before submitting)
| Part | Status | Notes |
|---|---|---|
| File actions, journal, vault, undo, crash recovery, conflict handling | Real | Seed tests: see `_reference/poc_results.json`, `_reference/contract_results.json`; rerun and replace with `docs/scorecard.json` |
| Dry-run simulator | Real | parity tested against the real executor |
| Signed policy | Real (tamper-evident, not tamper-proof) | key stored on the same machine |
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
