.PHONY: test props fuzz orbit second-chance
test:           ## all tests
	python -m pytest -q tests
props:          ## property-based tests only (fast profile)
	python -m pytest -q tests/properties
fuzz:           ## randomized proof run on the real engine (prints a scorecard)
	python -m bones.fuzz --trials 300
orbit:          ## local ORBIT app on http://127.0.0.1:8000
	python -m uvicorn apps.orbit.server:app --port 8000
second-chance:  ## local Second Chance app on http://127.0.0.1:8001
	python -m uvicorn apps.second_chance.server:app --port 8001
