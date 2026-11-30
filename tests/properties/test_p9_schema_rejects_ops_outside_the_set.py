"""Property P9 (R1, R10): the schema rejects every op that is not in the closed set.

Generated ops include arbitrary text, near-misses of real ops (case, spacing, Unicode lookalikes), names of
HARD_GATE operations, and non-string JSON values. For each, both the validator and the exported JSON schema must refuse
the plan, the rejection must name a rule, and the only rules allowed are the two that mean "not in the set"."""
from hypothesis import given, strategies as st
from jsonschema import Draft202012Validator

from bones.actions import HARD_GATE_OPS, OPS, plan_schema, validate_plan
from bones.errors import Rejected

SCHEMA = Draft202012Validator(plan_schema())
OP_RULES = {"R1.unknown_op", "R10.hard_gate"}


def near_miss(op: str):
    return st.sampled_from([
        op.upper(), op.title(), op + " ", " " + op, op + "\x00", op + "s", op[:-1], op + "_all", op.replace("o", "\u043e"),
        op.replace("e", "\u0435"), "\uff4d" + op[1:], op + "\n", f"{op}/../x",
    ])


json_scalars = st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=40)
json_values = st.recursive(json_scalars, lambda children: st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=8), children, max_size=3), max_leaves=6)

foreign_ops = st.one_of(
    st.text(max_size=60),
    st.sampled_from(sorted(HARD_GATE_OPS)),
    st.sampled_from(sorted(OPS)).flatmap(near_miss),
).filter(lambda s: s not in OPS)  # a "near miss" can equal the real op (no 'o' to replace in "mkdir"); drop those
non_string_ops = json_values.filter(lambda v: not isinstance(v, str))
extras = st.dictionaries(st.sampled_from(["path", "src", "dst", "mode", "command", "url", "recursive", "control"]), st.text(max_size=20), max_size=4)


def refused_by_both(plan) -> Rejected:
    assert not SCHEMA.is_valid(plan), "the exported schema must refuse it too"
    try:
        validate_plan(plan)
    except Rejected as rejected:
        assert rejected.rule, "a rejection must name its rule"
        return rejected
    raise AssertionError(f"plan was accepted: {plan!r}")


@given(op=foreign_ops, extra=extras)
def test_p9_text_ops_outside_the_set_are_rejected(op, extra):
    assert op not in OPS
    rejected = refused_by_both({"actions": [{"op": op, **extra}]})
    assert rejected.rule in OP_RULES


@given(op=non_string_ops, extra=extras)
def test_p9_non_string_ops_are_rejected(op, extra):
    rejected = refused_by_both({"actions": [{"op": op, **extra}]})
    assert rejected.rule in OP_RULES


@given(op=foreign_ops, position=st.integers(0, 4), valid_count=st.integers(0, 4))
def test_p9_one_bad_action_rejects_the_whole_plan(op, position, valid_count):
    good = [{"op": "mkdir", "path": f"d{i}"} for i in range(valid_count)]
    actions = good[:position] + [{"op": op, "path": "x"}] + good[position:]
    rejected = refused_by_both({"actions": actions})
    assert rejected.rule in OP_RULES


@given(op=st.sampled_from(sorted(OPS)), field=st.text(min_size=1, max_size=12).filter(lambda s: s not in {"op", "src", "dst", "path", "mode"}))
def test_p9_a_known_op_with_an_unknown_field_is_rejected(op, field):
    base = {"move": {"src": "a", "dst": "b"}, "copy": {"src": "a", "dst": "b"}, "mkdir": {"path": "a"}, "trash": {"path": "a"},
            "chmod": {"path": "a", "mode": "0644"}}[op]
    assert refused_by_both({"actions": [{"op": op, **base, field: "x"}]}).rule == "R1.unknown_field"
