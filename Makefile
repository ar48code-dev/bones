.PHONY: test test-fast test-all test-disk test-310 test-311 props fuzz mutants orbit second-chance second-chance-paypal paypal-check
SEED   ?= 20261127
TRIALS ?= 300
# Use the project's virtual environment when it exists (no need to activate it); override with `make test PY=python3.11`.
PY     ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python)
# Temp files go to RAM (/dev/shm) for the quick targets: the crash tests call fsync a lot and `/tmp` is a real disk here (139 s against 8 s
# on one file). The crash model simulates durability itself, so RAM does not change what is tested. `test-disk` is the real-disk gate.
RAM    := $(shell d=$$(mktemp -d -p /dev/shm bones-test-XXXXXX 2>/dev/null) && echo $$d)
test:           ## all tests, Python of .venv, temp files on the real disk
	$(PY) -m pytest -q tests
test-fast:      ## per-task check: RAM temp, fast Hypothesis profile, without the exhaustive crash sweep
	mkdir -p $(RAM)
	TMPDIR=$(RAM) $(PY) -m pytest -q tests -x -p no:cacheprovider --hypothesis-profile=fast --ignore=tests/properties/test_p15_exhaustive_crash_points.py
test-310:
	mkdir -p $(RAM)310
	TMPDIR=$(RAM)310 $(PY) -m pytest -q tests -p no:cacheprovider
test-311:
	mkdir -p $(RAM)311
	TMPDIR=$(RAM)311 .venv311/bin/python -m pytest -q tests -p no:cacheprovider
test-all:       ## per-batch gate: the whole suite on Python 3.10 (.venv) and 3.11 (.venv311) in parallel, RAM temp
	$(MAKE) -j2 test-310 test-311
test-disk:      ## FINAL gate: the whole suite on both Pythons with temp files on the real disk (slow)
	@.venv/bin/python -m pytest -q tests > .test-disk-310.log 2>&1 & p1=$$!; .venv311/bin/python -m pytest -q tests > .test-disk-311.log 2>&1 & p2=$$!; wait $$p1; r1=$$?; wait $$p2; r2=$$?; tail -n 2 .test-disk-310.log .test-disk-311.log; exit $$(( r1 + r2 ))
props:          ## property-based tests only (fast profile)
	$(PY) -m pytest -q tests/properties --hypothesis-profile=fast
fuzz:           ## randomized proof run on the real engine; override with `make fuzz SEED=7 TRIALS=1000`
	$(PY) -m bones.fuzz --trials $(TRIALS) --seed $(SEED) --out docs/scorecard.json
mutants:        ## the headline planted bugs (R25) -> docs/mutants.json; `make fuzz` afterwards embeds the result in docs/scorecard.json
	$(PY) tests/mutation/run_mutants.py --out docs/mutants.json
orbit:          ## local ORBIT app on http://127.0.0.1:8000
	$(PY) -m uvicorn apps.orbit.server:make_app --factory --port 8000
second-chance:  ## local Staged Pay app on http://127.0.0.1:8001
	$(PY) -m uvicorn apps.second_chance.server:make_app --factory --port 8001
# PayPal Sandbox (test money only). Credentials come from a file outside the repository (default ~/.config/bones/paypal.env, mode 600, two lines:
# PAYPAL_CLIENT_ID=... and PAYPAL_CLIENT_SECRET=...). Override the path with PAYPAL_ENV=/path/to/file.
PAYPAL_ENV ?= $(HOME)/.config/bones/paypal.env
second-chance-paypal:  ## Staged Pay with the PayPal Sandbox provider on http://127.0.0.1:8001
	@set -a; . "$(PAYPAL_ENV)"; set +a; SC_PROVIDER=paypal_sandbox $(PY) -m uvicorn apps.second_chance.server:make_app --factory --port 8001
paypal-check:   ## check the PayPal Sandbox provider against the real sandbox (you approve two test orders as the sandbox buyer)
	@set -a; . "$(PAYPAL_ENV)"; set +a; $(PY) scripts/paypal_sandbox_check.py
