"""The bounded 'break it yourself' runner behind both apps' chaos panels (P-2, P-6, P-7). Standard library only; no disk, no web, no clock of its own beyond
the injected one.

`chaos_events(...)` runs a LIMITED number of random trials of a LIMITED set of checks and yields plain dicts a web layer can stream:
  {"event": "start", ...}   what will run (checks, scope modes, trials, seed, time cap)
  {"event": "trial", ...}   one per trial, with the live counters per check
  {"event": "end", ...}     the totals, every failure's key, and whether the run was cut short
Rules it keeps: the limits are checked before anything runs; a failing trial is always reported with its key (so `replay` can run it alone) and is never
retried or hidden; a trial function that raises is a reported failure; at the time cap the run stops BETWEEN trials and says how many were not run, and
such a run is never called complete. `replay(key)` runs exactly one trial."""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_TRIALS = 200               # per check and scope mode
MAX_TOTAL = 1000               # trials in one run, all checks and modes together
MAX_TIME_CAP = 60
MAX_LISTED_FAILURES = 25
MAX_STAT_NAMES = 30
MAX_INDEX = 1_000_000
MAX_SEED = 2**63 - 1


class ChaosError(ValueError):
    """The request itself is wrong (a limit out of range, an unknown check, a malformed key). Nothing was run."""


@dataclass
class Trial:
    key: str
    status: str                      # "pass", "fail" or "skip"
    message: str = ""
    stats: dict[str, int] = field(default_factory=dict)


TrialFn = Callable[[str, str, int, int], Any]          # (kind, mode, index, seed) -> something with .key .status .message


def _int(value: Any, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ChaosError(f"{what} must be a whole number from {low} to {high}")
    return value


def _check(trials: Any, seed: Any, kinds: Any, time_cap: Any, allowed: Sequence[str]) -> tuple[int, int, list[str], float]:
    trials = _int(trials, 1, MAX_TRIALS, "trials")
    seed = _int(seed, 0, MAX_SEED, "seed")
    if not isinstance(kinds, (list, tuple)) or not kinds or any(not isinstance(k, str) or k not in allowed for k in kinds) or len(set(kinds)) != len(kinds):
        raise ChaosError(f"checks must be a non-empty list of distinct names from {list(allowed)}")
    if type(time_cap) not in (int, float) or not 0 < time_cap <= MAX_TIME_CAP:
        raise ChaosError(f"the time cap must be a number of seconds above 0 and at most {MAX_TIME_CAP}")
    return trials, seed, list(kinds), float(time_cap)


def _run(run: TrialFn, kind: str, mode: str, index: int, seed: int) -> Trial:
    key = f"{seed}:{kind}:{mode}:{index}"
    try:
        out = run(kind, mode, index, seed)
        status = out.status if out.status in ("pass", "fail", "skip") else "fail"
        return Trial(str(getattr(out, "key", key)), status, str(getattr(out, "message", ""))[:300], dict(getattr(out, "stats", {}) or {}))
    except Exception as exc:                          # a harness that raises is a failure to report, never a crash of the app
        return Trial(key, "fail", f"unexpected {type(exc).__name__} while running the trial")


def chaos_events(*, trials: Any, seed: Any, kinds: Any, modes_for: Callable[[str], Sequence[str]], time_cap_seconds: Any, run: TrialFn,
                 allowed_kinds: Sequence[str], clock: Callable[[], float] = time.monotonic) -> Iterator[dict[str, Any]]:
    trials, seed, kinds, cap = _check(trials, seed, kinds, time_cap_seconds, allowed_kinds)
    modes = {k: list(modes_for(k)) for k in kinds}
    total = trials * sum(len(m) for m in modes.values())
    if total > MAX_TOTAL:
        raise ChaosError(f"that is {total} trials in one run; the limit is {MAX_TOTAL} (fewer trials, checks or modes)")
    counters = {k: {"passed": 0, "failed": 0, "skipped": 0} for k in kinds}
    details: dict[str, dict[str, int]] = {k: {} for k in kinds}          # what happened inside the trials: their whole-number stats, added up per check
    failures: list[dict[str, str]] = []
    failed_total = completed = 0
    yield {"event": "start", "trials_per_check": trials, "seed": seed, "kinds": kinds, "modes": modes, "total": total, "time_cap_seconds": cap}
    started, stopped = clock(), "finished"
    for index in range(trials):
        for kind in kinds:
            for mode in modes[kind]:
                if clock() - started >= cap:
                    stopped = "time_cap"
                    break
                result = _run(run, kind, mode, index, seed)
                completed += 1
                bucket = {"pass": "passed", "fail": "failed", "skip": "skipped"}[result.status]
                counters[kind][bucket] += 1
                for name, value in result.stats.items():
                    if isinstance(name, str) and len(name) <= 40 and type(value) is int and 0 <= value <= 10**9 and (name in details[kind] or len(details[kind]) < MAX_STAT_NAMES):
                        details[kind][name] = details[kind].get(name, 0) + value
                if result.status == "fail":
                    failed_total += 1
                    if len(failures) < MAX_LISTED_FAILURES:
                        failures.append({"key": result.key, "message": result.message, "replay": result.key})
                event = {"event": "trial", "key": result.key, "status": result.status, "done": completed, "total": total,
                         "counters": {k: dict(v) for k, v in counters.items()}, "details": {k: dict(v) for k, v in details.items()}}
                if result.status != "pass":
                    event["message"] = result.message
                yield event
            if stopped == "time_cap":
                break
        if stopped == "time_cap":
            break
    passed = sum(c["passed"] for c in counters.values())
    skipped = sum(c["skipped"] for c in counters.values())
    not_run = total - completed
    yield {"event": "end", "ok": failed_total == 0, "complete": stopped == "finished", "stopped": stopped, "seed": seed, "completed": completed, "total": total,
           "not_run": not_run, "passed": passed, "failed": failed_total, "skipped": skipped, "failures": failures, "failures_total": failed_total,
           "counters": counters, "details": details,
           "note": "" if stopped == "finished" else f"Stopped at the time cap of {cap:g} seconds: {not_run} of {total} trials were not run. This is a partial result."}


_KEY = re.compile(r"\A([0-9]{1,19}):([a-z_]{1,20}):([a-z_]{1,20}):([0-9]{1,7})\Z")


def replay(key: Any, *, run: TrialFn, allowed_kinds: Sequence[str], modes: Sequence[str]) -> dict[str, str]:
    """Run exactly one trial from its key `SEED:CHECK:MODE:INDEX`. The same key gives the same world."""
    found = _KEY.match(key) if isinstance(key, str) else None
    if found is None:
        raise ChaosError("a trial key looks like SEED:CHECK:MODE:INDEX, for example 20261127:clean:fdwalk:17")
    seed, kind, mode, index = int(found.group(1)), found.group(2), found.group(3), int(found.group(4))
    if seed > MAX_SEED or index > MAX_INDEX or kind not in allowed_kinds or mode not in modes:
        raise ChaosError("that key names a check, a mode, a seed or an index that does not exist here")
    result = _run(run, kind, mode, index, seed)
    return {"key": result.key, "status": result.status, "message": result.message, "replay": result.key}
