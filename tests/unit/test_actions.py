"""T1: the closed action set, the two axes per action (R16), and rejection rules (R1, R10)."""
import copy

import pytest
from jsonschema import Draft202012Validator

from bones.actions import (
    CHMOD_MODES, MAX_ACTIONS, OPS, REGISTRY, Chmod, Control, Copy, Mkdir, Move, RiskBadge, Trash,
    plan_schema, validate_plan,
)
from bones.errors import Rejected

VALID = {
    "move": {"op": "move", "src": "a.txt", "dst": "docs/a.txt"},
    "mkdir": {"op": "mkdir", "path": "docs"},
    "trash": {"op": "trash", "path": "old.txt"},
    "copy": {"op": "copy", "src": "a.txt", "dst": "b.txt"},
    "chmod": {"op": "chmod", "path": "run.sh", "mode": "0755"},
}


def plan_of(*actions, **meta):
    return {"actions": list(actions), **meta}


def rule_of(plan, **kw):
    with pytest.raises(Rejected) as e:
        validate_plan(plan, **kw)
    assert e.value.rule, "every rejection names its rule"
    return e.value.rule


def test_the_closed_set_is_exactly_five_ops():
    assert OPS == {"move", "mkdir", "trash", "copy", "chmod"}
    assert set(VALID) == OPS


@pytest.mark.parametrize("op", sorted(VALID))
def test_each_valid_action_is_accepted_and_typed(op):
    plan = validate_plan(plan_of(VALID[op]))
    assert plan.actions[0].op == op
    assert plan.actions[0].to_dict() == VALID[op]


def test_typed_classes():
    plan = validate_plan(plan_of(*VALID.values()))
    assert [type(a) for a in plan.actions] == [Move, Mkdir, Trash, Copy, Chmod]
    assert plan.actions[4].mode_int == 0o755


@pytest.mark.parametrize("op", sorted(VALID))
def test_every_action_declares_a_control_and_a_badge(op):
    spec = REGISTRY[op]
    assert isinstance(spec.control, Control) and isinstance(spec.risk_badge, RiskBadge)
    action = validate_plan(plan_of(VALID[op])).actions[0]
    assert action.control is spec.control and action.risk_badge is spec.risk_badge


def test_v1_actions_are_journaled_and_fully_reversible():
    assert {s.control for s in REGISTRY.values()} == {Control.JOURNAL_UNDO}
    assert {s.risk_badge for s in REGISTRY.values()} == {RiskBadge.FULLY_REVERSIBLE}


def test_no_registered_action_is_hard_gate():
    assert all(s.control is not Control.HARD_GATE for s in REGISTRY.values())


def test_a_hard_gate_spec_cannot_be_created():
    from bones.actions import ActionSpec
    with pytest.raises(ValueError):
        ActionSpec("shell", Control.HARD_GATE, RiskBadge.NO_UNDO, ("command",), {})


def test_plan_badge_is_the_worst_action_badge():
    plan = validate_plan(plan_of(VALID["mkdir"]))
    assert plan.risk_badge is RiskBadge.FULLY_REVERSIBLE
    assert plan.controls == (Control.JOURNAL_UNDO,)


@pytest.mark.parametrize("op", ["shell", "bash", "rm", "delete", "permanent_delete", "network_write", "http_post", "SHELL", " Shell "])
def test_hard_gate_operations_are_not_expressible(op):
    assert rule_of(plan_of({"op": op, "command": "x"})) == "R10.hard_gate"


@pytest.mark.parametrize("op", ["change_setting", "launch_app", "install_package", "Move", "MOVE", "move ", "", "mv", "authorize_payment"])
def test_cut_and_unknown_ops_are_rejected(op):
    assert rule_of(plan_of({"op": op, "src": "a", "dst": "b"})) == "R1.unknown_op"


@pytest.mark.parametrize("op", [None, 1, 1.5, True, ["move"], {"op": "move"}])
def test_op_must_be_a_string(op):
    assert rule_of(plan_of({"op": op})) == "R1.unknown_op"


@pytest.mark.parametrize("extra", ["control", "risk_badge", "force", "recursive", "cmd", "extra"])
def test_unknown_fields_on_an_action_are_rejected(extra):
    action = dict(VALID["move"], **{extra: "x"})
    assert rule_of(plan_of(action)) == "R1.unknown_field"


def test_a_planner_cannot_choose_its_own_control():
    action = dict(VALID["move"], control="JOURNAL_UNDO", risk_badge="FULLY_REVERSIBLE")
    assert rule_of(plan_of(action)) == "R1.unknown_field"


