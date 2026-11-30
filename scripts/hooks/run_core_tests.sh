#!/bin/sh
# Fast feedback after saving bones/** : unit + property tests (quiet).
# Prints the last 15 lines of output and exits with pytest's real status
# (a plain `pytest | tail` would hide failures behind tail's exit code 0).
# Uses the project's virtual environment when it exists (hooks do not run with it activated).
cd "$(dirname "$0")/../.." || exit 1
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=python; fi
out=$("$PY" -m pytest -q tests/unit tests/properties -x 2>&1)
status=$?
printf '%s\n' "$out" | tail -n 15
exit "$status"
