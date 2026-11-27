#!/usr/bin/env python3
"""Run after tests/properties/** changes: the number of property tests must never go down. Baseline lives in tests/properties/.baseline.json."""
import json, os, re, sys
D = "tests/properties"; B = os.path.join(D, ".baseline.json")
def count():
    n = {"tests": 0, "given": 0}
    for f in os.listdir(D) if os.path.isdir(D) else []:
        if f.endswith(".py"):
            s = open(os.path.join(D, f)).read(); n["tests"] += len(re.findall(r"^\s*def test_", s, re.M)); n["given"] += len(re.findall(r"@given", s))
    return n
def main():
    now = count(); old = json.load(open(B)) if os.path.exists(B) else {"tests": 0, "given": 0}
    if now["tests"] < old["tests"] or now["given"] < old["given"]:
        print(f"PROPERTY COVERAGE DROPPED: {old} -> {now}. Restore the removed tests or change the spec first (see honesty.md).", file=sys.stderr); return 1
    json.dump(now, open(B, "w")); print(f"property tests: {now}"); return 0
if __name__ == "__main__": sys.exit(main())