def test_unknown_field_on_the_plan_is_rejected():
    assert rule_of(plan_of(VALID["mkdir"], approved=True)) == "R1.unknown_field"


@pytest.mark.parametrize("op,field", [("move", "dst"), ("mkdir", "path"), ("chmod", "mode"), ("copy", "src")])
def test_missing_field_is_rejected(op, field):
    action = {k: v for k, v in VALID[op].items() if k != field}
    assert rule_of(plan_of(action)) == "R1.missing_field"


@pytest.mark.parametrize("value", [1, None, ["a"], {"a": 1}, True, "", "a\x00b", "x" * 4097])
def test_path_fields_must_be_short_non_empty_strings_without_nul(value):
    assert rule_of(plan_of({"op": "mkdir", "path": value})) == "R1.bad_field"


@pytest.mark.parametrize("mode", ["0600", "0644", "0755"])
def test_the_three_allowed_chmod_modes(mode):
    assert validate_plan(plan_of({"op": "chmod", "path": "f", "mode": mode})).actions[0].mode == mode


@pytest.mark.parametrize("mode", ["0777", "777", "0000", "0o644", 420, 0o644, "644", "4755", "", None, "0600 ", "0666"])
def test_other_chmod_modes_are_rejected(mode):
    assert rule_of(plan_of({"op": "chmod", "path": "f", "mode": mode})) == "R1.bad_field"


def test_chmod_mode_list_is_exactly_the_contract():
    assert CHMOD_MODES == ("0600", "0644", "0755")


@pytest.mark.parametrize("plan", [None, [], "plan", 3, [VALID["mkdir"]]])
def test_a_plan_must_be_an_object(plan):
    assert rule_of(plan) == "R1.plan_shape"


@pytest.mark.parametrize("actions", [None, "mkdir", {"op": "mkdir"}, 1])
def test_actions_must_be_a_list(actions):
    assert rule_of({"actions": actions}) == "R1.plan_shape"


def test_missing_actions_key_is_rejected():
    assert rule_of({}) == "R1.plan_shape"


def test_empty_plan_is_rejected():
    assert rule_of(plan_of()) == "R1.empty_plan"


def test_oversized_plan_is_rejected_before_any_action_is_looked_at():
    # the actions are garbage on purpose: the size check must come first
    assert rule_of({"actions": [None] * (MAX_ACTIONS + 1)}) == "R1.too_many_actions"


def test_the_limit_itself_is_accepted_and_one_more_is_not():
    ok = plan_of(*[dict(VALID["mkdir"], path=f"d{i}") for i in range(MAX_ACTIONS)])
    assert len(validate_plan(ok).actions) == MAX_ACTIONS
    ok["actions"].append(VALID["mkdir"])
    assert rule_of(ok) == "R1.too_many_actions"


def test_max_actions_can_be_lowered():
    assert rule_of(plan_of(VALID["mkdir"], VALID["mkdir"]), max_actions=1) == "R1.too_many_actions"


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, None])
def test_max_actions_itself_is_validated(bad):
    with pytest.raises(ValueError):
        validate_plan(plan_of(VALID["mkdir"]), max_actions=bad)


def test_plan_metadata_is_optional_and_type_checked():
    plan = validate_plan(plan_of(VALID["mkdir"], plan_id="p1", intent="tidy", planner="rules", created_at="2026-11-30"))
    assert (plan.plan_id, plan.intent, plan.planner, plan.created_at) == ("p1", "tidy", "rules", "2026-11-30")
    assert plan.to_dict()["intent"] == "tidy"
    assert rule_of(plan_of(VALID["mkdir"], intent=5)) == "R1.bad_field"
    assert rule_of(plan_of(VALID["mkdir"], intent="x" * 1001)) == "R1.bad_field"


def test_validation_does_not_modify_its_input():
    plan = plan_of(*VALID.values(), intent="x")
    before = copy.deepcopy(plan)
    validate_plan(plan)
    assert plan == before


def test_exported_schema_is_valid_and_agrees_on_valid_and_invalid_plans():
    validator = Draft202012Validator(plan_schema())
    assert validator.is_valid(plan_of(*VALID.values()))
    for bad in (plan_of(), plan_of({"op": "shell", "command": "ls"}), plan_of(dict(VALID["move"], extra=1)),
                plan_of({"op": "chmod", "path": "f", "mode": "0777"}), {"actions": []}, {}):
        assert not validator.is_valid(bad)


def test_every_op_in_the_exported_schema_is_in_the_registry():
    consts = {branch["properties"]["op"]["const"] for branch in plan_schema()["properties"]["actions"]["items"]["oneOf"]}
    assert consts == OPS
