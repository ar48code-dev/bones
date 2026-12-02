"""Grouped plan summaries and confirmation thresholds (R11).

R11: when a plan has more than N actions the summary groups counts by action type, risk class and top-level folder, and execution
requires an additional confirmation above M actions. R11 does not give N or M; the defaults here (10 and 50) are this project's own
choice, and `SummaryConfig` makes them configurable.

The top-level folder of an action is decided from the plan text alone (no disk access): the path is normalised lexically (`.`, empty
parts and `..` removed, `..` above the root means "outside the scope"), and the first component counts as a folder only when the path
has at least two components. A single component (`top.txt`, or a folder such as `docs` named on its own) is counted under the scope
root, because without looking at the disk it cannot be told whether it is a file or a folder. For a move or copy the primary path is
the source; `folders_touched` lists the folders of every path the plan names, destinations included.
Standard library only; pure functions."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from .actions import Action, Plan

ROOT_LABEL = "(scope root)"
OUTSIDE_LABEL = "(outside the scope)"
_SPECIAL = (ROOT_LABEL, OUTSIDE_LABEL)


@dataclass(frozen=True)
class SummaryConfig:
    group_above: int = 10      # N: more than this many actions -> the view is grouped
    confirm_above: int = 50    # M: more than this many actions -> extra confirmation before running

    def __post_init__(self) -> None:
        for name in ("group_above", "confirm_above"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer of at least 1")
        if self.confirm_above < self.group_above:
            raise ValueError("confirm_above must not be smaller than group_above")


@dataclass(frozen=True)
class Summary:
    total: int
    by_op: tuple[tuple[str, int], ...]
    by_badge: tuple[tuple[str, int], ...]
    by_control: tuple[tuple[str, int], ...]
    by_folder: tuple[tuple[str, int], ...]
    folders_touched: tuple[str, ...]
    plan_badge: str
    grouped: bool
    needs_confirmation: bool
    lines: tuple[str, ...]
    group_above: int
    confirm_above: int


def top_level_folder(path: str) -> str:
    """The folder a path belongs to, decided lexically (see the module docstring)."""
    if path.startswith("/"):
        return OUTSIDE_LABEL
    stack: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                return OUTSIDE_LABEL
            stack.pop()
        else:
            stack.append(part)
    return stack[0] if len(stack) >= 2 else ROOT_LABEL


def _paths(action: Action) -> tuple[str, ...]:
    return tuple(getattr(action, name) for name in ("src", "dst", "path") if hasattr(action, name))


def _primary(action: Action) -> str:
    return getattr(action, "src", None) or getattr(action, "path")


def _ranked(counter: Counter) -> tuple[tuple[str, int], ...]:
    return tuple(sorted(counter.items(), key=lambda item: (-item[1], item[0])))


def _folder_order(names: Iterable[str]) -> tuple[str, ...]:
    names = set(names)
    return tuple(sorted(n for n in names if n not in _SPECIAL)) + tuple(label for label in _SPECIAL if label in names)


def summarize(plan: Plan, config: SummaryConfig | None = None) -> Summary:
    config = config or SummaryConfig()
    actions = plan.actions
    total = len(actions)
    by_op = Counter(a.op for a in actions)
    by_badge = Counter(a.risk_badge.value for a in actions)
    by_control = Counter(a.control.value for a in actions)
    by_folder = Counter(top_level_folder(_primary(a)) for a in actions)
    touched = _folder_order(top_level_folder(p) for a in actions for p in _paths(a))
    grouped, needs_confirmation = total > config.group_above, total > config.confirm_above

    ops = _ranked(by_op)
    lines = [f"{total} action{'s' if total != 1 else ''}: " + ", ".join(f"{n} {op}" for op, n in ops),
             "risk: " + ", ".join(f"{n} {name}" for name, n in _ranked(by_badge)) + f" (plan badge {plan.risk_badge.value})",
             "by folder: " + ", ".join(f"{name} {n}" for name, n in _ranked(by_folder))]
    if grouped:
        lines.append(f"This plan has more than {config.group_above} actions, so it is shown in groups.")
    if needs_confirmation:
        lines.append(f"This plan has more than {config.confirm_above} actions: an additional confirmation is required before it runs.")
    return Summary(total, ops, _ranked(by_badge), _ranked(by_control), _ranked(by_folder), touched, plan.risk_badge.value,
                   grouped, needs_confirmation, tuple(lines), config.group_above, config.confirm_above)
