#!/bin/sh
# Fast feedback after saving bones/** : unit + property tests (quiet).
python -m pytest -q tests/unit tests/properties -x 2>&1 | tail -15
