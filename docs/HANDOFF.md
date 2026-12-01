# Handoff: from the Kiro Web session to the local Kiro IDE
> **Superseded in part (owner decisions, see `docs/PLAN.md` and `docs/BUILD_LOG.md`):** progress is tracked in `docs/BUILD_LOG.md` and `docs/PLAN.md`. Python floor is 3.10. Second Chance stays in scope (P1, built after the BONES core and ORBIT) with a quality gate instead of a fallback (section 4, item 8 below is replaced). T7b stays P0. The "third app" idea is dropped. The journal has a head anchor (T4). The rest of this file is the state as of the Web export.

Written at the end of the Kiro Web session. Nothing was built beyond specs, docs, hook scripts and one set of failing tests. No runtime code (`bones/`), no apps, no MCP server exists yet. The Kiro Web sandbox could not reach PyPI (proxy 403 on the package index), so Hypothesis, jsonschema, FastAPI, uvicorn and httpx could not be installed there. The build continues in the local Kiro IDE.

## 1. What is done

### Commits on `main` (oldest first; `git log --reverse --oneline`)
| Commit | What |
|---|---|
| afac246 | Baseline: the three bundles as received (specs, steering, docs, hook scripts, placeholders). `_reference/` is git-ignored and not in the repo. |
| 0743118 | `scripts/hooks/run_core_tests.sh` exits with pytest's real status (checked: failing suite gives 1, passing gives 0). |
| 6bd350a | `apps/second-chance` renamed to `apps/second_chance`; Makefile and 7 references fixed. |
| 68c36c0 | `make fuzz` passes `--seed 20261127 --out docs/scorecard.json` (overridable: `make fuzz SEED=7 TRIALS=1000`). |
| a9143d1 | BUILD_LOG entries: import, environment check, mechanical fixes. |
| 0d758ba | Contradictions resolved (see section 5). |
| 4460c1f | Remaining single-axis "reversibility class" wording replaced. |
| 9addbcc | Failing scope regression tests (`tests/unit/test_scope_regression.py`, `tests/scope_layout.py`) and a stdlib fixture test. |
| c4a8d80 | BUILD_LOG entry for the spec proposal. |
| f196406 | The spec scope reset (R22-R29, priorities, new tasks T19-T23, X6). Its message says "not merged"; it is merged. |
| 92d064f | Approval: hooks (T17) moved to P0; master prompt, tasks, requirements and KIRO_HOOKS updated. |

The last commit after these is the one that adds this file.

### Files (48 tracked including this file, about 120 KB of text)
- Specs: `.kiro/specs/{bones-runtime,orbit-app,second-chance-app,proof-playground}/{requirements,design,tasks}.md`.
- Steering: `.kiro/steering/{honesty,product,structure,tech}.md`.
- Root: `README.md`, `KIRO_MASTER_PROMPT.md`, `LICENSE` (name still `[YOUR NAME]`), `Makefile`, `requirements.txt`, `.gitignore`.
- Docs: `BUILD_LOG`, `CONTRACT`, `DEMO_SCRIPT`, `FIRST_TIME_WITH_KIRO`, `HANDOFF` (this file), `KIRO_HOOKS`, `KIRO_WRITEUP_OUTLINE`, `KNOWN_SEED_ISSUES`, `REAL_VS_SIMULATED`, `SUBMISSION_CHECKLIST`, `repro_sibling_prefix.py`.
- Hook scripts: `scripts/hooks/{check_properties.py,pretool_shell_guard.py,secret_scan.py,run_core_tests.sh}` (executable).
- Tests: `tests/__init__.py`, `tests/scope_layout.py`, `tests/unit/test_scope_regression.py`, `tests/unit/test_scope_fixture_reproduces_prefix_bug.py`.
- Placeholders: `apps/orbit/.gitkeep`, `apps/second_chance/.gitkeep`, `bones/__init__.py`, `mcp/README.md`, `tests/{e2e,properties,unit}/.gitkeep`.

