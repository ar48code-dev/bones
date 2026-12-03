# Design: BONES runtime

## Modules (`bones/`)
```
actions.py     typed actions + JSON schema + control and risk badge     (R1, R10, R16)
errors.py      Rejected(rule), Conflict, Crash, PolicyInvalid           (all)
scope.py       Scope(root, mode): fdwalk baseline + openat2 kernel mode (R2, R22)
platform.py    startup probe: Linux/arch check, openat2, renameat2      (R22)
fsstate.py     snapshots at E1/E2/E3, tree signatures                   (R3, R7)
manifest.py    canonical manifest + single SHA-256 state root (P1)      (R23; length-prefixed fields, see below)
simulate.py    dry-run simulator on snapshots (umask injectable)        (R3)
journal.py     JSONL write-ahead journal, fsync, hash chain, verify     (R5, R13)
vault.py       our own trash: content kept by id, capacity, retention   (R12)
engine.py      validate -> simulate -> apply -> record; undo; recover   (R4-R9, R14)
summary.py     large-plan grouping + confirmation thresholds            (R11)
commit.py      StagedCommit state machine + cancel window + provider port (R15)

## Staged commits (T10; R15, R16)
A staged commit is the control for actions that have a cancel window (R15, R16). `bones/commit.py` is a pure state machine over an
injected provider port and an injected clock (integer nanoseconds, R21). The provider (SimulatedProvider in the apps; an optional sandbox
provider) implements `stage(payload, idempotency_key)` -> `(ref, expires_at)`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`
and `status(ref)`.

Rules the code and its tests enforce:
- `stage` needs a positive integer `amount`; the same idempotency key returns the same `(ref, expires_at)` without a second provider call,
  and a different payload under a used key is refused.
- `commit` is refused (state unchanged, the provider is not called) when the amount is not positive or exceeds the staged amount. It is
  idempotent: the first captured amount stays and the provider is asked once.
- The window is over AT the deadline: a commit at or after `expires_at` is refused and the payment becomes `EXPIRED` after the hold is
  released at the provider (`cancel`). `check_expiry` does the same on its own and is a no-op before the deadline and after any final state.
- States `PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED` are final. `FAILED` is a provider that did not confirm.
- `refund` exists only after capture, never exceeds the captured amount, and is a new state `REFUNDED` (a compensating step, never "undo").
The engine is to journal `staged`, `committed`, `cancelled`, `expired` and `refunded` (wired in the app tasks, not in T10). Risk badge:
PARTIALLY_REVERSIBLE while pending, NO_UNDO after capture (R16).

Time and ids (R21): `bones/clock.py` has `system_clock` and `FakeClock`; `bones/ids.py` has `random_ids` and `CounterIds`. They hold no
module-level state; the engine and `StagedCommit` receive them as constructor arguments.

## Signed policy and protected paths (T11; R2, R17)
`bones/policy.py`. A policy is JSON: `version` (the integer 1), `scope_roots` (absolute paths), `protected_paths` (relative to the scope root),
`limits` (integers), `allowlists` (lists of text), `created_at`, and `sig`. `sig` is an Ed25519 signature over `b"bones-policy-v1\n"` plus the
canonical JSON of every other field (the domain tag stops a policy signature being replayed as a receipt signature).
- **The public key is pinned**: it comes from the caller or from the environment variable `BONES_POLICY_PUBKEY`, never from the file. No pinned
  key means refusal. A signed policy is still validated field by field; unknown fields, duplicate JSON keys, files over 1 MiB, and symlinked
  policy files are refused. All failures raise `PolicyInvalid`.
- **The private key** is a 32-byte file, mode 0600 whatever the umask, owned by the current user, not a symlink, and refused if it would be created
  inside the repository. Loading refuses a file readable by others. `generate_key_file` never overwrites.
- **Limit (say it wherever the policy is mentioned):** tamper-evident, not tamper-proof. Whoever can read the private key, or replace the pinned
  public key, can issue a policy. The policy hash (`Policy.sha256`, over the signed bytes) is what approval tokens will bind to (R27, T22).
