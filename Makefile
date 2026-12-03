.PHONY: test test-all props fuzz mutants orbit second-chance
SEED   ?= 20261127
TRIALS ?= 300
# Use the project's virtual environment when it exists (no need to activate it); override with `make test PY=python3.11`.
PY     ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python)
test:           ## all tests
	$(PY) -m pytest -q tests
test-all:       ## whole suite on Python 3.10 (.venv) and 3.11 (.venv311); create them as in docs/PLAN.md
	.venv/bin/python -m pytest -q tests
	.venv311/bin/python -m pytest -q tests
props:          ## property-based tests only (fast profile)
	$(PY) -m pytest -q tests/properties --hypothesis-profile=fast
fuzz:           ## randomized proof run on the real engine; override with `make fuzz SEED=7 TRIALS=1000`
	$(PY) -m bones.fuzz --trials $(TRIALS) --seed $(SEED) --out docs/scorecard.json
mutants:        ## the headline planted bugs (R25) -> docs/mutants.json; `make fuzz` afterwards embeds the result in docs/scorecard.json
	$(PY) tests/mutation/run_mutants.py --out docs/mutants.json
orbit:          ## local ORBIT app on http://127.0.0.1:8000
	$(PY) -m uvicorn apps.orbit.server:app --port 8000
second-chance:  ## local Second Chance app on http://127.0.0.1:8001
	$(PY) -m uvicorn apps.second_chance.server:app --port 8001
