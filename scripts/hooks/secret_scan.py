#!/usr/bin/env python3
"""Kiro PreToolUse hook (write). Scans EVERY string value inside tool_input, recursively.
Allow: print {} on stdout, exit 0. Block: reason on stderr, exit 2. Also usable as: secret_scan.py FILE...
A convenience filter for common accidents, not a security boundary."""
import json, re, sys

PAT = [r"PAYPAL_CLIENT_SECRET\s*=\s*['\"]?[A-Za-z0-9_\-]{16,}", r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
       r"AKIA[0-9A-Z]{16}", r"(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-/+=]{20,}['\"]"]


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def scan(text):
    return [p for p in PAT if re.search(p, text or "", re.I)]


def main() -> int:
    if len(sys.argv) > 1:
        bad = []
        for f in sys.argv[1:]:
            with open(f, errors="ignore") as fh:
                if scan(fh.read()):
                    bad.append(f)
        for f in bad:
            print(f"possible secret in {f}", file=sys.stderr)
        return 2 if bad else 0
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("secret scan: could not read hook input; allowing", file=sys.stderr)
        print("{}")
        return 0
    ti = (payload.get("tool_input") or payload.get("toolInput")) if isinstance(payload, dict) else None
    for s in strings(ti if ti is not None else payload):
        if scan(s):
            print("BLOCKED by secret scan: content looks like a credential. Use environment variables.", file=sys.stderr)
            return 2
    print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
