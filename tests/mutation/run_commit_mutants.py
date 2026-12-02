"""Planted bugs for the staged-commit state machine (T10), on throwaway copies in /tmp (the repository is never touched).
    python tests/mutation/run_commit_mutants.py
Each mutant is a one-line patch of bones/commit.py. KILLED = the staged-commit unit tests or the P10/P11 properties FAIL
with an assertion; anything else is reported (an error is never counted as a kill). For each kill we also report whether
the unit tests alone, or the properties alone, would have caught it."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

COMMIT = "bones/commit.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "C1 a commit is allowed at the deadline itself": (COMMIT, "if self._clock() >= rec.expires_at:                # the window", "if self._clock() > rec.expires_at:                # the window"),
    "C2 a commit above the staged amount reaches the provider": (COMMIT, "if not _is_positive_int(amount) or amount > rec.payload[\"amount\"]:", "if not _is_positive_int(amount):"),
    "C3 a second commit asks the provider again and changes the amount": (COMMIT, "        if rec.status == COMMITTED:\n            return COMMITTED                               # idempotent: the first amount stays\n", ""),
    "C4 a commit after a cancel is allowed": (COMMIT, "        if rec.status != PENDING:\n            return FAILED\n        if self._clock() >= rec.expires_at:", "        if rec.status not in (PENDING, CANCELLED):\n            return FAILED\n        if self._clock() >= rec.expires_at:"),
    "C5 expiry does not release the hold at the provider": (COMMIT, "        if self._provider.cancel(ref) != CANCELLED:\n            rec.status = FAILED\n            return FAILED\n        rec.status = EXPIRED", "        rec.status = EXPIRED"),
    "C6 expiry fires before the deadline": (COMMIT, "or self._clock() < rec.expires_at:\n            return None", "or self._clock() < rec.expires_at - 1:\n            return None"),
    "C7 a refund may exceed the captured amount": (COMMIT, "if not _is_positive_int(amount) or amount > rec.amount:\n            return FAILED\n        if self._provider.refund", "if not _is_positive_int(amount):\n            return FAILED\n        if self._provider.refund"),
    "C8 a refund is allowed without a capture": (COMMIT, "if rec is None or rec.status != COMMITTED or rec.amount is None:", "if rec is None:"),
    "C9 the same idempotency key stages twice": (COMMIT, "        known = self._by_key.get(idempotency_key)\n        if known is not None:", "        known = None\n        if known is not None:"),
    "C10 the same key with a different payload is accepted": (COMMIT, "            if rec.payload != payload:\n                raise ValueError(\"idempotency key already used with a different payload\")\n", ""),
    "C11 cancel of a committed payment reaches the provider and succeeds": (COMMIT, "        if rec.status != PENDING:\n            return FAILED\n        if self._provider.cancel(ref) != CANCELLED:\n            rec.status = FAILED\n            return FAILED\n        rec.status = CANCELLED", "        if self._provider.cancel(ref) != CANCELLED:\n            rec.status = FAILED\n            return FAILED\n        rec.status = CANCELLED"),
    "C12 a provider failure on commit is recorded as committed": (COMMIT, "        if self._provider.commit(ref, amount) != COMMITTED:\n            rec.status = FAILED\n            return FAILED\n", "        self._provider.commit(ref, amount)\n"),
}


def main() -> int:
    unit = ["tests/unit/test_staged_commit.py"]
    props = ["tests/properties/test_p10_p11_staged_commits.py"]
    killed = by_unit = by_props = 0
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-commit-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        u_code, u_reason = run_tests(work, unit, [])
        p_code, p_reason = run_tests(work, props, [])
        u_kill, p_kill = bool(u_code and u_reason), bool(p_code and p_reason)
        status = "KILLED" if (u_kill or p_kill) else ("ERROR?" if (u_code or p_code) else "SURVIVED")
        killed += status == "KILLED"
        by_unit += u_kill
        by_props += p_kill
        print(f"{status:8} unit={'kill' if u_kill else '-':4} props={'kill' if p_kill else '-':4} {label}", flush=True)
    print(f"\nkilled: {killed} of {len(MUTANTS)} (unit tests alone: {by_unit}; properties alone: {by_props})")
    shutil.rmtree("/tmp/bones-commit-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
