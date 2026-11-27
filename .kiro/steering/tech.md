---
inclusion: always
---
# Tech rules
- Python 3.11+. `bones/` uses the standard library only (plus `jsonschema` for plan validation). Apps use FastAPI + uvicorn and a no-build front end (plain HTML/CSS/JS), dark "haunted" theme, accessible (contrast, keyboard, labels).
- Tests: pytest + Hypothesis. Unit tests in `tests/unit`, property tests in `tests/properties`, end-to-end in `tests/e2e`. No network in tests. Inject the clock and ID generator so time-based behavior is testable.
- Commands: `make test`, `make props`, `make fuzz`, `make orbit`, `make second-chance`.
- Security: resolve every path with realpath and check it is inside the approved scope; never follow symlinks out of scope; per-session temp dirs for the hosted sandbox with caps (files, bytes, seconds); rate limiting; no secrets in the repo (read credentials from environment variables only); the hosted app must run with no credentials at all.
- Style: type hints, small pure functions, no hidden global state, explicit error types (Rejected, Conflict, Crash).
- Deployment: Dockerfile; choose a host with a free tier and confirm it stays up until Jan 29, 2027.
- Spec rule: the 14 acceptance criteria in `docs/CONTRACT.md` section 9 are the source of truth for the runtime. Do not weaken them.
