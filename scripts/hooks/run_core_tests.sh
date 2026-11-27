#!/bin/sh
# Fast feedback after saving bones/** : unit + property tests (quiet).
# Prints the last 15 lines of output and exits with pytest's real status
# (a plain `pytest | tail` would hide failures behind tail's exit code 0).
out=$(python -m pytest -q tests/unit tests/properties -x 2>&1)
status=$?
printf '%s\n' "$out" | tail -n 15
exit "$status"
