.PHONY: test test-all props fuzz orbit
SEED   ?= 20261127
TRIALS ?= 300
test:           ## all tests
	python -m pytest -q tests
test-all:       ## whole suite on Python 3.10 (.venv) and 3.11 (.venv311); create them as in docs/PLAN.md
	.venv/bin/python -m pytest -q tests
	.venv311/bin/python -m pytest -q tests
props:          ## property-based tests only (fast profile)
	python -m pytest -q tests/properties --hypothesis-profile=fast
fuzz:           ## randomized proof run on the real engine; override with `make fuzz SEED=7 TRIALS=1000`
	python -m bones.fuzz --trials $(TRIALS) --seed $(SEED) --out docs/scorecard.json
orbit:          ## local ORBIT app on http://127.0.0.1:8000
	python -m uvicorn apps.orbit.server:app --port 8000
