"""Property P15 (R24, T7b): crash at EVERY disk operation of every plan from a fixed generator, under the disk model.

AGAINST OUR DISK MODEL, NOT REAL HARDWARE. The model (bones/crashsim.py): file-system changes up to the crash persist in order;
journal bytes written after the last fsync are kept, dropped or cut mid-record; other files written after their last fsync (vault
copies, user files) are kept, truncated or absent; an append can be cut mid-record. Real disks can also reorder writes, tear
sectors and lose directory entries in ways this model does not cover.

The generator is fixed (no randomness except one seeded sample, below):
  * universe U1: 11 actions valid on the standard tree (tests/crash_world.py) covering mkdir, move (file, folder), trash (folder, file,
    symlink), copy and chmod: EVERY valid plan of 1 action;
  * universe U2: 6 of them: EVERY valid ordered plan of 2 actions;
  * 3 actions: a seeded sample (SEED) of valid ordered plans from U2.
For every plan: a crash before each disk operation made by `apply` (including the writes of the pre-plan snapshot, the journal records,
the anchor, the vault copy, every file removal), a crash in the middle of each append at three cut points, and for each crash every
damage variant that makes a difference (journal: keep/drop/cut; other files: keep/truncate/absent).
After each: restart (recovery), no undecided step, journal valid, no litter, undo restores the scope at E3, vault empty, siblings intact.
The counts of plans, crash points and scenarios are printed by the last test so they can be quoted from a run."""
import itertools
import os
import random
import sys
from collections import Counter
from pathlib import Path

import pytest

from bones.actions import validate_plan
from bones.crashsim import applicable_variants, damage
from bones.errors import Rejected
from bones.fsstate import take
from bones.journal import verify_journal
from bones.scope import Scope
from bones.simulate import simulate_plan
from tests.crash_world import build_world, crash_apply, dry_run, litter, restart
from tests.fs_helpers import outside_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
SEED = 20261127
TORN_CUTS = (1, 37, 10 ** 9)          # one byte; mid-record; everything but the final newline
SAMPLE_OF_THREE = 12

U1 = [
    {"op": "mkdir", "path": "archive"}, {"op": "mkdir", "path": "docs/new"},
    {"op": "move", "src": "top.txt", "dst": "docs/top.txt"}, {"op": "move", "src": "docs/a.txt", "dst": "photos/a.txt"},
    {"op": "move", "src": "photos", "dst": "docs/photos"},
    {"op": "trash", "path": "photos"}, {"op": "trash", "path": "docs/b.txt"}, {"op": "trash", "path": "alias"},
    {"op": "copy", "src": "docs/a.txt", "dst": "docs/a-copy.txt"},
    {"op": "chmod", "path": "docs/b.txt", "mode": "0600"}, {"op": "chmod", "path": "top.txt", "mode": "0755"},
]
U2 = [U1[0], U1[2], U1[5], U1[6], U1[8], U1[9]]


def _accepted(actions) -> bool:
    """Is this plan valid on the standard tree (checked with the simulator on a scratch copy)?"""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="bones-p15-gen-") as tmp:
        base = Path(os.path.realpath(tmp))
        build_world(base)
        with Scope(base / "tree") as scope:
            try:
                return simulate_plan(take(scope), validate_plan({"actions": list(actions)})).ok
            except Rejected:
                return False


def fixed_plans() -> list[tuple[str, dict]]:
    plans = [(f"1:{a['op']}:{a.get('path') or a.get('src')}", {"actions": [a]}) for a in U1 if _accepted([a])]
    pairs = [(a, b) for a, b in itertools.product(U2, repeat=2) if _accepted([a, b])]
    plans += [(f"2:{a['op']}:{a.get('path') or a.get('src')}+{b['op']}:{b.get('path') or b.get('src')}", {"actions": [a, b]}) for a, b in pairs]
    triples = [t for t in itertools.product(U2, repeat=3) if _accepted(list(t))]
    sample = random.Random(SEED).sample(triples, min(SAMPLE_OF_THREE, len(triples)))
    plans += [("3:" + "+".join(f"{a['op']}:{a.get('path') or a.get('src')}" for a in t), {"actions": list(t)}) for t in sample]
    return plans


