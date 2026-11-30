---
inclusion: always
---
# Tech rules
- Python floor is 3.10 (the owner's machine has 3.10.12); tests run on 3.10 and 3.11; the Dockerfile uses 3.11. `bones/` uses the standard library only (plus `jsonschema` for plan validation). Apps use FastAPI + uvicorn and a no-build front end (plain HTML/CSS/JS), dark "haunted" theme, accessible (contrast, keyboard, labels).
- Tests: pytest + Hypothesis. Unit tests in `tests/unit`, property tests in `tests/properties`, end-to-end in `tests/e2e`. No network in tests. Inject the clock and ID generator so time-based behavior is testable.
- Commands: `make test`, `make props`, `make fuzz`, `make orbit`. (`make second-chance` was removed: Second Chance is cut, see `docs/PLAN.md`.)
- Security: resolve every path with realpath and check it is inside the approved scope; never follow symlinks out of scope; per-session temp dirs for the hosted sandbox with caps (files, bytes, seconds); rate limiting; no secrets in the repo (read credentials from environment variables only); the hosted app must run with no credentials at all.
- Style: type hints, small pure functions, no hidden global state, explicit error types (Rejected, Conflict, Crash).
- Deployment: Dockerfile; choose a host with a free tier and confirm it stays up until Jan 29, 2027.
- Spec rule: the 14 acceptance criteria in `docs/CONTRACT.md` section 9 are the source of truth for the runtime. Do not weaken them. **R1-R14 in `bones-runtime/requirements.md` mirror CONTRACT section 9 items 1-14 one-to-one (R1 = item 1, ... R14 = item 14; the R-version may add detail but never removes any). R15-R21 are additions.**
- Signatures: Ed25519 only (`bones/ed25519.py`, pure Python RFC 8032, tested against the RFC vectors) for policies and receipts. HMAC-SHA256 only for short-lived, single-use approval tokens. Private keys live in a mode-0600 file outside the repo. Receipts and policies are tamper-evident, not tamper-proof.
- Python: floor 3.10 for code and tests (decision of 2026-11-30, recorded in `docs/BUILD_LOG.md`); CI-style runs on 3.10 and 3.11; Dockerfile on 3.11. Do not use features newer than 3.10 (`tomllib`, `ExceptionGroup`/`except*`, `typing.Self`, `enum.StrEnum`, `datetime.UTC`, and anything from 3.12).
