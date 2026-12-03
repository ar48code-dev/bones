"""Planted bugs for T15, T20 and T21 (the fuzz harness, the manifest and the linter), on throwaway copies in /tmp
(the repository is never touched).
    python tests/mutation/run_prompt3_mutants.py
KILLED = one of the tests named for that mutant FAILS WITH AN ASSERTION OR A RUNTIME ERROR (a collection error or any other crash is
reported as ERROR? and never counted). Every patch must apply to the current source exactly as often as it declares: a stale patch is
reported, never skipped silently. The headline mutants for `make mutants` are in run_mutants.py; this file covers the new modules."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

LINT, MAN, FUZZ, ENG = "bones/linter.py", "bones/manifest.py", "bones/fuzz.py", "bones/engine.py"
LT, MT, FT = ["tests/unit/test_linter.py"], ["tests/unit/test_manifest.py", "tests/properties/test_p17_state_root_changes_with_every_field.py"], ["tests/unit/test_fuzz.py"]
# (file, old, new, tests, declared count)
# EQUIVALENT MUTANTS, retired on purpose (a mutant no test CAN kill is not a test gap, and the reason is written down):
#   "an empty scope divides by zero": replacing `if total:` with `if True:` in bones/linter.py changes nothing observable. With total == 0
#   the next test is `0 > limit * 0`, which is false, so the division in the message is never reached. The guard stays in the code as an
#   explicit statement of the invariant; the same holds for `if total_bytes:`. Checked by hand: the report for an empty scope is () either way.
MUTANTS: dict[str, tuple] = {
    # --- linter -------------------------------------------------------------------------------------------------------------
    "L1 blast: 'more than' becomes 'at least' for entries": (LINT, "        if changed > limit * total:", "        if changed >= limit * total:", LT, 1),
    "L2 blast: 'more than' becomes 'at least' for bytes": (LINT, "        if lost > limit_b * total_bytes:", "        if lost >= limit_b * total_bytes:", LT, 1),
    "L3 blast: a moved folder counts only itself, not what is inside": (LINT, "return sum(1 for p, e in before.entries.items() if p and p in after.entries and _same(e, after.entries[p]))",
        "return sum(1 for p, e in before.entries.items() if len(p) == 1 and p in after.entries and _same(e, after.entries[p]))", LT, 1),
    "L4 blast: a moved file counts as lost bytes": (LINT, "    return sum(max(0, n - a.get(key, 0)) * key[1] for key, n in b.items())",
        "    return sum(key[1] * n for key, n in b.items() if key not in a or True)", LT, 1),
    "L5 blast: a chmod is not a change": (LINT, "    return (a.kind, a.mode, a.size, a.digest, a.target) == (b.kind, b.mode, b.size, b.digest, b.target)",
        "    return (a.kind, a.size, a.digest, a.target) == (b.kind, b.size, b.digest, b.target)", LT, 1),
    "L7 glob: * crosses a slash (the fnmatch behaviour)": (LINT, "    return j < len(path) and fnmatch.fnmatchcase(path[j], pat[i]) and _match_cached(pat, i + 1, path, j + 1)",
        "    return j < len(path) and fnmatch.fnmatchcase('/'.join(path[j:]) if '*' in pat[i] else path[j], pat[i])", LT, 1),
    "L8 glob: a folder pattern does not cover what is beneath it": (LINT, "    return any(_match(pat, 0, path[:k], 0) for k in range(1, len(path) + 1))",
        "    return _match(pat, 0, path, 0)", LT, 1),
    "L9 glob: matching is by substring": (LINT, "    return any(_match(pat, 0, path[:k], 0) for k in range(1, len(path) + 1))",
        "    return pattern in '/'.join(path)", LT, 1),
    "L10 glob: matching ignores case": (LINT, "fnmatch.fnmatchcase(path[j], pat[i])", "fnmatch.fnmatchcase(path[j].lower(), pat[i].lower())", LT, 1),
    "L11 never-touch: only the source of a move or copy is checked": (LINT, '    for name in ("src", "dst", "path"):\n        rel = getattr(action, name, None)\n        if rel is not None:\n            out.append',
        '    for name in ("src", "path"):\n        rel = getattr(action, name, None)\n        if rel is not None:\n            out.append', LT, 1),
    "L12 never-touch: the raw text is matched, not the resolved path": (LINT, "            out.append((rel, before.resolve(rel, enforce).parts))", "            out.append((rel, tuple(p for p in rel.split('/') if p)))", LT, 1),
    "L13 never-touch: the finding does not block": (LINT, '                findings.append(Finding("L2", "block", (i,),', '                findings.append(Finding("L2", "confirm", (i,),', LT, 1),
    "L14 must-exist: checked against the starting state, not the final one": (LINT, "        if parts in final.entries:\n            continue", "        if parts in initial.entries:\n            continue", LT, 1),
    "L15 must-exist: names the last step instead of the step that removed it": (LINT, "        gone = next(i for i in range(len(plan.actions)) if parts not in states[i + 1].entries)", "        gone = len(plan.actions) - 1", LT, 1),
    "L16 must-exist: a must-exist path missing before the plan is ignored": (LINT, "        if parts not in initial.entries:", "        if False:", LT, 1),
    "L17 must-exist: the finding does not block": (LINT, '        findings.append(Finding("L3", "block", (gone,),', '        findings.append(Finding("L3", "confirm", (gone,),', LT, 1),
    "L18 blocking findings are not listed first": (LINT, "    findings.sort(key=lambda f: (_SEVERITY_ORDER[f.severity], f.rule, f.steps))", "    findings.sort(key=lambda f: (f.rule, f.steps))", LT, 1),
    "L19 engine: a confirmation unblocks a blocking finding": (ENG, "            if report.blocked:\n                raise Rejected(\"R26.blocked_by_lint\", report.explain())",
        "            if report.blocked and not confirmed:\n                raise Rejected(\"R26.blocked_by_lint\", report.explain())", LT, 1),
    "L20 engine: the lint gate runs after the journal is written": (ENG, "        if self.lint_settings is not None:                          # R26: findings that BLOCK",
        "        if False:                          # R26: findings that BLOCK", LT, 1),
    # --- manifest -----------------------------------------------------------------------------------------------------------
    "S1 manifest: fields are joined by ':' and entries end in a newline (both can occur inside names) instead of length-prefixed": (MAN,
        '    return str(len(data)).encode("ascii") + b":" + data', '    return data + b":"', MT, 1),
    "S2 manifest: the mode is not part of the hashed bytes": (MAN, '    out = [DOMAIN, _field(manifest.mode), b"\\n"]', '    out = [DOMAIN, b"\\n"]', MT, 1),
    "S3 manifest: modification times are left out": (MAN, "for x in (e.path, e.kind, e.size, e.mode, e.mtime_ns, e.detail))", "for x in (e.path, e.kind, e.size, e.mode, e.detail))", MT, 1),
    "S4 manifest: permission bits are left out": (MAN, "for x in (e.path, e.kind, e.size, e.mode, e.mtime_ns, e.detail))", "for x in (e.path, e.kind, e.size, e.mtime_ns, e.detail))", MT, 1),
    "S5 manifest: a directory carries its size": (MAN, 'entries.append(ManifestEntry(path, "dir", None, stat.S_IMODE(st.st_mode), st.st_mtime_ns, None))',
        'entries.append(ManifestEntry(path, "dir", st.st_size, stat.S_IMODE(st.st_mode), st.st_mtime_ns, None))', MT, 1),
    "S6 manifest: entries are not sorted": (MAN, "    entries.sort(key=lambda e: os.fsencode(e.path))\n    return Manifest(mode, tuple(entries))", "    return Manifest(mode, tuple(entries))", MT, 1),
    "S7 manifest: stat mode hashes everything (no saving, no limit)": (MAN, "        if mode == \"stat\" and not _covered(parts, wanted):\n            continue\n", "", MT, 1),
    "S8 manifest: the entry cap does not count the root": (MAN, "            if len(rows) + 1 >= limits.max_entries:", "            if len(rows) >= limits.max_entries:", MT, 1),
    "S9 manifest: the byte cap is checked after hashing": (MAN, "    if pending_bytes > limits.max_hash_bytes:", "    if False:", MT, 1),
    "S10 manifest: the cache key ignores the size": (MAN, "(st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)", "(st.st_dev, st.st_ino, 0, st.st_mtime_ns)", MT, 3),
    "S11 manifest: a symlink is followed": (MAN, "                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)", "                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=True)", MT, 1),
    # --- fuzz harness -------------------------------------------------------------------------------------------------------
    "Z1 fuzz: undo is not compared with the original at E3": (FUZZ, '            _expect(not before.diff(take(world.scope), "E3"), "the tree differs from the original after undo")\n', "", FT, 1),
    "Z2 fuzz: the user's edit is not checked for survival": (FUZZ, '            _expect(kept == note, f"the user\'s edit of {rel_of(target)!r} was overwritten by undo")\n', "", FT, 1),
    "Z3 fuzz: a tampered journal is not verified": (FUZZ, "        detected = not verify_journal(copy).ok", "        detected = True", FT, 1),
    "Z4 fuzz: nothing outside the scope is compared": (FUZZ, "        if world.outside_digest() != before_outside:\n            stats[\"outside_changed\"] = 1\n            raise _Fail(f\"attack {attack.name!r}: something OUTSIDE the scope changed\")\n", "", FT, 1),
    "Z5 fuzz: a failure is reported as a pass": (FUZZ, '        return TrialResult(key, "fail", _steady(str(why))[:300])', '        return TrialResult(key, "pass", _steady(str(why))[:300])', FT, 1),
    "Z6 fuzz: the exit code ignores failures": (FUZZ, "    return 0 if card[\"ok\"] else 1", "    return 0", FT, 1),
}


def main() -> int:
    only = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else None
    killed = ran = 0
    problems: list[str] = []
    for label, (path, old, new, tests, count) in MUTANTS.items():
        if only and label.split(" ")[0] not in only:
            continue
        ran += 1
        work = tempfile.mkdtemp(prefix="bones-p3-mutant-")
        try:
            for folder in ("bones", "tests"):
                shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
            target = os.path.join(work, path)
            source = open(target, encoding="utf-8").read()
            if source.count(old) != count:
                print(f"STALE PATCH ({source.count(old)} matches, declared {count}): {label}")
                problems.append(label + " (stale patch)")
                continue
            open(target, "w", encoding="utf-8").write(source.replace(old, new))
            code, reason = run_tests(work, tests, [])
            status = "KILLED" if (code == 1 and reason) else ("ERROR?" if code else "SURVIVED")
            killed += status == "KILLED"
            if status != "KILLED":
                problems.append(f"{label} ({status})")
            print(f"{status:8} {label}", flush=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    print(f"\nkilled: {killed} of {ran}")
    for p in problems:
        print(f"NOT KILLED: {p}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