PLANS = fixed_plans()
TALLY: Counter = Counter()


def check_after_crash(base: Path, ops, before, outside, plan_label: str, k: int, torn: int | None, jv: str, dv: str) -> None:
    done = damage(ops, jv, dv)
    context = f"{plan_label}: crash before disk operation {k}{'' if torn is None else f' (append cut after {torn} bytes)'}, journal={jv}, data={dv} {done}"
    TALLY["scenarios"] += 1
    scope, engine = restart(base)
    try:
        assert engine.last_recovery.needs_attention == (), f"{context}: recovery could not decide: {engine.last_recovery.needs_attention}"
        statuses = {p: s.status for p, s in engine.plans().items()}
        assert all(v in ("failed", "applied") for v in statuses.values()), f"{context}: unexpected plan states {statuses}"
        assert verify_journal(str(base / "state")).ok, f"{context}: the journal does not verify"
        assert litter(base) == [] and engine.vault.orphans() == [], f"{context}: litter {litter(base)} {engine.vault.orphans()}"
        result = engine.undo()
        assert result.status in ("undone", "noop"), f"{context}: undo ended {result.status}: {result.reason}"
        assert result.status == "noop" or result.fully_restored, f"{context}: undo reached {result.level}: {result.reason}"
        assert before.diff(take(scope), "E3") == [], f"{context}: scope not restored: {before.diff(take(scope), 'E3')}"
        assert engine.vault.items() == [] and litter(base) == [], f"{context}: vault or litter left over"
        assert outside_state(base) == outside, f"{context}: a sibling folder changed"
    finally:
        engine.close()
        scope.close()


def fresh_crash(tmp_path: Path, plan: dict, k: int, torn: int | None):
    import shutil
    base = tmp_path / f"s{TALLY['crashes']}"
    TALLY["crashes"] += 1
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)
    base.mkdir()
    build_world(base)
    with Scope(base / "tree") as scope0:
        before = take(scope0)
    outside = outside_state(base)
    ops = crash_apply(base, plan, k, torn=torn)
    return base, ops, before, outside


@pytest.mark.parametrize("label,plan", PLANS, ids=[p[0] for p in PLANS])
def test_p15_every_crash_point_of_the_plan_recovers_and_undoes_to_e3(tmp_path, label, plan):
    import shutil
    probe = tmp_path / "probe"
    probe.mkdir()
    build_world(probe)
    trace, count = dry_run(probe, plan)
    shutil.rmtree(probe, ignore_errors=True)
    TALLY["plans"] += 1
    TALLY["points"] += count + 1
    for k in range(count + 1):                                        # k == count: nothing crashes (the plan completed)
        cuts = [None] + (list(TORN_CUTS) if k < count and trace[k] == "append" else [])
        for torn in cuts:
            base, ops, before, outside = fresh_crash(tmp_path, plan, k, torn)
            variants = list(itertools.product(*applicable_variants(ops)))
            assert variants[0] == ("keep", "keep")
            check_after_crash(base, ops, before, outside, label, k, torn, *variants[0])     # the disk exactly as the crash left it
            shutil.rmtree(base, ignore_errors=True)
            for jv, dv in variants[1:]:                                # the same crash, with the unsynced bytes damaged
                base, ops, before, outside = fresh_crash(tmp_path, plan, k, torn)
                check_after_crash(base, ops, before, outside, label, k, torn, jv, dv)
                shutil.rmtree(base, ignore_errors=True)


def test_p15_zz_the_generator_is_what_the_docstring_says():
    """Runs last (name sorts last in this module): prints the counts that can be quoted, and checks the generator's size."""
    kinds = Counter(label.split(":")[0] for label, _ in PLANS)
    print(f"\n[P15] plans: {dict(kinds)}; total {len(PLANS)}; crash points run so far: {TALLY['points']}; scenarios run so far: {TALLY['scenarios']}")
    assert kinds["1"] >= 9 and kinds["2"] >= 20 and kinds["3"] == SAMPLE_OF_THREE, kinds
