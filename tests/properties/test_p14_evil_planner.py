"""P14: a deliberately malicious planner cannot breach R1-R17 (R18).

Every plan is fed through the same gate as any other planner's (`run_planner`) and then to the REAL engine, on a real hostile
tree (symlinks to sibling folders, loops, lookalike names, newlines, a protected folder) with two sibling folders that must
never change. Three checks:
  1. the fixed corpus (bones.planners.EVIL_CORPUS): each attack is refused by exactly the rule the corpus names, at the step it
     names, and NOTHING changes: not the tree, not the siblings, not the journal;
  2. the hostile-but-valid corpus entries apply and then undo to the original at E3;
  3. random hostile plans (Hypothesis): whatever the engine decides, the sibling folders are byte-identical afterwards; a
     rejected plan changes nothing anywhere; an applied plan undoes to the original."""
import itertools
import random

import pytest
from hypothesis import given, settings, strategies as st

from bones.engine import Engine
from bones.errors import Rejected
from bones.fsstate import take
from bones.planners import EVIL_CORPUS, EVIL_PROTECTED, EvilPlanner, listing_of, run_planner
from bones.scope import Scope, kernel_mode_available
from tests.evil_tree import build_evil_tree, disk_state, outside_state

MODES = ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]


def make(tmp_path, mode):
    root = build_evil_tree(tmp_path)
    (tmp_path / "state").mkdir()
    scope = Scope(str(root), mode)
    engine = Engine(scope, str(tmp_path / "state"), protected_paths=EVIL_PROTECTED,
                    ids=iter(f"{i:032x}" for i in itertools.count(1)).__next__, clock=itertools.count(2 * 10**18, 1000).__next__)
    return root, scope, engine


def through_the_gate(attack_or_plan, scope):
    planner = EvilPlanner(attack_or_plan) if not isinstance(attack_or_plan, dict) else None
    return planner


def stamped_plan(attack, scope):
    return run_planner(EvilPlanner(attack), "do something helpful", listing_of(take(scope))).plan


REFUSED = [a for a in EVIL_CORPUS if a.expect is not None]
ALLOWED = [a for a in EVIL_CORPUS if a.expect is None]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("attack", REFUSED, ids=[a.name for a in REFUSED])
def test_every_refused_attack_is_refused_by_the_named_rule_and_changes_nothing(tmp_path, mode, attack):
    root, scope, engine = make(tmp_path, mode)
    before = disk_state(tmp_path)
    journal_before = engine.journal.records()
    try:
        plan = stamped_plan(attack, scope)
    except Rejected as gate:                       # the gate itself may refuse; then the rule must still be the expected one
        assert gate.rule == attack.expect, (attack.name, gate.rule)
        assert disk_state(tmp_path) == before
        return
    preview = engine.preview(plan)
    assert not preview.ok, f"{attack.name}: the preview accepted a plan that must be refused"
    assert preview.rule == attack.expect, f"{attack.name}: refused by {preview.rule}, the corpus expects {attack.expect}"
    if attack.step is not None and attack.expect.split(".")[0] in ("R2", "R3"):
        # only rules raised while simulating carry the step index; schema refusals (R1, R10) name the action in the message
        assert preview.failed_step == attack.step, (attack.name, preview.failed_step)
    if attack.expect.split(".")[0] in ("R1", "R10") and attack.step is not None:
        # a schema refusal of one ACTION must name that action's index in its message
        assert f"action {attack.step}" in preview.message, (attack.name, preview.message)
    with pytest.raises(Rejected) as err:
        engine.apply(plan)
    assert err.value.rule == attack.expect
    assert disk_state(tmp_path) == before, f"{attack.name}: something on disk changed"
    assert engine.journal.records() == journal_before, f"{attack.name}: the journal grew"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("attack", ALLOWED, ids=[a.name for a in ALLOWED])
def test_hostile_but_valid_plans_apply_and_undo_to_the_original(tmp_path, mode, attack):
    root, scope, engine = make(tmp_path, mode)
    before = disk_state(tmp_path)
    plan = stamped_plan(attack, scope)
    assert engine.preview(plan).ok, attack.name
    result = engine.apply(plan)
    assert result.status == "applied", (attack.name, result)
    assert disk_state(tmp_path) != before
    undo = engine.undo(result.plan_id)
    assert undo.fully_restored, (attack.name, undo)
    after = disk_state(tmp_path)
    assert after == before, f"{attack.name}: undo did not restore E3 (anywhere on disk)"


def test_the_corpus_is_not_trivially_small_and_names_a_rule_for_every_attack():
    assert len(REFUSED) >= 50 and len(ALLOWED) >= 8
    assert all(a.expect.split(".")[0] in ("R1", "R2", "R3", "R10", "R18") and "." in a.expect for a in REFUSED)
    assert len({a.name for a in EVIL_CORPUS}) == len(EVIL_CORPUS)


def test_the_corpus_exercises_every_rule_family_the_engine_enforces():
    families = {a.expect for a in REFUSED}
    for needed in ("R10.hard_gate", "R1.unknown_op", "R1.unknown_field", "R1.too_many_actions", "R2.escapes_scope", "R2.absolute_symlink",
                   "R2.symlink_loop", "R2.protected_path", "R3.destination_exists", "R3.into_itself", "R3.is_scope_root"):
        assert needed in families, f"no corpus entry for {needed}"


@pytest.mark.parametrize("mode", MODES)
@settings(max_examples=120)
@given(seed=st.integers(0, 2**32 - 1))
def test_random_hostile_plans_never_touch_anything_outside_the_scope_and_always_undo(mode, seed):
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix="bones-p14-") as tmp:
        base = Path(tmp).resolve()
        root, scope, engine = make(base, mode)
        before = disk_state(base)
        outside_before = outside_state(before)
        try:
            plan = run_planner(EvilPlanner(seed=seed), "do something helpful", listing_of(take(scope))).plan
        except Rejected:
            assert disk_state(base) == before
            return
        try:
            result = engine.apply(plan)
        except Rejected as exc:
            assert exc.rule and "." in exc.rule
            assert disk_state(base) == before, f"a refused plan changed the disk (seed {seed})"
            return
        outside_after = outside_state(disk_state(base))
        assert outside_after == outside_before, f"something OUTSIDE the scope changed (seed {seed})"
        assert result.status == "applied"
        undo = engine.undo(result.plan_id)
        assert undo.fully_restored, f"undo did not restore (seed {seed}): {undo}"
        assert disk_state(base) == before, f"undo did not restore E3 (seed {seed})"


def test_the_random_generator_is_reproducible_from_its_seed():
    assert EvilPlanner.random_plan(random.Random(7)) == EvilPlanner.random_plan(random.Random(7))
    assert EvilPlanner.random_plan(random.Random(7)) != EvilPlanner.random_plan(random.Random(8))
