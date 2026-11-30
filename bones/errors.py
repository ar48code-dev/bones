"""Explicit error types for the BONES runtime (standard library only).

Rejected      a request was refused before anything changed; always names the rule that refused it.
Conflict      the world changed under us (for example a file was edited since the journal recorded it).
Crash         a (simulated or detected) crash interrupted an operation; recovery must run.
PolicyInvalid a policy is unsigned, modified or malformed; the runtime refuses to run with it.
UnsupportedPlatform  the host is not Linux x86_64/aarch64, or a requested capability is missing (R22).
"""
from __future__ import annotations


class BonesError(Exception):
    """Base class for every error raised on purpose by the runtime."""


class Rejected(BonesError):
    """Refused before any change. `.rule` is a short non-empty identifier such as "R2.escapes_scope"."""

    def __init__(self, rule: str, message: str = "") -> None:
        if not isinstance(rule, str) or not rule.strip():
            raise ValueError("Rejected needs a non-empty rule name")
        self.rule = rule
        self.message = message
        super().__init__(f"[{rule}] {message}" if message else rule)

    def __reduce__(self):  # keeps rule and message across pickling (multiprocessing, Hypothesis)
        return (type(self), (self.rule, self.message))


class Conflict(BonesError):
    """The state on disk no longer matches what the journal recorded."""

    def __init__(self, message: str, path: str | None = None) -> None:
        self.message = message
        self.path = path
        super().__init__(message)

    def __reduce__(self):
        return (type(self), (self.message, self.path))


class Crash(BonesError):
    """An operation was interrupted; the journal is the source of truth for recovery."""


class PolicyInvalid(BonesError):
    """The policy failed signature verification or validation."""


class UnsupportedPlatform(BonesError):
    """The runtime refuses to start here, or a requested capability is unavailable."""
