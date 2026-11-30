#!/usr/bin/env python3
"""Kiro PreToolUse hook (shell). Reads the tool call as JSON on stdin.
Allow: print {} on stdout, exit 0. Block: reason on stderr, exit 2.
Fails OPEN on unreadable input (a payload-format change must not block all work) and says so on stderr.

This is a convenience filter that catches common accidents. It is NOT a security boundary.

Deletion of the filesystem root, the home directory, a top-level system directory or a bare glob is detected
by tokenizing the command (shlex) and normalizing each rm target, so `rm -rf /*`, `rm -fr ~/*`,
`rm -r -f "$HOME"/`, `sudo rm -rf //` and `bash -c 'rm -rf /'` are all caught. Not covered: commands built
at run time (variables, command substitution, scripts written to disk first). Known false positives: a
command whose text merely contains a blocked word (for example `sudo` inside a heredoc or an echo) is blocked."""
import json, re, shlex, sys

BAD = [r"\bsudo\b", r"\bmkfs\b", r"\bdd\s+if=",
       r"\bcurl\b[^|]*\|\s*(ba)?sh", r"\bwget\b[^|]*\|\s*(ba)?sh", r"\bchmod\s+-R\s+777\b", r">\s*/dev/sd",
       r"\bgit\s+push\s+(-f|--force)", r"\bgit\s+reset\s+--hard\s+origin"]

HOME_FORMS = {"~", "$HOME", "${HOME}"}
SYSTEM_DIRS = {"/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt", "/proc", "/root", "/sbin",
               "/srv", "/sys", "/usr", "/var"}
_SUFFIX = re.compile(r"(/\*|/\.\*|/\.|/)+$")
_MAX_DEPTH = 3


def strings(value):
    """Yield every string found anywhere inside a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def command_text(payload) -> str:
    ti = (payload.get("tool_input") or payload.get("toolInput")) if isinstance(payload, dict) else None
    if isinstance(ti, dict) and isinstance(ti.get("command"), str):
        return ti["command"]
    return "\n".join(strings(ti if ti is not None else payload))


def dangerous_target(target: str, recursive: bool):
    """Return a reason if deleting `target` is root/home/system-wide, else None."""
    t = re.sub(r"/+", "/", target)
    base = _SUFFIX.sub("", t)
    if t.startswith("/") and base == "":
        return "the filesystem root"
    if base in HOME_FORMS:
        return "the home directory"
    if re.fullmatch(r"(\$HOME|\$\{HOME\}|~)/\.\.?", t):
        return "the home directory"
    if base in SYSTEM_DIRS:
        return f"system directory {base}"
    if recursive and t in {"*", ".*", ".", "..", "./*", "../*"}:
        return f"the glob {t}"
    return None


def _segments(text: str):
    """Split a command line into lists of tokens, one list per simple command."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes: fall back to whitespace splitting
        tokens = [t.strip("'\"") for t in text.split()]
    seg = []
    for tok in tokens:
        if tok and set(tok) <= set(";&|()<>"):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)
    if seg:
        yield seg


def check_rm_and_find(text: str, depth: int = 0):
    for seg in _segments(text):
        if depth < _MAX_DEPTH:
            for tok in seg:  # bash -c 'rm -rf /'
                if " " in tok and re.search(r"\b(rm|find)\b", tok):
                    inner = check_rm_and_find(tok, depth + 1)
                    if inner:
                        return inner
        for i, tok in enumerate(seg):
            name = tok.lstrip("\\").rsplit("/", 1)[-1]
            rest = seg[i + 1:]
            if name == "rm":
                recursive, targets, opts_done = False, [], False
                for a in rest:
                    if not opts_done and a == "--":
                        opts_done = True
                    elif not opts_done and a.startswith("--"):
                        recursive = recursive or a == "--recursive"
                    elif not opts_done and a.startswith("-") and len(a) > 1:
                        recursive = recursive or any(c in "rR" for c in a[1:])
                    else:
                        targets.append(a)
                for t in targets:
                    why = dangerous_target(t, recursive)
                    if why:
                        return f"rm of {why} ({t})"
            elif name == "find" and "-delete" in rest:
                starts = []
                for a in rest:
                    if a.startswith("-") or a in ("(", "!"):
                        break
                    starts.append(a)
                for t in starts:
                    why = dangerous_target(t, False)
                    if why:
                        return f"find -delete on {why} ({t})"
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("shell guard: could not read hook input; allowing", file=sys.stderr)
        print("{}")
        return 0
    text = command_text(payload)
    why = check_rm_and_find(text)
    if why:
        print(f"BLOCKED by shell guard: {why} :: {text[:120]}", file=sys.stderr)
        return 2
    for pat in BAD:
        if re.search(pat, text):
            print(f"BLOCKED by shell guard: matches /{pat}/ :: {text[:120]}", file=sys.stderr)
            return 2
    print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
