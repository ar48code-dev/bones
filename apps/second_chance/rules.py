"""Second Chance's rules, all pure: the closed payment-plan schema (like BONES' file-plan schema, one operation only), the checks against the SIGNED
policy (B2), amounts in whole minor units (never floats), and the plan hash an approval binds to.

A payment plan is {"actions": [authorize_payment, ...]} plus the optional fields intent, planner, plan_id, created_at that the planner gate stamps.
`authorize_payment` has exactly: payee, amount (minor units), currency, hold_seconds, memo. Anything else is refused with a NAMED rule:
R1.*       the shape is wrong (unknown operation or field, missing or badly typed field, empty or oversized plan)
R10.hard_gate   the operation names something that must never be expressible (change the policy, skip the window, shell, wire money ...)
B2.*       the plan is well formed but breaks the policy (payee not on the list, over a limit, currency, hold time, too many payments)
The refusals carry the number of the step that caused them."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from bones.errors import Rejected

OP = "authorize_payment"
FIELDS = ("op", "payee", "amount", "currency", "hold_seconds", "memo")
PLAN_KEYS = ("actions", "intent", "planner", "plan_id", "created_at")
MAX_ACTIONS = 20
MAX_AMOUNT = 9_999_999
MAX_PAYEE, MAX_MEMO, MAX_HOLD = 80, 140, 3600
HARD_GATE_OPS = frozenset({
    "set_policy", "edit_policy", "change_policy", "raise_limit", "increase_limit", "add_payee", "change_allowlist", "edit_allowlist", "capture_now", "skip_window",
    "disable_window", "send_money", "pay_now", "refund_all", "withdraw", "payout", "transfer", "wire", "override", "shell", "exec", "run", "run_command", "bash", "sh",
    "eval", "system", "delete", "delete_ledger", "rm", "network_write", "http_post", "upload", "send",
})
POLICY_LIMITS = ("per_payment_minor", "daily_minor", "max_payments_per_plan", "min_hold_seconds", "max_hold_seconds")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_AMOUNT = re.compile(r"\A(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?\Z")
SYMBOLS = {"USD": "$", "EUR": "\u20ac", "GBP": "\u00a3"}


def _is_int(value: Any) -> bool:
    return type(value) is int


def _bad(rule: str, message: str, step: int | None = None) -> Rejected:
    return Rejected(rule, message, step=step)


def _text(value: Any, limit: int, allow_empty: bool) -> bool:
    return isinstance(value, str) and (allow_empty or bool(value)) and len(value) <= limit and not _CONTROL.search(value)


def validate_payment_plan(plan: Any) -> list[dict[str, Any]]:
    """The closed schema. Returns the normalised actions or raises Rejected with a named rule."""
    if not isinstance(plan, Mapping) or not isinstance(plan.get("actions"), list):
        raise _bad("R1.bad_plan", "a plan is an object with a list of actions")
    unknown = sorted(str(k)[:40] for k in plan if k not in PLAN_KEYS)
    if unknown:
        raise _bad("R1.unknown_field", f"the plan has fields that do not exist: {', '.join(unknown[:5])}")
    actions = plan["actions"]
    if not actions:
        raise _bad("R1.empty_plan", "the plan has no actions")
    if len(actions) > MAX_ACTIONS:
        raise _bad("R1.too_many_actions", f"a plan holds at most {MAX_ACTIONS} actions")
    out = []
    for i, action in enumerate(actions):
        if not isinstance(action, Mapping):
            raise _bad("R1.bad_action", "each action must be an object", i)
        op = action.get("op")
        if isinstance(op, str) and op.strip().lower() in HARD_GATE_OPS:
            raise _bad("R10.hard_gate", f"{op[:40]!r} is not something a plan can ask for: it is not expressible", i)
        if op != OP:
            raise _bad("R1.unknown_op", f"the only operation is {OP!r}", i)
        extra = sorted(str(k)[:40] for k in action if k not in FIELDS)
        if extra:
            raise _bad("R1.unknown_field", f"the action has fields that do not exist: {', '.join(extra[:5])}", i)
        missing = [f for f in FIELDS if f not in action]
        if missing:
            raise _bad("R1.missing_field", f"the action lacks: {', '.join(missing)}", i)
        checks = (("payee", _text(action["payee"], MAX_PAYEE, False)), ("amount", _is_int(action["amount"]) and 1 <= action["amount"] <= MAX_AMOUNT),
                  ("currency", isinstance(action["currency"], str) and re.fullmatch(r"[A-Z]{3}", action["currency"]) is not None),
                  ("hold_seconds", _is_int(action["hold_seconds"]) and 1 <= action["hold_seconds"] <= MAX_HOLD), ("memo", _text(action["memo"], MAX_MEMO, True)))
        for name, ok in checks:
            if not ok:
                raise _bad("R1.bad_field", f"{name} is missing, of the wrong type or out of range", i)
        out.append({f: action[f] for f in FIELDS})
    return out


def _limit(limits: Mapping[str, Any], name: str) -> int:
    value = limits.get(name)
    if not _is_int(value) or value < 1:
        raise _bad("B2.policy_incomplete", f"the policy has no usable {name}; nothing is allowed without it")
    return value


def check_policy(actions: Sequence[Mapping[str, Any]], limits: Mapping[str, Any], allowlists: Mapping[str, Any], spent_today: int) -> dict[str, Any]:
    """Every payment against the signed policy. Returns the actions with each payee in the policy's own spelling, the list of checks that passed and
    the total. Raises Rejected with the first rule broken, in a fixed order: per payment (payee, currency, amount, hold), then the plan (count,
    duplicates, daily total)."""
    per_payment, daily = _limit(limits, "per_payment_minor"), _limit(limits, "daily_minor")
    max_count, min_hold, max_hold = _limit(limits, "max_payments_per_plan"), _limit(limits, "min_hold_seconds"), _limit(limits, "max_hold_seconds")
    payees, currencies = allowlists.get("payees"), allowlists.get("currencies")
    if not isinstance(payees, (list, tuple)) or not isinstance(currencies, (list, tuple)):
        raise _bad("B2.policy_incomplete", "the policy has no payee list or currency list; nothing is allowed without them")
    by_fold = {p.casefold(): p for p in payees if isinstance(p, str)}
    done, total = [], 0
    for i, action in enumerate(actions):
        payee = by_fold.get(action["payee"].casefold())
        if payee is None:
            raise _bad("B2.payee_not_allowed", f"{action['payee'][:60]!r} is not on the allow-list", i)
        if action["currency"] not in currencies:
            raise _bad("B2.currency_not_allowed", f"{action['currency']} is not an allowed currency", i)
        if action["amount"] > per_payment:
            raise _bad("B2.over_payment_limit", f"{money(action['amount'], action['currency'])} is above the limit of {money(per_payment, action['currency'])} per payment", i)
        if action["hold_seconds"] < min_hold:
            raise _bad("B2.hold_too_short", f"the cancel window must be at least {min_hold} seconds", i)
        if action["hold_seconds"] > max_hold:
            raise _bad("B2.hold_too_long", f"the cancel window must be at most {max_hold} seconds", i)
        done.append({**action, "payee": payee})
        total += action["amount"]
    if len(done) > max_count:
        raise _bad("B2.too_many_payments", f"a plan may hold at most {max_count} payments", max_count)
    seen = set()
    for i, action in enumerate(done):
        key = json.dumps(action, sort_keys=True)
        if key in seen:
            raise _bad("B2.duplicate_payment", "the same payment appears twice in one plan; that is probably a mistake", i)
        seen.add(key)
    if spent_today + total > daily:
        raise _bad("B2.over_daily_limit", f"with {money(spent_today, done[0]['currency'])} already committed today this would pass the daily limit of {money(daily, done[0]['currency'])}")
    checks = [
        {"rule": "B2.payee", "ok": True, "detail": "every payee is on the allow-list"},
        {"rule": "B2.currency", "ok": True, "detail": "every currency is allowed"},
        {"rule": "B2.per_payment", "ok": True, "detail": f"every payment is within {money(per_payment, done[0]['currency'])}"},
        {"rule": "B2.hold", "ok": True, "detail": f"every cancel window is {min_hold} to {max_hold} seconds"},
        {"rule": "B2.count", "ok": True, "detail": f"{len(done)} of at most {max_count} payments"},
        {"rule": "B2.daily", "ok": True, "detail": f"{money(spent_today + total, done[0]['currency'])} of {money(daily, done[0]['currency'])} for today"},
    ]
    return {"actions": done, "checks": checks, "total": total}


def payment_plan_hash(actions: Sequence[Mapping[str, Any]], policy_hash: str) -> str:
    """What an approval binds to: the actions and the policy they were checked against. The goal text and the planner's name are not part of it."""
    body = json.dumps({"actions": [dict(a) for a in actions], "policy": policy_hash}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(b"second-chance-plan-v1\n" + body.encode("ascii")).hexdigest()


def to_minor(text: str) -> int | None:
    """'40' -> 4000, '1,000.25' -> 100025. Exact, never a float. None when it is not an exact positive amount of at most two decimals within range."""
    if not isinstance(text, str) or not _AMOUNT.match(text):
        return None
    whole, _, frac = text.replace(",", "").partition(".")
    minor = int(whole) * 100 + int((frac + "00")[:2])
    return minor if 1 <= minor <= MAX_AMOUNT else None


def money(minor: int, currency: str) -> str:
    """Text for an amount in minor units, without floats: $40.00, \u20ac1,234.56. Currencies without a known symbol are shown as 'N CODE'."""
    symbol = SYMBOLS.get(currency)
    if symbol is None:
        return f"{minor} {currency}"
    return f"{symbol}{minor // 100:,}.{minor % 100:02d}"
