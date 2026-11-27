#!/usr/bin/env python3
"""Kiro PreToolUse hook (write). Blocks writes whose content looks like a secret. Exit 2 = block. Also usable as: secret_scan.py FILE..."""
import json, re, sys
PAT = [r"PAYPAL_CLIENT_SECRET\s*=\s*['\"]?[A-Za-z0-9_\-]{16,}", r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", r"AKIA[0-9A-Z]{16}", r"(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-/+=]{20,}['\"]"]
def scan(text): return [p for p in PAT if re.search(p, text or "", re.I)]
def main():
    if len(sys.argv) > 1:
        bad = [(f, scan(open(f, errors="ignore").read())) for f in sys.argv[1:]]; bad = [b for b in bad if b[1]]
        for f, ps in bad: print(f"possible secret in {f}", file=sys.stderr)
        return 2 if bad else 0
    try: p = json.load(sys.stdin)
    except Exception: print("secret scan: could not read hook input; allowing", file=sys.stderr); return 0
    ti = p.get("tool_input") or p.get("toolInput") or {}; text = " ".join(str(ti.get(k, "")) for k in ("content", "text", "file_text", "new_str", "newStr", "fileText"))
    if scan(text): print("BLOCKED by secret scan: content looks like a credential. Use environment variables.", file=sys.stderr); return 2
    return 0
if __name__ == "__main__": sys.exit(main())