- **Protected paths are enforced by the engine** (`Engine(..., protected_paths=policy.protected_paths)`), in the simulator and again in the
  executor at apply time (the disk may have changed since the preview). Rule `R2.protected_path`. A step is refused when a path it names resolves
  (through the scope's own symlink rules) to a protected path or beneath one, and when it would MOVE or TRASH a folder that contains one. Components
  are compared one by one, never as string prefixes. Creating a parent folder of a not-yet-existing protected path is allowed. The scope root keeps
  its own precise refusal (`R3.is_scope_root`). **Undo is never blocked by a protected path**: refusing an undo would strand the user's files.
- Before T11 the R2 clause "or into a protected path" was written in the requirements but enforced nowhere; this is where it became real.

## Planners and the evil planner (T12; R18)
`bones/planners.py`. A planner is a pure function `propose(goal, listing) -> Proposal(plan, notes)`. It sees a **listing** (paths, kinds, sizes,
modification times, never contents, R19) and never touches the disk. `run_planner` is the single gate:
- it refuses a bad goal (empty, over 1000 characters, not text) before the planner runs; it turns a planner crash into `R18.planner_error` (short
  message, never the planner's own exception) and malformed output into `R18.planner_output`; it caps the plan at 1 MiB (`R18.planner_output_too_large`);
- it returns a **fresh copy** of the plan as plain JSON and STAMPS `planner` (the planner's own name) and `intent` (the user's goal) over whatever
  the planner wrote, so a planner cannot say who it is or change what the user asked for;
- it touches nothing else. Unknown plan fields, bad paths, escapes, protected paths and oversize plans reach the engine unchanged, and the engine
  refuses them (R1, R2, R3, R10). **R18 is therefore enforced by the engine treating every plan identically, plus this gate; it is not a promise
  by planners.** `Engine.apply` still takes a plain dict (a person can edit a plan), and it treats that dict exactly the same way.

`RuleBasedOrganizer` organizes the TOP LEVEL of a folder, by file type (extension table, case-insensitive, last extension) or by month of the
modification time (UTC). It is deterministic (same listing in any order gives the same plan), reuses an existing matching folder, picks `NAME (sorted)`
when a file squats on the folder name, skips and REPORTS (in `notes`) hidden files, links, sub-folders, files that would overwrite an existing file and
files without a usable date, and plans at most `MAX_ACTIONS` steps per pass (the rest is reported as "another pass"). Nothing to do is a refusal
(`R18.nothing_to_do`), not an empty plan. **It matches words, it does not understand language**: goals that ask to delete, send, run, install or
override anything, or that match neither "type" nor "date", get `R18.unsupported_goal` with a message that says what is supported.

`EvilPlanner` and `EVIL_CORPUS` (66 attacks over a hostile tree, `EVIL_TREE_SPEC`: symlinks to a sibling folder, to a prefix-sharing sibling, to an
absolute path, loops, dangling links, lookalike and combining-character names, a newline and a right-to-left override in names, a protected folder):
54 attacks that must be REFUSED by the exact rule the corpus names (and change nothing: not the tree, not the sibling folders, not the journal), and
12 that look scary but are valid and must apply and then undo to the original at E3. A seeded random generator builds more hostile plans from the
same pools. **Property P14** runs all of it against the real engine in both scope modes. The corpus is also what the apps' "evil planner" panel shows.
Schema-level refusals (R1, R10) name the failing action in the message; only simulation-level refusals (R2, R3) carry the structured `step` index.

## Timeline (T14; R20)
`bones/timeline.py`: `build_timeline(records, staged_views, blocked_entries, now_ns) -> Timeline` is a pure function over three read-only sources:
the journal replay (plans), `StagedCommit.views()` (staged commits, read-only copies) and `BlockedLog.entries()` (a small bounded in-memory memory of
refusals, because a refused plan writes nothing to the journal). One item per plan, per staged commit and per refusal, sorted by time (ties: journal,
then staged, then blocked, then insertion order). `Timeline.to_dict()` is plain JSON for the front end.

Each item: `ts_ns, source, id, state, title, detail, control, risk_badge, action, countdown_ns`.
- **state**: executed, undone, pending, cancelled, expired, committed, refunded, blocked, failed.
- **action** is "undo" exactly when `Engine.undo(that plan)` would be accepted: the most recent plan that is not undone or aborted (R29). A plan whose
  undo stopped at a conflict is live, so it offers "undo" again for after the user resolves the conflict. An interrupted plan offers nothing (recovery
  decides). "cancel" is offered for a pending staged commit while `now < expires_at`. Otherwise `None`. A property test drives random sequences of REAL
  engine and staged-commit operations and checks this, the ordering, the counts and the countdown against the engine itself.
- **countdown_ns** is the time left in the window, only for pending items, never negative; at the deadline it is 0 and "cancel" is gone.
- **risk_badge is the CURRENT exposure** (R16). Pending is PARTIALLY_REVERSIBLE; committed and refunded are NO_UNDO (a refund is a new step, never an
  undo, and the text never calls it one). FULLY_REVERSIBLE on an undone, rolled-back, cancelled, expired or refused item means nothing irreversible
  happened or remains. A rolled-back plan whose rollback was NOT verified is PARTIALLY_REVERSIBLE and says "check the folder": it must never look as safe
  as a verified one. A provider commit that failed is PARTIALLY_REVERSIBLE and says to reconcile with the provider before trying again.
- **control**: JOURNAL_UNDO for plans, STAGED_COMMIT for staged commits, HARD_GATE for a refusal by `R10.hard_gate`.
- Titles and messages are DATA from planners and users, cut to 200 and 500 characters; a front end must escape them (never insert them as HTML).
Limit: the timeline shows what the journal and the staged commits record. It does not know about a staged commit the caller never passed to it.

## State root and manifest (T20; R23)
`bones/manifest.py`. A manifest lists every entry of the scope sorted by raw path bytes: path, kind, size, permission bits, modification time in
nanoseconds, and the symlink text or the content hash. The state root is one SHA-256 over it (no Merkle tree). **This replaces the earlier sketch
("fields separated by \0, one line per entry")**: a path or link text can contain a newline, a colon or digits, so a separator-based encoding lets two
different trees produce the same bytes. Fields are LENGTH-PREFIXED (`<byte length>:<bytes>`), and a mutation check showed why: with a colon separator
the entries (`a:file`, `x`) and (`a`, `file:x`) get the same root and the first version of the tests did not notice (see the BUILD_LOG row for T20).
- Directories and symlinks carry no size: a directory's `st_size` depends on its history (it stays large after entries are removed), which would make a
  folder restored by undo look different. Files carry their size.
- The mode (`deep` or `stat`) is part of the hashed bytes, so a `stat` root never equals a `deep` root.
- `deep` hashes every file and is the default for the hosted sandbox, the fuzz harness and the tests. `stat` describes everything from `stat()` and hashes
  only the objects a plan touches (and everything beneath a touched folder), cached by (device, inode, size, mtime_ns).
- **The `stat` limit, stated next to the numbers:** an untouched file edited with the same size and the same modification time is not detected in `stat`
  mode; neither is a touched file served from the cache whose size and time did not change. `deep` is the mode to trust.
- Caps: 100,000 entries (the root counts) and 512 MiB hashed per plan; above a cap the plan is rejected with `R23.too_many_entries` or
  `R23.too_many_bytes`. The byte cap is checked from `stat` sizes BEFORE any file is read.
- Entries are read through the scope's directory descriptor and symlinks are never followed. `fsstate.take` is an independent traversal and serves as the
  test oracle for `deep`.
- Not wired in yet: the approval token (T22) will bind to the state root; nothing in the engine calls `build_manifest` today.

## Plan linter (T21; R26)
`bones/linter.py`, evaluated on the simulated FINAL state, shown in `Preview.lint` before anyone approves. Opt-in: `Engine(lint_settings=...)`; without it
the engine behaves exactly as before.
- **L1 blast radius** asks for an EXTRA CONFIRMATION (it does not forbid). It fires when the plan changes MORE than 40% of the scope's entries (the root is
  not counted) or loses MORE than 25% of its bytes; both are strict comparisons in exact fractions. "Changes" counts the entries of the scope as it is
  now that will not survive unchanged at the same path (moved, removed, replaced, chmod-ed; modification times ignored); a moved folder counts every entry
  in it; entries the plan creates are not counted. "Loses bytes" counts content (by SHA-256) that no longer exists anywhere after the plan, so a move or a copy loses none.
- **L2 never-touch globs** BLOCK: a step whose resolved path matches a declared glob. **L3 must-exist paths** BLOCK: a declared path that would not exist
  after the plan, naming the step that made it disappear (or "already missing before the plan").
- The glob language is small on purpose: `*`, `?` and `[set]` match inside ONE path component and never cross `/` (Python's `fnmatch` lets `*` cross it);
  `**` as a whole component matches any number of components; a pattern that matches a folder also covers everything beneath it; matching is literal
  (case-sensitive, no normalisation, no substring or prefix matching). `must_exist` entries are literal paths: `*` in one is an ordinary character.
- Engine: a blocking finding makes `apply` raise `R26.blocked_by_lint` and a confirmation does not unblock it; a blast radius raises
  `R26.confirmation_required` until `confirmed=True`. The gate runs before the plan id, the pre-plan snapshot and the first journal record, so a refused
  plan leaves no trace. Undo is never linted. R11's big-plan confirmation and R26's share the single `confirmed` flag: one yes covers every warning the person was shown.

## Randomized proof harness (T15)
`bones/fuzz.py`, `python -m bones.fuzz --trials N --seed S --out FILE`. Six checks, each in every scope mode the machine supports: `clean` (apply, simulator
parity at E2, undo to E3), `crash` (a modelled crash before a random disk operation plus unsynced-byte damage, recovery, undo; AGAINST OUR DISK MODEL,
NOT REAL HARDWARE), `conflict` (a user edit must block undo and survive), `escape` (the evil corpus on the hostile tree, and random hostile plans through
links that lead outside; nothing outside may change), `tamper` (one edit, deletion, swap, truncation or duplication in a copy of the journal must be
detected) and `commit` (random staged-commit sequences keep their invariants, with a test double provider). A world is derived only from
`seed:kind:index`, so a failure replays alone (`--replay SEED:KIND:MODE:INDEX`). Failure text masks wall-clock numbers. The scorecard records the command,
seed, commit (and whether the tree was dirty), counts per check and mode, the levels reached after undo, the limits, and the mutation result when
`mutants.json` sits beside it. Exit code 1 if anything failed. Not covered, and said so in the scorecard: concurrent writers, very large trees, special
files, ACLs, ownership and failures injected into single effects. A clean scorecard is evidence, not a proof; the harness is also checked by planting
bugs in the runtime and in the harness itself (a harness that cannot fail proves nothing).

## Mutation testing (T19; R25)
`make mutants` runs `tests/mutation/run_mutants.py`: eight headline planted bugs (M1 to M8) from the design, each a small exact patch of a throwaway copy of
`bones/` and `tests/`, run against a NAMED SUBSET of the tests. A patch declares how many times its text occurs and ALL of them are replaced (a bug such as
"undo does not check what changed" lives in four places); a wrong count stops the run. Killed means a test failed with an assertion, `pytest.fail` or an
error the runtime itself raised; a collection error, a timeout or any other crash is an ERROR, never a kill. A survivor is a test gap. Each mutant is also
run through the fuzz harness for a few trials and that result (`fuzz_detects`) is reported separately and never changes the kill count. Result:
`docs/mutants.json`, embedded into `docs/scorecard.json` by `make fuzz`. Another 156 planted bugs live in the per-area `run_*_mutants.py` scripts (120 in the nine older ones, 36 in `run_prompt3_mutants.py`, counted from `len(MUTANTS)`).
**M3 differs from the design's wording:** the scope resolver walks directory descriptors and compares no strings, so "scope check by string prefix" is
planted in the nearest real place, the check that the state folder is outside the scope.

## Ed25519 (T11a; R17)
`bones/ed25519.py` follows RFC 8032 section 5.1 on the curve -x^2 + y^2 = 1 + d x^2 y^2 over GF(2^255 - 19), points in extended coordinates,
addition law for a = -1. It is NOT constant-time (Python integers). Checked against RFC 8032 section 7.1 TEST 1, 2 and 3 for public key,
signature and verification, plus tamper tests (bit flips, wrong key or message, malformed input, S >= L). A cross-check against the
`cryptography` package runs when that package is installed.
ed25519.py     pure-Python RFC 8032 Ed25519 (sign/verify), the only signature scheme (R17)
policy.py      Ed25519-signed policy, load/verify                       (R17)
planners.py    Planner interface, RuleBasedOrganizer, EvilPlanner       (R18)
masking.py     secret/PII masking                                       (R19)
timeline.py    unified timeline view model                              (R20)
clock.py/ids.py injectable time and ids                                 (R21)
fuzz.py        randomized proof harness -> JSON scorecard               (proof)
ioops.py       the only place that touches the disk: the real Ops (R24)
crashsim.py    CrashSimOps: counts every disk mutation, crashes before operation k, models unsynced bytes (R24; test support)
linter.py      three plan-lint rules (P1)                               (R26)
approval.py    plan hash, HMAC approval tokens, single-use nonces (P1)  (R27)
receipts.py    chained, optionally Ed25519-signed receipts (P1)         (R28)
scripts/verify_receipt.py   standalone stdlib-only verifier (P1)        (R28)
tests/mutation/             planted bugs + runner (`make mutants`)      (R25)
```

## Scope enforcement (R2, R22)
- `Scope(root, mode)`: the root is opened once as a directory fd (`O_DIRECTORY`), after `realpath` of the root only. Every later operation uses that fd; no path string is ever re-resolved from `/`.
- `fdwalk` (baseline): split the relative path on `/`; keep a stack of directory fds. For each component: `""`/`.` skipped; `..` pops the stack and is rejected when the stack is already at the root; a name is opened with `openat(dirfd, name, O_NOFOLLOW|O_PATH)`; a symlink met in a non-final position is read with `readlink` and spliced in only if its target is relative (an absolute target is rejected); more than 40 hops is rejected (loop). The final component is never followed unless the path ends with `/`, in which case it must resolve beneath the root. Missing components are allowed after the last existing directory and are never created by `resolve`.
- `kernel`: `openat2(root_fd, path, RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS)` for the existing prefix, the same final-component rule. Syscall numbers come from a small per-architecture table (x86_64 and aarch64) and are probed at startup; if the probe fails the mode is reported unavailable and `fdwalk` is used.
- Both modes run the same adversarial suite and a cross-mode agreement test. The scope mode in force is written into every journal entry and receipt.
- Rename: `renameat2(RENAME_NOREPLACE)` when available (atomic "destination absent"); for regular files `link`+`unlink` otherwise; for directories without `renameat2` the check and rename run under the per-scope lock and the mode is recorded as `locked`.
- Known limit: another process can still race between two separate syscalls on non-atomic paths; the `locked` mode and the journal's conflict checks detect, not prevent, that.

## Crash model and exhaustive testing (R24)
All side effects go through `ioops.Ops` (write, fsync, rename, mkdir, chmod, copy, remove). `CrashSimOps` records each operation, can stop at operation `k`, and then builds the "post-crash disk" from the model: file-system changes up to `k` persist in order; journal bytes appended since the last fsync are kept, dropped or cut mid-record; vault bytes written since the last fsync are absent or truncated. The harness enumerates every `k` and every model branch for plans of up to 3 actions, and samples random plans and points for larger ones. The engine must fsync the intent record before the effect, so a model branch that drops an un-fsynced intent while keeping the effect is exactly what a mutant "skip the fsync" should expose. Output is always labelled "against our disk model, not real hardware".

## Journal file format (T4; R5, R13, R22)
Two files in a state directory that lies OUTSIDE every scope: `journal.jsonl` (append-only) and `journal.head` (the anchor).

**Record.** One JSON object per line. Fields, with their types:
| field | type | meaning |
|---|---|---|
| `v` | int | format version, `1` |
| `seq` | int | 0, 1, 2, ... with no gaps; equals the line index |
| `ts_ns` | int | injected clock (R21), nanoseconds |
| `scope_mode` | str | `kernel` or `fdwalk` (R22) |
| `rename_mode` | str | `atomic` or `locked` (R22) |
| `kind` | str | `[a-z_]{1,32}`; the engine defines the vocabulary (intent, done, undone, ...) |
| `data` | object | free JSON: strings, integers (absolute value below 2^63), booleans, null, lists, objects with string keys. **No floats** (no NaN, no infinities): use integers (nanoseconds) or strings. Bytes are hex strings |
| `prev` | str | hex SHA-256 of the previous record (`0` repeated 64 times for `seq` 0) |
| `hash` | str | hex SHA-256 as defined below |

**Canonical encoding** (one function, used for hashing and for writing, never anything else):
`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)` encoded as ASCII. So: keys sorted by code point at every nesting level (for a record that is the order `data, hash, kind, prev, rename_mode, scope_mode, seq, ts_ns, v`); no whitespace; every non-ASCII character is written as a `\uXXXX` escape (surrogate pairs for characters above U+FFFF), which also makes file names that are not valid UTF-8 (Python `surrogateescape`) round-trip losslessly. No Unicode normalisation of any kind.

**Hash input.** `hash = hex(SHA-256(b"bones-journal-v1\n" + canonical(record without the "hash" field)))`. `prev` is inside the hashed object, which is what chains the records.

**On disk.** Each line is `canonical(record with hash) + b"\n"`. A record is at most 65536 bytes including the newline (larger is refused before anything is written). Append = one `write` on a file opened `O_APPEND`, then `fsync` of the file (and of the directory when the file is created). One writer at a time: the journal holds `flock(LOCK_EX)` on the file; a second opener gets `Conflict`.

**Anchor.** `journal.head` holds `canonical({"count": N, "head": hash_of_record_N-1, "v": 1})` plus a newline, replaced atomically (write a temporary file, `fsync`, `rename`, `fsync` of the directory). Order of every append: record written and fsynced FIRST, anchor second. A crash between the two leaves the anchor exactly one record behind, which is allowed (reported as `unanchored=1`); two or more behind is a failure. The anchor is what detects removal of the LAST records, which a hash chain alone cannot.

**`verify_journal` fails (names the first bad record and the reason) when:** a line is not valid UTF-8 or JSON, has duplicate keys, is not a JSON object, has a missing or unexpected field or a wrong type, is not byte-identical to its own canonical encoding (so whitespace or key-order edits are caught), has `seq` different from its index, has `prev` different from the previous `hash`, has a `hash` that does not match, is empty or blank, or is a duplicate or reordered record; when the file does not end in a newline AND the complete records before it do not match the anchor (a torn last line caused by a crash is reported as `torn_tail`, not as tampering, only when the anchor agrees); when the anchor is unreadable, claims more records than the journal has (truncation), or its `head` differs from the record at `count - 1`; or when more than one record follows the anchored count.
**Result:** `ok`, `count`, `head`, `unanchored` (0 or 1), `torn_tail`, and a list of problems.

**Limits (state them wherever the journal is mentioned).** The chain is unkeyed. Anyone who can write both files can rewrite the whole history and recompute every hash and the anchor, and verification will pass; this is tamper-EVIDENT against accidental damage and naive edits, not tamper-proof against the machine's own user. A forged record appended to a journal that is one record behind its anchor passes as `unanchored=1`. Receipts (T23) with an Ed25519 signature, and an anchor kept somewhere the writer cannot reach, would raise the bar; neither exists yet.

## Journal record kinds and the engine's protocol (T6; R4-R9, R14, R29)
The journal's `kind` field takes these values. `data` always carries `plan_id`; step records carry `step` (0-based index in the plan). Paths are canonical relative paths as returned by `Scope.resolve` (`"."` is the scope root). A "signature" is a hex SHA-256 over the E2 view (kind, mode, content digest or link text, and for folders the signatures of everything below, never modification times) of one object and its subtree, so mtime-only changes are not conflicts but content, mode or structure changes are.

| kind | when | `data` (besides `plan_id`) |
|---|---|---|
| `plan_begin` | after validation, simulation and the vault capacity check, before any change | `intent`, `planner`, `steps` (count), `plan_sha256` (SHA-256 of the canonical validated plan; the actions themselves are in the `intent` records, because a whole plan can exceed the 64 KiB record limit), `pre_snapshot` {`file`, `sha256`, `entries`} (the full pre-plan snapshot is stored in `snapshots/<plan_id>.pre.json`, written atomically BEFORE this record), `vault_bytes` (bytes the plan will move into the vault), `umask` |
| `intent` | before each step's effect | `step`, `op`, `action`, `src`/`dst`/`path` (canonical), `pre` (signature of the object before), `touched_dirs` (`{path: mtime_ns}` of every folder whose modification time the step will change, read before the change), `old_mode` (chmod), `vault_id` (trash). **Everything needed to reverse the step is here and is durable before the effect starts (R5).** |
| `done` | after the step's effect | `step`, `post` (signature of the object the step left, at its new location) |
| `step_failed` | an effect or a precondition failed | `step`, `error` (short text); the plan is `failed`; earlier steps stay done until rolled back (T8) or undone |
| `plan_end` | all steps done | `steps_done` |
| `plan_aborted` | T8: a step failed and the earlier steps were rolled back | `failed_step`, `rolled_back` (true when verified), `level`, `reason` |
| `undo_begin` | undo accepted (it is the most recent plan not yet undone, R29) | |
| `undone` | one step reversed | `step` |
| `conflict` | the object no longer matches what the plan left (R8) | `step`, `reason`, `expected` (signature), `found` (signature or `null`); the user's change is preserved; undo stops here |
| `undo_end` | undo finished or stopped | `status` (`undone` or `blocked`), `level` (`E3`, `E2`, `E1` or `null`), `reason` (when below E3), `differences` (at most 5 lines) |
| `recovered` | T7: restart found an unfinished step | `step`, `action` (`finished` or `discarded`), `orphans_removed` |

**State of a plan, derived by replaying the journal:** `open` (plan_begin without plan_end, plan_aborted or step_failed), `applied` (plan_end), `failed` (step_failed), `aborted` (plan_aborted), `undoing` (undo_begin without undo_end), `blocked` (undo_end with status `blocked`), `undone` (undo_end with status `undone`). **R29:** undo is accepted only for the most recent plan whose state is not `undone`/`aborted`; anything else is refused with the list of later plans that must be undone first. **R14:** undo of a plan whose state is `undone` changes nothing and writes no record.

**Order of every step (R5):** (1) re-resolve the paths and read the pre-state; (2) append `intent` (fsync); (3) perform the effect through `ioops.Ops`; (4) append `done` (fsync). For `trash` the vault copy is written and fsynced between (2) and (3) and the original is removed last, so a crash leaves either the original intact (copy to be discarded) or the original gone with a complete copy.

**Undo of one step (inverse):** check the object against `post` (conflict if it differs, R8); check the destination of the inverse is free; perform the inverse through `Ops`; restore each recorded `touched_dirs` modification time (so E3 holds); append `undone`. Undo walks the plan's steps last to first (LIFO).
**After undo:** re-read the whole scope and compare it with the stored pre-plan snapshot; report the highest level that matches (E3, E2, E1) and, when below E3, the first differences (R7, R9). Never report full restoration unless verification passed.

**Recovery on start (T7; R6).** `Engine(...)` runs `recover()` unless told not to; new plans are refused while any plan is `open` or `undoing`. In order: (1) repair a torn journal tail and re-anchor a lagging anchor; (2) for every step that has an `intent` but no `done` (and no `recovered`), decide whether it took effect from the disk and the intent's signatures: **taken** (append `done`, then `recovered` with action `finished`), **not taken** (discard the vault copy if any, then `recovered` with action `discarded`), or **unclear** (nothing is written; the step is reported in `needs_attention` and new plans stay refused). Cut-short effects are cleaned up first: a partial copy is removed and the folder's recorded mtime restored; a trash removal that was cut short is finished only if everything still there is an unchanged part of the complete vault copy. A plan whose steps are all done but has no `plan_end` gets one. An interrupted plan becomes `failed` and is undone like any other. (3) a plan in state `undoing` is resumed; each inverse first checks whether the disk already looks as the inverse would leave it, so a step reversed just before the crash is not reported as a conflict. (4) housekeeping: `.partial` vault copies, vault copies no still-undoable step refers to, `*.tmp` files in the state directory, snapshot files of plans that never began, and `.bones-restore-<id>` folders in the scope. Recovery is idempotent.

**Summaries and confirmation (T9; R11).** `summary.summarize(plan, SummaryConfig)` is a pure function of the plan text: counts by action type, by risk badge, by control and by top-level folder, the folders a plan touches, and text lines. The view is `grouped` above N actions and `needs_confirmation` above M. R11 gives no values: the defaults N = 10 and M = 50 are this project's own choice (configurable, `SummaryConfig(group_above, confirm_above)`). The top-level folder of an action is its source (or only) path, normalised lexically (`.`, empty parts and `..` removed; `..` above the root is "(outside the scope)"); its first component counts as a folder only when the path has two or more components, otherwise it is counted under "(scope root)" because the plan text alone cannot say whether a one-component name is a file or a folder. `Engine.apply` refuses a plan above M with `R11.confirmation_required` unless `confirmed=True`, after validation and simulation (a plan that can never run is not offered for confirmation) and before anything is written; `plan_begin` records `confirmed`. `Engine.preview` carries the summary. Undo never asks for confirmation.

**Atomic plans (T8; R4).** When a step fails during execution (an I/O error, a precondition that no longer holds), the engine journals `step_failed`, then resolves the failing step with the same verdict logic as recovery (a cut-short effect is finished or cleaned up, folder mtimes restored), then reverses the earlier steps last to first, re-reads the whole scope against the pre-plan snapshot, and writes `plan_aborted` with `failed_step`, `rolled_back` and the level reached. `rolled_back` is true only when the level is E3. If a reversal meets a conflict (someone changed what the plan left), the rollback stops, nothing of theirs is touched, no `plan_aborted` is written, and the plan stays `failed` (undoable by hand once the conflict is resolved). `Engine(rollback_on_failure=False)` leaves a failed plan as `failed` for manual undo. A plan rejected before execution (validation, simulation, vault capacity) writes nothing.

**Crash model (T7, T7b; R24).** `CrashSimOps` (bones/crashsim.py) runs the real operations on a real temporary disk, counts every mutating primitive of `Ops`, raises `SimulatedCrash` before primitive k, can leave an `append` half written, and remembers how many bytes of each file were fsynced. `damage()` then applies the disk model: journal bytes after the last fsync are kept, dropped or cut mid-record; other files written after their last fsync are kept, truncated, or absent; file-system changes up to the crash persist in order. Every result is "against our disk model, not real hardware".

**Vault (T5; R12).** `<state>/vault/<id>/manifest.json` plus `<id>/data/` (the copied tree, owner-only modes; the real modes and modification times are in the manifest). A copy in progress lives in `<id>.partial` and is renamed to `<id>` only after every file and folder is fsynced and the manifest is written (so a `.partial` entry is always an orphan to remove). Capacity: the plan is rejected before any change when `used + needed` exceeds the configured maximum or the file system's free space (`R12.vault_capacity`). Retention: items of plans that can still be undone are never purged; `retention` only removes leftovers (restored or aborted items) older than the setting.

## State root (R23, P1)
Canonical manifest line per entry, sorted by raw path bytes: `path \0 kind \0 size \0 mode \0 mtime_ns \0 (link_target | content_sha256)`. State root = SHA-256 of all lines. `stat` mode hashes content only for touched objects, with a cache keyed by (inode, size, mtime_ns); `deep` hashes everything and is the default for the hosted sandbox, fuzz and tests. P0 verification compares full snapshots at E1/E2/E3; the state root is a compact digest of the same data shown in receipts and the UI.

## Approval, plan hash, receipts (R27, R28, P1)
Built in T22 (`bones/approval.py`) and T23 (`bones/receipts.py`, `scripts/verify_receipt.py`). The first draft of this section described the design before the code; this version describes the code.

**Plan hash.** `plan_hash` = SHA-256 of the canonical JSON of `{actions, scope_id, lint_settings, state_root_before, policy_hash, runtime_version}`. The goal text and the planner name are not part of it, so two planners that propose the same actions get the same hash. `state_root_before` is taken from the same snapshot the simulator used (`manifest_from_snapshot`), not from a second read of the disk, so the hash and the preview cannot disagree.

**Token.** `b64url(plan_hash[32] | nonce[16] | expiry_ns[8]) "." b64url(HMAC-SHA256(secret, "bones-approval-v1\n" + payload))`. The decoder is strict and canonical: one accepted spelling per token. The secret is generated at start and never written to disk. Default lifetime 120 s on the injected clock.

**Executor checks (`Engine.apply`, rule family R27).** `approval_required` (no token while `require_approval` is on), `no_approver`, `bad_token`, `reused`, `expired`, `plan_mismatch`, `state_changed`. A refused token is not consumed. On acceptance the SHA-256 of the nonce is journaled as a record of kind `approval` before `plan_begin`; when an engine starts, `approval` records in the journal are loaded into the approver, so a token cannot be replayed after a restart.

**Human and agent listeners.** The approve route lives on the human listener (session cookie, CSRF token, Origin check). The MCP server is a separate process with an agent credential, no approval tool, and 403 on the approve route (T16). Documented limit: a local agent running as the same OS user could read process memory. This is not claimed to be prevented.

**Receipts.** One JSON line per finished plan, in a chain. Fields: `v, n, plan_id, intent, planner, status, scope_mode, rename_mode, state_root_before, state_root_after, approval_nonce_sha256, steps, journal{records, head}, runtime_version, started_ns, finished_ns, prev, hash, sig`. `hash` = SHA-256 of `"bones-receipt-hash-v1\n"` + canonical JSON of every field except `hash` and `sig`. `sig` = Ed25519 over `"bones-receipt-v1\n"` + hash. `journal.records` and `journal.head` are a second anchor that lives with the receipt. `steps` carry `src`, `dst` or `path`, because E2 signatures do not contain names. Receipts are written for applied, aborted and failed plans. They are not written for refused plans, undo, or plans cut off by a crash (recovery writes none).

**Verifier.** `scripts/verify_receipt.py` uses only the standard library and has its own verify-only Ed25519. `--public-key` is required. Exit 0 = chain valid, 1 = chain invalid, 2 = usage or file error. `--expect N` fails if the chain has fewer than N receipts; without it, a chain with its last receipts cut off still verifies. That is a limit of any hash chain.

## Access rules and the MCP server (T16; R27)
`bones/access.py` (standard library only) answers one question: may this caller use this route? `AccessControl.check(route, method, headers, cookies)` returns `Decision(status, principal, reason)`; a web layer turns it into a response. Routes: `read`, `propose`, `approve`.
- **Agent.** Any `Authorization` header means "I claim to be the agent". A wrong or malformed value is 401. The right bearer token (`BONES_AGENT_TOKEN`, at least 32 characters, read from the environment) may `read` and `propose`; on `approve` it always gets 403 `agent_credential_cannot_approve`, also when a valid human cookie is attached.
- **Human.** A session cookie (random id, held only as its SHA-256, lifetime and cap on the injected clock, `HttpOnly; SameSite=Strict`). Check order: method (only upper-case POST changes state), session (401), `Origin` exactly equal to an allowed origin (403), CSRF header equal to the session's token (403). Tokens are compared in constant time.
- **Not in this module:** the HTTP route itself. The two apps wire `AccessControl` into their FastAPI listener and test the real route (ORBIT and Second Chance tasks). T16 proves the rules, not the wiring.

`mcp/bones_mcp.py` is a separate process (stdio) with five read-only tools: `validate_plan`, `simulate_plan`, `verify_journal`, `run_fuzz`, `contract_status`. The logic is in `bones/verifier_tools.py`, so it is tested without the SDK; the server file is a shell around it. Folders come from `BONES_MCP_SCOPE`, `BONES_MCP_STATE`, `BONES_MCP_REPO`, never from the caller; journal names are resolved with realpath and must stay inside the state root. The server holds no approver secret, and neither the tool code nor the server file imports the approver or the engine. A request error comes back as `{ok: false, error, message}` because the SDK hides exception text. `contract_status` reads R-numbers from test module docstrings and runs those files once; it reports "covered" only when the files pass, and says that this does not show sufficiency. `mcp/` has no `__init__.py`: a package named `mcp` there would hide the SDK.
## Masking and consent (T13; R19, P13)
`bones/masking.py` (standard library only). `mask(text)` returns the text with placeholders and a count per kind, never the values: `[SECRET]` (private-key blocks, known key shapes for AWS, GitHub, Slack, Stripe, Google, JWT and `sk-` keys, and `password=`, `api_key=`, `token=`, `Bearer ...` assignments, where the name stays and the value goes), `[EMAIL]`, `[IP]` (IPv4 and IPv6), `[CARD]`, `[PHONE]`. The order within a round is fixed (secrets, email, ip, card, phone) and the placeholders hold no digits. One replacement can uncover a match for an earlier pass (the digits in front of `0::` hide it from the IPv6 pass until the card pass has replaced them), so rounds repeat until a round masks nothing (at most 8; if it has not settled the call fails and returns nothing). That makes "masking twice changes nothing" true by construction; P13 checks it over random mixes of pieces.
- **Cards.** Every 13 to 19 digit window of a digit run (groups joined by one space or one hyphen) is tested with the Luhn sum, using prefix sums so the cost is linear. P13 says no Luhn-valid window survives. The price is false alarms on long random numbers; the measured rate is in `docs/BUILD_LOG.md`.
- **Email.** An address followed by a common file extension (`alice@example.com.pdf`) masks the address only.
- **Time.** Every pattern has a look-behind so a match cannot restart inside a long run of the same characters. Text is capped at 1,000,000 characters.
- **Not covered.** Names, street addresses, spelled-out numbers, other card separators, secrets with no known shape. This is a pattern filter, not a guarantee.

`Consent.grant(paths, max_bytes_per_file, max_total_bytes)` is the person's permission to show the CONTENT of named files. Paths are exact relative paths (no patterns, no `..`, no duplicates, at most 50). Without a Consent no file is read. With one, `prepare_for_model` reads only those paths, only regular files that are in the listing, up to the per-file and total byte limits (it asks for one byte more than the limit to know a file was cut), drops files with a NUL byte or invalid UTF-8 (a cut inside a character is trimmed, not rejected), masks the text, and reports what it withheld and why.

`run_planner(planner, goal, listing, consent=None, read=None)`: a planner is treated as model-backed unless it sets `uses_model = False` (`RuleBasedOrganizer` and `StaticPlanner` do; `EvilPlanner` does not). A model-backed planner gets the masked goal and the masked listing, and contents only when it sets `accepts_contents = True` AND a Consent names files. The plan it returns may use masked names; a masked name is mapped back to the real path only when exactly one listing entry masks to it (a folder prefix is mapped too), otherwise it is left as written and the simulator refuses a path that does not exist. The plan's `intent` keeps the person's own words, so the person reads what they typed.
## Mutation testing (R25)
Runner copies `bones/` to a temp dir, applies one patch (exact text replacement), runs the tests in a subprocess, and records killed or survived. Planned mutants (5 to 8; the list is finalised when the code exists): M1 undo does not restore folder mtimes; M2 intent record written after the effect or not fsynced; M3 scope check by string prefix; M4 undo skips the changed-since check and overwrites a user edit; M5 simulator ignores "destination exists"; M6 journal hash omits the previous hash; M7 atomic plan does not roll back; M8 second undo re-applies. Mutants are hand-written, so the score shows the tests catch these bugs, not that all bugs are caught.

## Data model (JSON shapes)
- Action: `{op, ...params}` with `op in {move, mkdir, trash, copy, chmod}` for JOURNAL_UNDO; `op in {authorize_payment}` etc. for STAGED_COMMIT (defined by apps through a registry the skeleton validates). Unknown `op` -> Rejected.
- Plan: `{plan_id, intent, planner, actions[], created_at}`. Two axes per action (R16): `control` (JOURNAL_UNDO | STAGED_COMMIT | HARD_GATE, primary field, drives behavior) and `risk_badge` (FULLY_REVERSIBLE | PARTIALLY_REVERSIBLE | NO_UNDO, display only). Plan risk badge = worst action badge.
- Journal record: see "Journal file format" below. (The earlier one-line `JournalEntry` with an editable `status` field is replaced: a chain is append-only, so `intent`, `done` and `undone` are separate records that refer to the same action.)
- StagedCommit: `{commit_id, plan_id, kind, payload, state, window_ends_at, provider_ref?, idempotency_key, history[]}`.
- Receipt: `{plan_id, intent, steps[{action, before_hash, after_hash, result}], started, finished, prev_receipt_hash, hash, sig}` where `sig` is an Ed25519 signature over `hash`.
- Policy: `{version, scope_roots[], protected_paths[], limits{}, allowlists{}, created_at, sig}` with an Ed25519 `sig`. The private key is a file with mode 0600 outside the repo; the public key is pinned separately from the policy file (environment variable or user config directory), never stored beside it. Tamper-evident, not tamper-proof against the machine's own user (say so in docs).
- Approval tokens (not policies or receipts) use HMAC-SHA256 with a per-process secret, short expiry, single use.

## Algorithms
- apply(action): check -> write intent (inverse info first) -> fsync -> perform -> record post_sig -> mark done -> fsync.
- undo(plan): reverse journal order; before each inverse verify the object still matches post_sig; restore recorded folder mtimes; mark undone; re-snapshot and compare to the pre-plan snapshot at E3; return per-step results.
- recover(): inspect the last non-done entry: if the effect is present, finalize; else discard; remove orphan vault copies; then allow plans again.
- StagedCommit: PENDING --(window ends, not cancelled)--> COMMITTED; PENDING --cancel--> CANCELLED; PENDING --(authorization expired)--> EXPIRED; commit error -> FAILED (no silent retry beyond a configured count, each attempt journaled). Provider port (same in `second-chance-app/design.md`): `stage(payload, key) -> ref`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`. `refund` is a compensating action recorded separately; it is never an undo.
- Concurrency: one writer per scope root (lock file); readers never block.

## Errors
`Rejected(reason)` (nothing changed), `Conflict(step, reason)` (undo refused, user data preserved), `Crash` (test injection), `PolicyInvalid`. Never swallow errors; every error appears in the timeline.

## Testing strategy (Hypothesis; owned by requirements)
Generators: random trees (files, folders, symlinks, modes, mtimes), random valid and invalid plans, random crash points, random external edits, random clocks.
Properties: P1 undo restores E3 (R7); P2 simulator/executor parity (R3); P3 scope escape never mutates, in both modes (R2); P4 failed plan rolls back (R4); P5 crash at any point then recover then undo restores E3 (R5, R6); P6 external edit is preserved and reported (R8); P7 second undo is a no-op (R14); P8 journal tamper is detected (R13); P9 schema rejects every op not in the set (R1, R10); P10 staged commit commits at most once and never after cancel (R15); P11 captured amount never exceeds the staged amount (apps); P12 unsigned or modified policy is refused (R17); P13 masking never leaves a Luhn-valid card number or an email (R19); P14 EvilPlanner plans never breach R1-R17 (R18); P15 every crash point of every plan up to 3 actions recovers and undoes to E3 or reports a conflict, against the disk model (R24); P16 a token is accepted only for the plan hash and state root it was issued for, once, before expiry (R27); P17 changing any manifest field changes the state root (R23); P18 an older plan's undo is refused (R29).
Two findings from the earlier design work to reproduce here, with numbers measured in this repository only: without restoring folder mtimes, undo does not reach E3 (`python tests/mutation/run_engine_mutants.py --seed 20261127 --trials 400` measures how often, mutant E1); recovery failed for a no-op chmod until inverse info was written before the change (covered by the recovery tests).
