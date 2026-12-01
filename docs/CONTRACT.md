# ORBIT contract: the Action Algebra and what "restored" means

> **All numbers and ✅ marks in this document are earlier-prototype results, not evidence for this repository.** They came from a prototype written outside Kiro (now `_reference/`, git-ignored). The result files they cite (`poc_results.json`, `contract_results.json`) are not in this repo. They will be replaced by numbers from real runs here (`make fuzz` -> `docs/scorecard.json`, with command, seed and commit) before submission. The prototype also had a scope-check bug its tests missed: `docs/KNOWN_SEED_ISSUES.md`.

Legend: ✅ passed in the earlier prototype (not yet re-proven in this repo) · 🟡 designed, not yet built or tested · ⛔ not representable (the closed schema cannot express it)
Earlier-prototype setup: random file trees; one local filesystem; Linux.

Two separate axes describe every action (spec R16): the **control** (JOURNAL_UNDO, STAGED_COMMIT, HARD_GATE) drives behavior and is the primary field; the **risk badge** (FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE, NO_UNDO) is what the UI shows the user.

## 1. State and what "restored" means
ORBIT compares file-system states at three levels. Each level includes the one before.
| Level | What must be identical | Status |
|---|---|---|
| E1 | Same set of paths; same kind (file, folder, symlink); same bytes; same symlink targets | ✅ |
| E2 | E1 + permission bits | ✅ |
| E3 | E2 + modification times (nanoseconds) of files and folders, including the scope root | ✅ |
| Not promised | Owner/group, ACLs, extended attributes, access time, change time (ctime), creation time, inode numbers, hard-link identity | n/a |

- ctime cannot be set from user space, so "byte-identical disk image" is **never** claimed. The claim is E3.
- Moving or creating anything changes the parent folder's modification time. Without recording and restoring it, E3 held in only **10 of 400** undos; with it, **400 of 400**. Restoring folder times is therefore part of the contract.
- The guarantee holds when nothing outside ORBIT changed the affected objects between the plan and the undo. If something did, see section 6: detect, refuse, preserve.

## 2. The closed Action Algebra
The plan is JSON validated against `action_schema.json` (✅: valid plan accepted; 6 of 6 invalid or unknown plans rejected, including `shell`, extra fields, wrong modes, empty plans). The model can only emit these. Anything else is ⛔.
| Action | Parameters | Preconditions | Effect | Inverse | Control | Risk badge | Status |
|---|---|---|---|---|---|---|---|
| `move` (also covers rename: same parent) | src, dst | src exists; dst absent; parent(dst) is a folder; dst not inside src; both inside scope | rename | rename back, only if the moved object is unchanged | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `mkdir` | path | path absent; parent is a folder | create folder | remove it, only if empty | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `trash` | path | exists; not the scope root | copy into the runtime's own vault, then remove the original | restore from vault, only if the path is free | JOURNAL_UNDO | FULLY_REVERSIBLE while the vault is intact | ✅ |
| `copy` (files) | src, dst | src is a regular file; dst absent; parent is a folder | copy with metadata | delete the copy, only if unchanged | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `chmod` | path, mode ∈ {0600, 0644, 0755} | regular file | set mode (old mode saved before) | restore old mode | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `copy` (folders), `restore_from_trash` (user invoked) | | | | | JOURNAL_UNDO | FULLY_REVERSIBLE | 🟡 |
| `authorize_payment` (Second Chance) | payee, amount, currency, hold window | within signed policy limits and allow-list | authorize, hold, then capture | void before capture; after capture only a separate `refund` (compensating, never called undo) | STAGED_COMMIT | PARTIALLY_REVERSIBLE while pending, NO_UNDO after capture | 🟡 |
| permanent delete, network write, arbitrary shell, GUI clicking | | | | | HARD_GATE | not expressible | ⛔ not in the schema |

Plan risk badge = the worst badge among its actions. A NO_UNDO or PARTIALLY_REVERSIBLE action is labelled in the plan view.

**Out of scope for v1 (cut; not in the schema, so they are ⛔ for now):** `change_setting`, `launch_app`, `install_package`. They were in the earlier design as PARTIALLY_REVERSIBLE or NO_UNDO actions; they are removed because they cannot be restored to E3 and `install_package` needs network access.

## 3. Plan validation (before anything is shown as approvable)
1. Schema validation (closed set, no extra fields, max actions).
2. Scope: every path must resolve (including through symlinks) inside the approved roots. ✅ 300 of 300 of the *tested* escape patterns were blocked (`..`, absolute paths, symlinks to outside). **Correction:** the tests did not include a sibling folder sharing the scope's name prefix (`../tree2`), which the seed accepted; see `docs/KNOWN_SEED_ISSUES.md`.
3. Protected paths (home dotfiles, system folders, the vault, the journal): 🟡.
4. Dry run on the simulator (section 4). Collisions between steps are caught here.
5. Vault capacity: the bytes a plan would move into the vault must fit: 🟡.
6. Size thresholds: more than N actions needs a grouped view; more than M needs extra confirmation: 🟡.

## 4. Dry-run simulator and parity
`simulate(state, action)` predicts the state of a plan without touching the disk.
- ✅ Across 1,854 random steps, the simulator and the real executor agreed on accept or reject **1,854 / 1,854** times and on the resulting state (E2) **1,854 / 1,854** times.
- Limits: tested on one local filesystem, three permission values, no hard links. Folder creation mode depends on the process umask, which the simulator takes as input.

