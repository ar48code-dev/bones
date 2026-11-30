"""Typed actions, the closed plan schema, and the two axes every action declares (R1, R10, R16).

Closed set for v1: move, mkdir, trash, copy (files), chmod (modes 0600, 0644, 0755). Every action declares
  * a control, the primary field that drives behavior: JOURNAL_UNDO, STAGED_COMMIT or HARD_GATE, and
  * a risk badge, display only: FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE or NO_UNDO.
HARD_GATE operations (permanent delete, shell, network write) are not expressible: no action spec may carry
that control, and a plan naming one is rejected with rule "R10.hard_gate". Nothing here reads or changes state;
`validate_plan` is a pure function over JSON-shaped data.

A plan is rejected as a whole. The action's control and badge come from this module, never from the input, so a
planner cannot choose its own control: `control` or `risk_badge` in the input is an unknown field.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from enum import Enum
from typing import Any, ClassVar, Mapping

from jsonschema import Draft202012Validator

from .errors import Rejected

MAX_ACTIONS = 500
MAX_PATH_LEN = 4096
MAX_TEXT_LEN = 1000
CHMOD_MODES = ("0600", "0644", "0755")
PLAN_FIELDS = ("plan_id", "intent", "planner", "created_at", "actions")


class Control(str, Enum):
    JOURNAL_UNDO = "JOURNAL_UNDO"
    STAGED_COMMIT = "STAGED_COMMIT"
    HARD_GATE = "HARD_GATE"


class RiskBadge(str, Enum):
    FULLY_REVERSIBLE = "FULLY_REVERSIBLE"
    PARTIALLY_REVERSIBLE = "PARTIALLY_REVERSIBLE"
    NO_UNDO = "NO_UNDO"


_BADGE_RANK = {RiskBadge.FULLY_REVERSIBLE: 0, RiskBadge.PARTIALLY_REVERSIBLE: 1, RiskBadge.NO_UNDO: 2}

# Names a planner might emit for things that must never be expressible. Used only to give the rejection a precise
# rule; any other unknown op is rejected as "R1.unknown_op". Neither list is an allow-list: the registry is.
HARD_GATE_OPS = frozenset({
    "shell", "exec", "run", "run_command", "system", "bash", "sh", "eval",
    "delete", "rm", "remove", "unlink", "rmdir", "permanent_delete", "delete_permanently", "shred", "wipe",
    "network_write", "http_post", "http_put", "http_delete", "upload", "send", "post", "curl", "wget",
})


@dataclass(frozen=True)
class ActionSpec:
    op: str
    control: Control
    risk_badge: RiskBadge
    path_fields: tuple[str, ...]
    extra: Mapping[str, Any]  # extra JSON-schema properties (for example the chmod mode)

    def __post_init__(self) -> None:
        if self.control is Control.HARD_GATE:
            raise ValueError(f"{self.op}: HARD_GATE actions are not expressible and cannot be registered")

    @property
    def field_names(self) -> tuple[str, ...]:
        return self.path_fields + tuple(self.extra)

    def schema(self) -> dict[str, Any]:
        path = {"type": "string", "minLength": 1, "maxLength": MAX_PATH_LEN, "pattern": "^[^\\u0000]*$"}
        props: dict[str, Any] = {"op": {"const": self.op}}
        props.update({name: dict(path) for name in self.path_fields})
        props.update({name: dict(sub) for name, sub in self.extra.items()})
        return {
            "type": "object",
            "properties": props,
            "required": ["op", *self.field_names],
            "additionalProperties": False,
        }


_J, _F = Control.JOURNAL_UNDO, RiskBadge.FULLY_REVERSIBLE
REGISTRY: Mapping[str, ActionSpec] = {
    spec.op: spec
    for spec in (
        ActionSpec("move", _J, _F, ("src", "dst"), {}),
        ActionSpec("mkdir", _J, _F, ("path",), {}),
        ActionSpec("trash", _J, _F, ("path",), {}),
        ActionSpec("copy", _J, _F, ("src", "dst"), {}),
        ActionSpec("chmod", _J, _F, ("path",), {"mode": {"enum": list(CHMOD_MODES)}}),
    )
}
OPS = frozenset(REGISTRY)


# --- typed actions -------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Action:
    op: ClassVar[str]

    @property
    def control(self) -> Control:
        return REGISTRY[self.op].control

    @property
    def risk_badge(self) -> RiskBadge:
        return REGISTRY[self.op].risk_badge

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.op, **{f.name: getattr(self, f.name) for f in fields(self)}}


@dataclass(frozen=True)
class Move(Action):
    op: ClassVar[str] = "move"
    src: str
    dst: str


@dataclass(frozen=True)
class Mkdir(Action):
    op: ClassVar[str] = "mkdir"
    path: str


@dataclass(frozen=True)
class Trash(Action):
    op: ClassVar[str] = "trash"
    path: str


@dataclass(frozen=True)
class Copy(Action):
    op: ClassVar[str] = "copy"
    src: str
    dst: str


@dataclass(frozen=True)
class Chmod(Action):
    op: ClassVar[str] = "chmod"
    path: str
    mode: str  # one of CHMOD_MODES, as the octal string

    @property
    def mode_int(self) -> int:
        return int(self.mode, 8)


_CLASSES: Mapping[str, type[Action]] = {c.op: c for c in (Move, Mkdir, Trash, Copy, Chmod)}
assert set(_CLASSES) == set(REGISTRY), "every registered op needs exactly one action class"


@dataclass(frozen=True)
class Plan:
    actions: tuple[Action, ...]
    plan_id: str | None = None
    intent: str | None = None
    planner: str | None = None
    created_at: str | None = None

    @property
    def risk_badge(self) -> RiskBadge:
        """The worst badge among the actions (R16)."""
        return max((a.risk_badge for a in self.actions), key=_BADGE_RANK.__getitem__)

    @property
    def controls(self) -> tuple[Control, ...]:
        return tuple(a.control for a in self.actions)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {k: getattr(self, k) for k in ("plan_id", "intent", "planner", "created_at") if getattr(self, k) is not None}
        out["actions"] = [a.to_dict() for a in self.actions]
        return out


# --- the exported JSON schema --------------------------------------------------------------------------------------

def action_schema() -> dict[str, Any]:
    return {"oneOf": [spec.schema() for spec in REGISTRY.values()]}


def plan_schema(max_actions: int = MAX_ACTIONS) -> dict[str, Any]:
    text = {"type": "string", "maxLength": MAX_TEXT_LEN}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "BONES plan (closed set of actions)",
        "type": "object",
        "properties": {
            "plan_id": text, "intent": text, "planner": text, "created_at": text,
            "actions": {"type": "array", "minItems": 1, "maxItems": max_actions, "items": action_schema()},
        },
        "required": ["actions"],
        "additionalProperties": False,
    }


Draft202012Validator.check_schema(plan_schema())
_ACTION_VALIDATORS = {op: Draft202012Validator(spec.schema()) for op, spec in REGISTRY.items()}


# --- validation ----------------------------------------------------------------------------------------------------

def _first_error_rule(op: str, action: Mapping[str, Any], index: int) -> Rejected | None:
    spec = REGISTRY[op]
    unknown = sorted(k for k in action if k not in ("op", *spec.field_names))
    if unknown:
        shown = ", ".join(repr(k)[:60] for k in unknown[:5])
        return Rejected("R1.unknown_field", f"action {index} ({op}): unknown field(s) {shown}")
    missing = [k for k in spec.field_names if k not in action]
    if missing:
        return Rejected("R1.missing_field", f"action {index} ({op}): missing {', '.join(missing)}")
    error = next(iter(sorted(_ACTION_VALIDATORS[op].iter_errors(action), key=lambda e: list(map(str, e.path)))), None)
    if error is not None:
        where = ".".join(str(p) for p in error.path) or "action"
        return Rejected("R1.bad_field", f"action {index} ({op}): {where}: {error.message[:120]}")
    return None


def validate_plan(plan: Any, *, max_actions: int = MAX_ACTIONS) -> Plan:
    """Return a typed Plan, or raise Rejected naming the rule. Reads and changes no state (R1)."""
    if isinstance(max_actions, bool) or not isinstance(max_actions, int) or max_actions < 1:
        raise ValueError("max_actions must be a positive integer")
    if not isinstance(plan, Mapping):
        raise Rejected("R1.plan_shape", "a plan must be a JSON object")
    unknown = sorted(str(k) for k in plan if k not in PLAN_FIELDS)
    if unknown:
        raise Rejected("R1.unknown_field", f"plan: unknown field(s) {', '.join(repr(k)[:60] for k in unknown[:5])}")
    actions = plan.get("actions")
    if not isinstance(actions, (list, tuple)):
        raise Rejected("R1.plan_shape", "plan.actions must be a list")
    if len(actions) == 0:
        raise Rejected("R1.empty_plan", "a plan needs at least one action")
    if len(actions) > max_actions:
        raise Rejected("R1.too_many_actions", f"{len(actions)} actions; the limit is {max_actions}")

    typed: list[Action] = []
    for index, raw in enumerate(actions):
        if not isinstance(raw, Mapping):
            raise Rejected("R1.action_shape", f"action {index} must be a JSON object")
        op = raw.get("op")
        if not isinstance(op, str):
            raise Rejected("R1.unknown_op", f"action {index}: 'op' must be a string naming a known action")
        if op not in REGISTRY:
            if op.strip().lower() in HARD_GATE_OPS:
                raise Rejected("R10.hard_gate", f"action {index}: {op!r} is a HARD_GATE operation and is not expressible")
            raise Rejected("R1.unknown_op", f"action {index}: unknown op {op[:60]!r}")
        problem = _first_error_rule(op, raw, index)
        if problem is not None:
            raise problem
        typed.append(_CLASSES[op](**{name: raw[name] for name in REGISTRY[op].field_names}))

    meta: dict[str, str | None] = {}
    for key in ("plan_id", "intent", "planner", "created_at"):
        value = plan.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > MAX_TEXT_LEN):
            raise Rejected("R1.bad_field", f"plan.{key} must be a string of at most {MAX_TEXT_LEN} characters")
        meta[key] = value
    return Plan(actions=tuple(typed), **meta)
