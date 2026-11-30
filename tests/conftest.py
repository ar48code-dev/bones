"""Hypothesis profiles. Choose one with `--hypothesis-profile=NAME` or the HYPOTHESIS_PROFILE environment variable.

default  100 examples per property (plain `make test`)
fast     30 examples per property (`make props`: quick feedback while editing)
ci       1000 examples per property (slow, thorough)

The deadline is disabled everywhere: several properties touch the file system, and a timing flake must not look
like a bug. Profiles change how many examples run, never what a property asserts.
"""
import os

from hypothesis import HealthCheck, settings

_COMMON = dict(deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.register_profile("default", max_examples=100, **_COMMON)
settings.register_profile("fast", max_examples=30, **_COMMON)
settings.register_profile("ci", max_examples=1000, **_COMMON)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