## 5. Journal, execution order and crash recovery
Order for every action: (1) validate; (2) write the **intent** entry including everything needed to reverse it (old mode, vault location, hashes of what is being touched, modification times of folders that will change); (3) perform the change; (4) record the resulting hash; (5) mark **done**.
- A crash between (2) and (5) leaves one unfinished entry. On restart: if the change really took effect, finish the entry; otherwise discard it. Then offer undo or resume.
- ✅ 400 of 400 random plans interrupted at a random step (before or after the change) were recovered and undone back to E3.
- Found by test: recording the old permission *after* the change made recovery impossible for a no-op change. Inverse information must be written first.
- 🟡 Needed beyond the proof: on-disk journal with fsync, hash chain (each entry includes the previous hash), crash while a vault copy is half-written (remove the orphan copy).

## 6. Undo and conflicts
- Undo walks the journal backwards. Before reversing a step it checks that the object still matches what ORBIT left (hash of the file or folder tree).
- ✅ If someone edited a moved file after the plan, undo refused and preserved the edit in **326 of 326** cases. (My first run showed misses because the test edited a symlink's target instead of the file; I fixed the test, not the engine.)
- Policy: stop at the first conflict, report which step and why, and keep every user change. A "skip conflicting steps and continue" mode is 🟡 and must say clearly what remains unrestored.
- ✅ A second undo changes nothing (200 of 200).
- ✅ A plan is atomic: if step *k* fails, the earlier steps are undone and the state returns to E3 (200 of 200).
- After undo, ORBIT re-reads the state and reports per-step results. It never says "restored" unless verification passed.

## 7. Receipt
After a plan: plan id, intent text, each action with before/after hashes, timestamps, results, previous receipt hash, own hash. This is **tamper-evident, not tamper-proof**: a key stored on the same machine cannot prove anything against the machine's own user. 🟡

## 8. Model interface
- The model outputs a plan in the schema, nothing else. Unknown fields or actions are rejected before execution. Constrained decoding can enforce the schema while generating, and validation still runs afterwards.
- By default the model sees names, types, sizes and dates, not file contents. Reading contents needs explicit consent.
- The safety guarantees (sections 1 to 6) must hold with **any** model, including a wrong or malicious one.

## 9. Acceptance criteria for the Kiro spec (EARS)
1. WHEN a plan is submitted THEN the system SHALL reject any action outside the closed schema before reading or changing state.
2. WHEN any path resolves outside the approved scope THEN the system SHALL reject the whole plan and change nothing.
3. WHEN a plan is previewed THEN the system SHALL predict the resulting state without touching the disk, AND after execution the real state SHALL equal the prediction at E2.
4. IF a precondition fails during execution THEN the system SHALL undo the steps already executed in that plan and report the failing step.
5. WHEN an action is about to change state THEN the system SHALL durably record intent and reversal information first.
6. IF the application stops during a plan THEN on restart the system SHALL decide whether the last step took effect and make the journal consistent before accepting new plans.
7. WHEN undo is requested AND current state matches what the plan left THEN the system SHALL restore E3 and verify it.
8. IF an object changed since the plan THEN the system SHALL refuse to undo that step, preserve the change and report it.
9. WHEN undo finishes THEN the system SHALL report per-step results and SHALL NOT claim full restoration unless verification passed.
10. The system SHALL NOT execute free-form commands, network writes or permanent deletion.
11. WHEN a plan has more than N actions THEN the view SHALL show grouped counts by action and risk and require extra confirmation above M.
12. IF the vault lacks capacity THEN the system SHALL reject the plan.
13. Journal entries SHALL be hash-chained and verification SHALL detect any modification.
14. Undo SHALL be idempotent.
Each criterion becomes a property-based test (random trees, random plans, injected crashes and external edits). Criteria 1 to 9 and 14 are covered by the proof-of-concept tests; 10 by the schema; 11 to 13 are 🟡.

## 10. Outside the guarantee (write these in the submission)
Concurrent changes by other programs during a plan; another user or process writing into the folder; cross-filesystem moves; case-insensitive or normalizing filesystems (macOS, Windows); hard links, extended attributes, ACLs, ownership; very large files and vault space; removable media; sandboxed packages that cannot reach the files. Voice, screen capture and desktop packaging are not part of this contract and were not tested.

**Journal truncation (added 2026-11-30).** The journal is hash-chained, and a head anchor (`journal.head`: entry count and head hash, rewritten after every append) makes `verify_journal` detect a modified, reordered, removed or truncated record (updated 2026-11-30: a bare chain cannot detect removal of the last entries; the anchor can). Outside the guarantee: anyone who can write BOTH files can rewrite the whole history and recompute every hash and the anchor; a crash between a record and its anchor leaves one record unanchored, and a forged record appended in that state passes as `unanchored=1`. The journal is tamper-evident against accidental damage and naive edits, not tamper-proof against the machine's own user.

**Not built (2026-11-30).** Second Chance and the STAGED_COMMIT control (R15) are cut: the control exists in the vocabulary, nothing implements it. The exhaustive crash-point tests (R24, task T7b) are built only if time remains; the README says which.
