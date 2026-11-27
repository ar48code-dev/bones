#!/usr/bin/env python3
"""Kiro PreToolUse hook (shell). Reads the tool call as JSON on stdin; exit code 2 blocks it and prints the reason to stderr.
Fails OPEN on unreadable input (so a payload-format change never blocks all work) and says so on stderr."""
import json, re, sys
BAD = [r"\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME|\*)(\s|$)", r"\bsudo\b", r"\bmkfs\b", r"\bdd\s+if=", r"\bcurl\b[^|]*\|\s*(ba)?sh", r"\bwget\b[^|]*\|\s*(ba)?sh", r"\bchmod\s+-R\s+777\b", r">\s*/dev/sd", r"\bgit\s+push\s+(-f|--force)", r"\bgit\s+reset\s+--hard\s+origin"]
def command(p):
    ti = p.get("tool_input") or p.get("toolInput") or {}
    return ti.get("command") or ti.get("cmd") or ""
def main():
    try: p = json.load(sys.stdin)
    except Exception: print("shell guard: could not read hook input; allowing", file=sys.stderr); return 0
    c = command(p)
    for pat in BAD:
        if re.search(pat, c): print(f"BLOCKED by shell guard: matches /{pat}/ :: {c[:120]}", file=sys.stderr); return 2
    return 0
if __name__ == "__main__": sys.exit(main())
