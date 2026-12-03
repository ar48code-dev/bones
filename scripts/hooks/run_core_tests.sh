#!/bin/sh
# On-save feedback for bones/<module>.py: runs ONLY the tests named after that module (tests/unit/test_<module>*.py and
# tests/properties/*<module>*.py), with the fast Hypothesis profile and temp files in RAM. The hook payload arrives on stdin;
# scripts/hooks/pick_tests.py finds the saved file in it. If no test is named after the module it says so and exits 0:
# the per-task gate (`make test-fast`) is what runs everything.
# Prints the last 15 lines of output and exits with pytest's real status (a plain `pytest | tail` would hide failures).
cd "$(dirname "$0")/../.." || exit 1
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=python3; fi
files=$("$PY" scripts/hooks/pick_tests.py)
if [ -z "$files" ]; then
  echo "no test file named after the saved module; run 'make test-fast' for the whole fast gate"
  exit 0
fi
ram=/dev/shm/bones-hook
mkdir -p "$ram" 2>/dev/null || ram=${TMPDIR:-/tmp}
# shellcheck disable=SC2086
out=$(TMPDIR="$ram" "$PY" -m pytest -q -x -p no:cacheprovider --hypothesis-profile=fast $files 2>&1)
status=$?
printf '%s\n' "$out" | tail -n 15
exit "$status"
