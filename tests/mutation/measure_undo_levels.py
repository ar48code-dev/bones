"""Measure, on random trees and random valid plans, how many undos restore the scope at E3, E2, E1 or not at all.

    python tests/mutation/measure_undo_levels.py --trials 400 --seed 20261127

Run from the root of a copy of the repository (the mutation runner does this on a throwaway copy with one patch applied).
Every trial: a seeded random tree (folders, files with random content and modes, a symlink), a random plan of 1 to 4 steps
that the simulator accepts, apply, undo, and the level the engine reports after re-reading the whole scope.
The reported level is also re-measured independently against the pre-plan snapshot; a disagreement is counted separately.
Numbers printed are the result of this run; nothing here is hard-coded. Standard library plus the repository's `bones`."""
from __future__ import annotations

import argparse
import itertools
import os
import random
import sys
import tempfile
from collections import Counter

sys.path.insert(0, os.getcwd())

from bones.actions import Chmod, Copy, Mkdir, Move, Trash  # noqa: E402
from bones.engine import Engine  # noqa: E402
from bones.errors import Rejected  # noqa: E402
from bones.fsstate import take  # noqa: E402
from bones.scope import Scope  # noqa: E402
from bones.simulate import simulate_step  # noqa: E402

NAMES = ["a", "b", "c", "notes.txt", "photo.jpg", "x.bin", "archive", "tmp", "d1", "d2"]


def build_tree(rng: random.Random, root: str) -> None:
    folders = [""]
    for _ in range(rng.randint(2, 6)):
        parent = rng.choice(folders)
        name = rng.choice(NAMES)
        path = os.path.join(root, parent, name)
        if not os.path.lexists(path):
            os.mkdir(path)
            os.chmod(path, rng.choice([0o755, 0o755, 0o700]))
            folders.append(os.path.join(parent, name))
    for _ in range(rng.randint(2, 8)):
        parent = rng.choice(folders)
        path = os.path.join(root, parent, rng.choice(NAMES) + rng.choice(["", ".txt", ".md"]))
        if not os.path.lexists(path):
            with open(path, "wb") as handle:
                handle.write(rng.randbytes(rng.randint(0, 40)))
            os.chmod(path, rng.choice([0o644, 0o600, 0o755, 0o640]))
    if rng.random() < 0.5:
        os.symlink("a", os.path.join(root, "link"))
    for path, _, _ in os.walk(root):  # distinct old modification times, so a restore cannot be an accident of the clock
        ns = rng.randint(1_000_000_000, 1_700_000_000) * 10 ** 9 + rng.randint(0, 999_999_999)
        os.utime(path, ns=(ns, ns))


def draw_plan(rng: random.Random, snapshot) -> list:
    steps, state = [], snapshot
    paths = ["/".join(p) for p in snapshot.entries if p]
    files = ["/".join(p) for p, e in snapshot.entries.items() if p and e.kind == "file"]
    folders = [""] + ["/".join(p) for p, e in snapshot.entries.items() if p and e.kind == "dir"]
    for _ in range(rng.randint(1, 4)):
        def dest():
            folder = rng.choice(folders)
            return (folder + "/" if folder else "") + rng.choice(NAMES) + str(rng.randint(0, 99))
        choice = rng.choice(["move", "mkdir", "trash", "copy", "chmod"])
        if choice == "move" and paths:
            action = Move(rng.choice(paths), dest())
        elif choice == "mkdir":
            action = Mkdir(dest())
        elif choice == "trash" and paths:
            action = Trash(rng.choice(paths))
        elif choice == "copy" and files:
            action = Copy(rng.choice(files), dest())
        elif choice == "chmod" and files:
            action = Chmod(rng.choice(files), rng.choice(["0600", "0644", "0755"]))
        else:
            continue
        try:
            state = simulate_step(state, action, umask=0o022, enforce_permissions=True)
        except Rejected:
            continue
        steps.append(action)
    return steps


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=400)
    parser.add_argument("--seed", type=int, default=20261127)
    args = parser.parse_args()
    levels: Counter = Counter()
    disagreements = trials_with_plans = 0
    old_umask = os.umask(0o022)
    try:
        for trial in range(args.trials):
            rng = random.Random(args.seed * 1_000_003 + trial)
            with tempfile.TemporaryDirectory(prefix="bones-measure-") as tmp:
                base = os.path.realpath(tmp)
                root = os.path.join(base, "tree")
                os.mkdir(root)
                build_tree(rng, root)
                scope = Scope(root)
                engine = Engine(scope, os.path.join(base, "state"), ids=(lambda n=itertools.count(1): f"{next(n):032x}"),
                                clock=itertools.count(2 * 10 ** 18, 1000).__next__)
                before = take(scope)
                actions = draw_plan(rng, before)
                if not actions:
                    engine.close()
                    scope.close()
                    continue
                trials_with_plans += 1
                result = engine.apply({"actions": [a.to_dict() for a in actions]})
                if result.status != "applied":
                    levels["apply failed"] += 1
                else:
                    undone = engine.undo()
                    measured = before.achieved_level(take(scope))
                    levels[undone.level or "none"] += 1
                    disagreements += undone.level != measured
                engine.close()
                scope.close()
    finally:
        os.umask(old_umask)
    print(f"seed={args.seed} trials_requested={args.trials} trials_with_a_valid_plan={trials_with_plans}")
    for level in ("E3", "E2", "E1", "none", "apply failed"):
        print(f"  undo restored at {level:>12}: {levels[level]} of {trials_with_plans}")
    print(f"  engine-reported level differed from the independent measurement: {disagreements}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
