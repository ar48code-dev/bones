"""Planted durability bugs for the exhaustive crash tests (T7b), on throwaway copies in /tmp (the repository is never touched).

    python tests/mutation/run_p15_mutants.py

Each mutant is one exact text replacement. It is killed only if P15 (restricted here to four plans that exercise a folder, a trash,
a copy and a trash-then-copy, so that a run takes minutes) FAILS WITH AN ASSERTION OR A RUNTIME ERROR; anything else is reported as
ERROR and not counted. AGAINST OUR DISK MODEL, NOT REAL HARDWARE. T19 generalises this runner into `make mutants`."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

SUBSET = "1:mkdir:archive or 1:trash:photos or 1:copy:docs/a.txt or 2:trash:photos+copy:docs/a.txt"
ENGINE, JOURNAL, IOOPS, VAULT = "bones/engine.py", "bones/journal.py", "bones/ioops.py", "bones/vault.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "D1 journal records are not fsynced": (JOURNAL,
        "            self._ops.append(self._fd, line)\n            self._ops.fsync(self._fd)\n", "            self._ops.append(self._fd, line)\n"),
    "D2 copied files (vault copies, user copies) are not fsynced": (IOOPS,
        "                self.utime_fd(fd_out, src.st_mtime_ns)\n                self.fsync(fd_out)\n", "                self.utime_fd(fd_out, src.st_mtime_ns)\n"),
    "D3 the pre-plan snapshot file is not fsynced": (ENGINE,
        '        self.ops.write_atomic(os.path.join(self.snapshot_dir, f"{plan_id}.pre.json"), pre)   # durable BEFORE plan_begin\n',
        '        _tmp = os.path.join(self.snapshot_dir, f"{plan_id}.pre.json.tmp")\n        _fd = self.ops.open_trunc(_tmp)\n'
        '        self.ops.append(_fd, pre)\n        os.close(_fd)\n        self.ops.rename_path(_tmp, os.path.join(self.snapshot_dir, f"{plan_id}.pre.json"))\n'),
    "D4 the intent record is written after the effect": (ENGINE,
        '            self.journal.append("intent", prepared)                  # inverse information is durable before the effect\n'
        '            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n'
        '                return self._fail(plan_id, index, done, exc)\n',
        '            try:\n                post = self._effect(action, prepared)\n            except (OSError, Rejected, Conflict) as exc:\n'
        '                return self._fail(plan_id, index, done, exc)\n            self.journal.append("intent", prepared)\n'),
    "D5 the journal anchor is written before the record is fsynced": (JOURNAL,
        "        try:\n            self._ops.append(self._fd, line)\n            self._ops.fsync(self._fd)\n        except BaseException:\n            self._broken = True\n            raise\n        self._count, self._head = self._count + 1, record.hash\n        self._write_anchor()\n",
        "        self._count, self._head = self._count + 1, record.hash\n        self._write_anchor()\n        try:\n            self._ops.append(self._fd, line)\n            self._ops.fsync(self._fd)\n        except BaseException:\n            self._broken = True\n            raise\n"),
    "D6 recovery does not remove half-written vault copies": (ENGINE, "        for item_id in self.vault.remove_orphans():", "        for item_id in []:"),
    "D7 recovery does not restore folder mtimes when it discards a step": (ENGINE,
        "            self._restore_touched_mtimes(d[\"touched_dirs\"])\n            action = \"discarded\"", "            action = \"discarded\""),
    "D8 recovery does not remove a partial copy": (ENGINE,
        "                self.ops.remove_tree_at(parent, dst[-1])      # the destination was free before this step, so this is our partial copy\n", "                pass\n"),
    "D9 recovery does not repair a torn journal tail": (ENGINE,
        "        if self.journal.torn_tail or self.journal.verify().unanchored or self.journal._broken:", "        if False:"),
}


def main() -> int:
    target = ["tests/properties/test_p15_exhaustive_crash_points.py"]
    killed = 0
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-p15-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        code, reason = run_tests(work, target, ["-k", SUBSET])
        import run_engine_mutants as shared
        shown = next((l.strip() for l in shared.LAST_OUTPUT.splitlines() if l.startswith("E ") and any(m in l for m in ("Error", "errors."))), reason)
        reason = shown if code else reason
        status = "KILLED" if (code != 0 and reason) else ("ERROR?" if code else "SURVIVED")
        killed += status == "KILLED"
        print(f"{status:8} {label}\n         {reason[:200]}", flush=True)
    print(f"\nkilled by P15 on the four-plan subset: {killed} of {len(MUTANTS)}")
    shutil.rmtree("/tmp/bones-p15-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