### Not in the repo (by design)
- `_reference/` (the earlier prototype, git-ignored). Recreate it from `KIRO_BUNDLE_3` if you want `docs/repro_sibling_prefix.py` to run. Design reference only; never copy code from it.
- `.kiro/settings/permissions.*` (Kiro's own files). `.kiro/settings/mcp.json` was never created: the Web session's permission rules denied the write. Create it at T16 (content in `KIRO_BUNDLE_1`, with `"disabled": true` until the server exists).

## 2. What is red, and why
- `tests/unit/test_scope_regression.py` fails at collection with `ModuleNotFoundError: No module named 'bones.errors'`. `bones.scope` is also missing. This is the intended state: the tests were written first (TDD) for spec R2 and task T2. It does not mean the test logic was exercised against a real implementation.
- When importable it holds 87 tests (24 escape cases and 16 literal-name cases, each in `fdwalk` and `kernel` mode, plus the `../tree2/evil` regression in both modes, two symlink checks per mode and one cross-mode agreement test). `kernel`-mode tests skip with a stated reason when `openat2` is unavailable on the host.
- `tests/unit/test_scope_fixture_reproduces_prefix_bug.py` (1 test, stdlib only) passes. It proves the on-disk layout really triggers the prototype's string-prefix bug.
- Detection check done in the Web session: against a throwaway string-prefix implementation (kept in `/tmp`, never committed), 18 tests failed and 26 passed (44 kernel-mode runs skipped). The Cyrillic-lookalike and TREE case-variant cases are NOT caught by the prefix bug; they guard against Unicode normalisation and case folding in the real code.
- Not yet proven: that the pinned semantics are satisfiable by a correct implementation. T2 is where that gets proven.
- `make test` exits non-zero until the module exists. `make fuzz` fails with `No module named bones.fuzz` until T15.

## 3. Environment facts
- Web sandbox: Python 3.11.15, Linux 6.1 on x86_64. Probed there: `openat2` with RESOLVE_BENEATH works (it rejected `..` and a symlink pointing up with EXDEV); `renameat2` with RENAME_NOREPLACE works (EEXIST onto an existing file). Only `pytest 9.1.1` was installed; `pip install` failed with `ProxyError ... Tunnel connection failed: 403 Forbidden`.
- The IDE machine will differ: re-probe. The guarantees are Linux-only (R22). If the IDE runs on Windows or macOS, use WSL2 or a dev container; on those systems the scope tests skip and the runtime must refuse to start.
- Python floor 3.10 (changed from "3.11+"); tests on 3.10 and 3.11; Dockerfile on 3.11; no feature newer than 3.10. `bones/` is standard library only, plus `jsonschema`. Apps use FastAPI and uvicorn and a no-build front end.

## 4. Next tasks, in order
Source of truth: the `tasks.md` of each spec. Do one task at a time, run `make test`, append to `docs/BUILD_LOG.md`, commit.
1. T17 (P0), first: create hook 3 (shell guard) and hook 4 (secret scan) in the IDE Hooks panel and test them in its Test panel; create hook 6 (Stop: append a dated BUILD_LOG entry) from the start. Hooks 1, 2 and 5 (test-running) once tests exist, after T2. The payload field names in the scripts (`tool_input`) are unverified; the scripts fail open and say so.
2. T0 remainder: `bones/errors.py` (`Rejected` with a non-empty `.rule`, `Conflict`, `Crash`, `PolicyInvalid`) and the Hypothesis profile (fast profile for `make props`).
3. T1: `bones/actions.py` closed schema (needs `jsonschema`), control plus risk badge per action (R16).
4. T2: `bones/platform.py` and `bones/scope.py`. Make `tests/unit/test_scope_regression.py` green in both modes without weakening any test. Add the race test (a thread swaps a directory for a symlink while resolving) and Property P3.
5. T3 `fsstate` and `simulate`; T4 `ioops` and `journal`; T5 `vault`; T6 `engine` (undo, E3 verification, LIFO undo rule); T7 and T7b crash recovery and the exhaustive disk-model crash tests; T8 atomic plans; T9 `summary`; T12 planners and evil corpus; T15 `fuzz`; T19 mutation testing; T18 replace every "earlier prototype" number with a number from a run here.
6. ORBIT O1-O7, O11, O12, O14, then X1, X2, X4, X6 (proof, scorecard, chaos, mutants).
7. P1: T10, T11a, T11, T14, T20-T23, T16 (MCP), Second Chance B-1..B-8, B-10, X3, X5.
8. Quality gate for Second Chance: done when the simulated provider works end to end, its property tests pass and the app runs with one command; if it cannot meet that, tell the owner and propose options.

## 5. Decisions already taken (do not reopen without a reason)
- R1-R14 mirror CONTRACT section 9 items 1-14; R15-R29 are additions. No original ID (R1-R21, A1-A14, B1-B12, P-1..P-7) has been removed.
- Two axes: the control (JOURNAL_UNDO, STAGED_COMMIT, HARD_GATE) is the primary field; the risk badge (FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE, NO_UNDO) is display only.
- Cut from v1: `change_setting`, `launch_app`, `install_package`; adapter conformance kit; SQLite adapter; diagnose view; voice; PayPal sandbox provider; selective undo (R29: older plans are refused); second restore path; Merkle tree.
- Provider port in both specs: `stage(payload, key)`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`.
- Ed25519 (pure Python, RFC 8032, vectors in the tests) for policy and receipts; HMAC-SHA256 only for short-lived single-use approval tokens.
- Scope semantics pinned by the tests: absolute paths rejected; `..` may never climb above the root even if the path re-enters by name; symlinks with absolute or escaping targets and loops rejected; the final component is never followed (so trashing a symlink that points outside is allowed); names are literal (no Unicode normalisation, case folding or percent-decoding).
- Priorities: P0 includes the hooks (owner decision). Everything else as in `KIRO_MASTER_PROMPT.md`.

## 6. Open decisions and unverified items
1. Which OS the IDE runs on (see section 3).
2. `LICENSE` holder name.
3. Hosting: which free host stays up for the whole judging period stated in the rules. Probe `openat2` and `renameat2` on it at first deploy and log the result (R22).
4. Final project names (BONES, ORBIT, Second Chance are working names).
5. Eligibility: confirm in your own records that the earlier prototype and the first spec drafts were written after the date the rules give (the write-up outline has a `[confirm]` marker). If any of it predates that date, ask the organisers.
6. The submission and credit-request requirements in `docs/SUBMISSION_CHECKLIST.md` come from the files you supplied. The official page could not be fetched from the Web session (HTTP 403), so they are not verified. Re-read the official rules.
7. Linter defaults (R26): 40% of entries or 25% of bytes. Change them in the spec if you disagree.
8. MCP SDK: check the current package name and API in Kiro's MCP docs before T16.
9. Auditor custom agent and Kiro Powers: P2, only if useful; report "not useful" honestly.
10. `docs/FIRST_TIME_WITH_KIRO.md` still mentions a zip and the ghost panel; update it or delete it.

## 7. First commands to run in the IDE
Run from the repository root.
```
python3 --version                       # expect 3.10 or newer
python3 -m venv .venv
source .venv/bin/activate               # on Windows: .venv\Scripts\activate (but use WSL2 or Linux, see section 3)
pip install -r requirements.txt         # must succeed; if it cannot, stop and fix the environment first
python -m pytest -q tests/unit/test_scope_fixture_reproduces_prefix_bug.py     # expect: 1 passed
python -m pytest -q tests/unit/test_scope_regression.py                        # expect: collection error, ModuleNotFoundError: No module named 'bones.errors'
python -m pytest -q tests ; echo "exit: $?"                                    # expect: exit 2 (collection error), not exit 5
make test                                                                      # same result through the Makefile
make fuzz                                                                      # expect: No module named bones.fuzz (until T15)
```
Confirm the regression test is red for the right reason: the only error is the missing `bones` module (`bones.errors` first, `bones.scope` after it). If you see anything else (for example a missing `pytest`, `hypothesis` or `jsonschema`, or an error inside `tests/scope_layout.py`), the environment is wrong; fix that first. Use `python -m pytest`, not a bare `pytest`, so the repository root is on the import path (`from tests.scope_layout import ...`).
To see the original bug once `_reference/` has been recreated from KIRO_BUNDLE_3: `python docs/repro_sibling_prefix.py` prints `BUG: accepted an action outside the scope; sibling now contains ['evil']`.

## 8. Moving the workspace into the IDE
Two routes; both are produced in the Web session's `docs/` folder and are not committed:
- `docs/EXPORT_WORKSPACE.md`: every tracked file as a section that starts with a line `FILE: <path>`, followed by a four-backtick fence labelled `text`. It restores the working tree. It does not preserve executable bits: run `chmod +x scripts/hooks/*.py scripts/hooks/*.sh` afterwards. It excludes `_reference/` and `.kiro/settings/*`.
- `docs/history/kiro-web-session.mbox`: `git format-patch --stdout --root` output for every commit on `main`, including the commit that adds this file. In an empty directory: `git init -b main && git am /path/to/kiro-web-session.mbox` recreates the commits (including file modes). The export file and the mbox are generated after that last commit and are themselves not part of any commit.

## 9. Rules still in force
`.kiro/steering/honesty.md`: never fabricate numbers; never hard-code expected outputs; never weaken or skip property tests to get green; label every simulated part; report limits plainly; keep `docs/BUILD_LOG.md` current. Receipts and policies are tamper-evident, not tamper-proof. The earlier prototype's numbers are not evidence for this repository.
