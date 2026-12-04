"""Staged Pay's logic with no web framework in it (B1 to B7, B11, B12).

A WALLET is one visitor's play area: a SIMULATED provider (in memory), a signed policy file, a hash-chained journal, signed receipts and the staged
payments. Nothing here moves money or contacts a network. A payment goes: propose (planner, closed schema, signed policy) -> approve (single-use
token) -> authorize with an idempotency key -> a cancel window with a countdown -> exactly one capture at the end of the window, or a void if the person
cancelled first. After capture only a refund exists, and it is labelled as a compensating step, never as an undo.

When the provider times out or errors, the payment is shown as UNCONFIRMED. The app asks the provider for its status (reading is never subject to the
injected failures) and adopts what it proves. It never retries a call before it has asked, and it never retries a person's cancel silently.

The ledger is derived from the journal alone and compared with what the provider reports (`parity`). A restart forgets every wallet: the simulated
provider lives in memory, so there is nothing honest to restore."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from bones.approval import Approver
from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED, StagedCommit
from bones.ed25519 import Ed25519
from bones.errors import PolicyInvalid, Rejected
from bones.journal import Journal, verify_journal
from bones.platform import probe as probe_platform
from bones.planners import run_planner
from bones.policy import generate_key_file, load_policy, load_private_key, sign_policy, write_policy
from bones.receipts import ReceiptWriter, load_chain
from bones.timeline import BlockedLog, build_timeline
from bones.version import RUNTIME_VERSION

from . import rules
from .planner import EVIL_PAYMENTS, EvilPaymentPlanner, PaymentIntentPlanner, StaticPaymentPlanner
from .providers.paypal_sandbox import ApprovalRequired
from .providers.simulated import KINDS, OPS, ProviderError, ProviderTimeout, SimulatedProvider

S = 10**9
WALLET_ID = re.compile(r"\A[0-9a-f]{32}\Z")
PLANNERS = ("rules", "evil")
MODE = "simulated_provider"
SANDBOX_NOTICE = ("PayPal Sandbox: PayPal's test environment. Only test accounts and test money are involved; no real account is charged. "
                  "The app talks to PayPal over the internet and a person must approve each payment at PayPal first.")
NOTICE = "Simulated provider: this is a simulation. No money moves, no bank or card is involved, and nothing leaves this server."
DEFAULT_POLICY: dict[str, Any] = {
    "limits": {"per_payment_minor": 20000, "daily_minor": 50000, "max_payments_per_plan": 3, "min_hold_seconds": 10, "max_hold_seconds": 600},
    "allowlists": {"payees": ["Acme", "Bright Dental", "City Power", "Green Grocer"], "currencies": ["USD", "EUR"]},
}
LIMIT_BOUNDS = {"per_payment_minor": (1, 10**7), "daily_minor": (1, 10**7), "max_payments_per_plan": (1, 20), "min_hold_seconds": (1, 3600), "max_hold_seconds": (1, 3600)}
STATUS_BADGE = {"pending": "PARTIALLY_REVERSIBLE", "unconfirmed": "PARTIALLY_REVERSIBLE", "committed": "NO_UNDO", "refunded": "NO_UNDO", "cancelled": "FULLY_REVERSIBLE",
                "expired": "FULLY_REVERSIBLE", "failed": "FULLY_REVERSIBLE"}
REFUND_LABEL = ("A refund is a compensating step, not an undo: the capture stays in the history and the refund is a new, separate entry. "
                "A real provider may keep fees on a refund.")


class SCError(Exception):
    """A request that cannot be served (not a refusal by the rules). `code` is a short word, `status` an HTTP status for the web layer."""

    def __init__(self, code: str, message: str = "", status: int = 400) -> None:
        self.code, self.message, self.status = code, message, status
        super().__init__(f"{code}: {message}" if message else code)


@dataclass(frozen=True)
class SCConfig:
    base_dir: str
    wallet_seconds: int = 600
    max_wallets: int = 40
    max_plans_per_wallet: int = 100
    grace_seconds: int = 60                      # how long the authorization outlives the cancel window at the simulated provider
    auto_reconcile_seconds: int = 0              # how long a payment stays "unconfirmed" before the clock reconciles it by itself (the person can always do it sooner)
    clock: Callable[[], int] = time.time_ns
    ids: Callable[[], str] = field(default=lambda: os.urandom(16).hex())
    provider_factory: Callable[[Callable[[], int], int], Any] | None = None     # (clock, grace_ns) -> a provider; default: the simulation


@dataclass
class _Item:
    ref: str | None
    plan_id: str
    index: int
    goal: str
    planner: str
    payload: dict[str, Any]
    key: str
    staged_at: int
    capture_at: int
    expires_at: int
    nonce: str
    root_before: str
    status: str = "pending"
    intent: str | None = None
    note: str = ""
    captured: int = 0
    refunded: int = 0
    reason: str = ""
    unknown_at: int = 0
    approval_url: str = ""


@dataclass
class _Plan:
    actions: list[dict[str, Any]]
    goal: str
    planner: str
    bound: str
    root: str
    policy_hash: str


@dataclass
class _Wallet:
    id: str
    dir: str
    meta: dict[str, Any]
    journal: Journal
    provider: Any                                      # SimulatedProvider (default) or PayPalSandboxProvider; the port of bones.commit plus reads
    sc: StagedCommit
    receipts: ReceiptWriter
    blocked: BlockedLog
    plans: dict[str, _Plan] = field(default_factory=dict)
    items: dict[str, _Item] = field(default_factory=dict)          # by ref, or by "key:<idempotency key>" while a stage is unconfirmed
    lock: threading.RLock = field(default_factory=threading.RLock)
    last_nonce: dict[str, str] = field(default_factory=dict)
    cache: list | None = None                          # the parsed journal; this service is the only writer, so it is dropped on every append


def _canon(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


class SecondChanceService:
    def __init__(self, config: SCConfig) -> None:
        self.cfg = config
        self.base = os.path.abspath(config.base_dir)
        self._lock = threading.RLock()
        self._wallets: dict[str, _Wallet] = {}
        os.makedirs(self.base, mode=0o700, exist_ok=True)
        os.chmod(self.base, 0o700)
        shutil.rmtree(os.path.join(self.base, "wallets"), ignore_errors=True)       # a restart forgets every wallet: the provider was in memory
        shutil.rmtree(os.path.join(self.base, "lab"), ignore_errors=True)
        os.makedirs(os.path.join(self.base, "wallets"), mode=0o700)
        key_path = os.path.join(self.base, "receipt.key")
        if not os.path.exists(key_path):
            generate_key_file(key_path)
        self._key = load_private_key(key_path)
        self._public = Ed25519.derive_public_key(self._key)
        self.approver = Approver(clock=config.clock)

    # --- housekeeping ------------------------------------------------------------------------------------------------
    def public_key_hex(self) -> str:
        return self._public.hex()

    def limits(self) -> dict[str, int]:
        return {"wallet_seconds": self.cfg.wallet_seconds, "max_wallets": self.cfg.max_wallets, "max_plans_per_wallet": self.cfg.max_plans_per_wallet,
                "provider_grace_seconds": self.cfg.grace_seconds}

    @staticmethod
    def host_probe() -> dict[str, Any]:
        caps = probe_platform()
        return {"platform": caps.system, "machine": caps.machine, "scope_mode": caps.scope_mode, "rename_mode": caps.rename_mode}

    def close(self) -> None:
        with self._lock:
            for w in self._wallets.values():
                self._close(w)
            self._wallets.clear()

    @staticmethod
    def _close(w: _Wallet) -> None:
        try:
            w.journal.close()
        except Exception:
            pass

    def _expired(self, w: _Wallet) -> bool:
        return self.cfg.clock() >= w.meta["expires_at_ns"]

    def cleanup(self) -> int:
        with self._lock:
            gone = [w for w in self._wallets.values() if self._expired(w)]
            for w in gone:
                with w.lock:
                    self._close(w)
                    shutil.rmtree(w.dir, ignore_errors=True)
                    del self._wallets[w.id]
            return len(gone)

    def wallet_ids(self) -> list[str]:
        with self._lock:
            return sorted(w.id for w in self._wallets.values() if not self._expired(w))

    def _get(self, wallet_id: Any) -> _Wallet:
        if not isinstance(wallet_id, str):
            raise SCError("bad_request", "the wallet id must be text")
        with self._lock:
            w = self._wallets.get(wallet_id) if WALLET_ID.match(wallet_id) else None
            if w is None:
                raise SCError("no_such_wallet", "there is no such wallet", 404)
            if self._expired(w):
                raise SCError("expired", "this wallet has expired; start a new one", 410)
            return w

    # --- wallets -----------------------------------------------------------------------------------------------------
    def create_wallet(self) -> dict[str, Any]:
        with self._lock:
            self.cleanup()
            if len(self._wallets) >= self.cfg.max_wallets:
                raise SCError("too_many_wallets", "too many wallets are open; try again in a few minutes", 429)
            w = self._build(self.cfg.ids(), os.path.join(self.base, "wallets"))
            self._wallets[w.id] = w
            return {"wallet_id": w.id, **self.wallet_info(w.id)}

    def _build(self, wallet_id: str, parent: str) -> _Wallet:
        folder = os.path.join(parent, wallet_id)
        os.makedirs(folder, mode=0o700)
        caps = probe_platform()
        clock = self.cfg.clock
        journal = Journal(folder, scope_mode=caps.scope_mode, rename_mode=caps.rename_mode, clock=clock)
        provider = self.cfg.provider_factory(clock, self.cfg.grace_seconds * S) if self.cfg.provider_factory else SimulatedProvider(clock, grace_ns=self.cfg.grace_seconds * S)
        w = _Wallet(wallet_id, folder, {"created_ns": clock(), "expires_at_ns": clock() + self.cfg.wallet_seconds * S}, journal, provider,
                    StagedCommit(provider, clock), ReceiptWriter(os.path.join(folder, "receipts.jsonl"), self._key, clock=clock), BlockedLog(clock))
        self._write_policy(w, DEFAULT_POLICY["limits"], DEFAULT_POLICY["allowlists"]["payees"], DEFAULT_POLICY["allowlists"]["currencies"])
        return w

    def provider_info(self) -> dict[str, Any]:
        """Which provider every wallet here uses, for the page before any wallet exists."""
        provider = self.cfg.provider_factory(self.cfg.clock, 0) if self.cfg.provider_factory else None        # building one makes no call
        simulated = provider is None or bool(provider.simulated)
        return {"provider": "Simulated provider" if provider is None else provider.label, "simulated": simulated, "notice": NOTICE if simulated else SANDBOX_NOTICE}

    def wallet_info(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            return {"mode": MODE, "provider": w.provider.label, "notice": NOTICE if w.provider.simulated else SANDBOX_NOTICE, "expires_at_ns": w.meta["expires_at_ns"],
                    "seconds_left": max(0, (w.meta["expires_at_ns"] - self.cfg.clock()) // S), "policy": self._policy_view(w), "spent_today": self._spent(w),
                    "default_hold_seconds": PaymentIntentPlanner.DEFAULT_HOLD_SECONDS}

    # --- the signed policy -------------------------------------------------------------------------------------------
    def _policy_path(self, w: _Wallet) -> str:
        return os.path.join(w.dir, "policy.json")

    def _write_policy(self, w: _Wallet, limits: Mapping[str, int], payees: list[str], currencies: list[str]) -> str:
        stamp = datetime.fromtimestamp(self.cfg.clock() / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"version": 1, "scope_roots": ["/simulated-ledger"], "protected_paths": [], "limits": dict(limits),
                "allowlists": {"payees": list(payees), "currencies": list(currencies)}, "created_at": stamp}
        write_policy(self._policy_path(w), sign_policy(body, self._key))
        policy = load_policy(self._policy_path(w), self.public_key_hex())
        self._log(w, "policy_set", {"hash": policy.sha256, "limits": dict(limits), "payees": list(payees), "currencies": list(currencies)})
        return policy.sha256

    def _load_policy(self, w: _Wallet):
        return load_policy(self._policy_path(w), self.public_key_hex())

    def _policy_view(self, w: _Wallet) -> dict[str, Any]:
        try:
            p = self._load_policy(w)
        except PolicyInvalid as exc:
            return {"signed": False, "error": str(exc)[:200], "limits": None, "allowlists": None, "hash": None, "created_at": None}
        return {"signed": True, "limits": dict(p.limits), "allowlists": {k: list(v) for k, v in p.allowlists.items()}, "hash": p.sha256, "created_at": p.created_at}

    def get_policy(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            return self._policy_view(w)

    def set_policy(self, wallet_id: str, limits: Any = None, payees: Any = None, currencies: Any = None) -> dict[str, Any]:
        """The person's own change to the policy. Planners cannot reach this: it is not a plan operation, and the web layer gives it to the person only."""
        w = self._get(wallet_id)
        with w.lock:
            if limits is None and payees is None and currencies is None:
                raise SCError("bad_request", "give limits, payees or currencies to change")
            current = self._policy_view(w)
            new_limits = dict(current["limits"] or DEFAULT_POLICY["limits"])
            if limits is not None:
                if not isinstance(limits, dict) or not limits:
                    raise SCError("bad_request", "limits must be an object")
                for name, value in limits.items():
                    bounds = LIMIT_BOUNDS.get(name)
                    if bounds is None or type(value) is not int or not bounds[0] <= value <= bounds[1]:
                        raise SCError("bad_request", f"limit {str(name)[:40]!r} is unknown or out of range")
                    new_limits[name] = value
                if new_limits["per_payment_minor"] > new_limits["daily_minor"] or new_limits["min_hold_seconds"] > new_limits["max_hold_seconds"]:
                    raise SCError("bad_request", "the per-payment limit cannot exceed the daily limit, and the shortest window cannot exceed the longest")
            new_payees = list(current["allowlists"]["payees"] if current["allowlists"] else DEFAULT_POLICY["allowlists"]["payees"])
            if payees is not None:
                if not isinstance(payees, list) or not 1 <= len(payees) <= 20 or len(set(payees)) != len(payees) or not all(rules._text(p, rules.MAX_PAYEE, False) for p in payees):
                    raise SCError("bad_request", "payees must be 1 to 20 distinct names of at most 80 characters")
                new_payees = list(payees)
            new_currencies = list(current["allowlists"]["currencies"] if current["allowlists"] else DEFAULT_POLICY["allowlists"]["currencies"])
            if currencies is not None:
                if not isinstance(currencies, list) or not 1 <= len(currencies) <= 5 or len(set(currencies)) != len(currencies) or not all(isinstance(c, str) and re.fullmatch(r"[A-Z]{3}", c) for c in currencies):
                    raise SCError("bad_request", "currencies must be 1 to 5 distinct three-letter upper-case codes")
                new_currencies = list(currencies)
            self._write_policy(w, new_limits, new_payees, new_currencies)
            return self._policy_view(w)

    # --- the journal and the ledger derived from it ----------------------------------------------------------------------
    def _log(self, w: _Wallet, kind: str, data: dict[str, Any]) -> None:
        w.journal.append(kind, data)
        w.cache = None

    @staticmethod
    def _records(w: _Wallet) -> list:
        if w.cache is None:
            w.cache = list(w.journal.records())
        return w.cache

    def journal_records(self, wallet_id: str) -> list[dict[str, Any]]:
        w = self._get(wallet_id)
        with w.lock:
            return [{"seq": r.seq, "ts_ns": r.ts_ns, "kind": r.kind, "data": r.data} for r in self._records(w)]

    def verify(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            v = verify_journal(w.dir)
            return {"ok": v.ok, "records": v.count, "head": v.head, "explanation": v.explain()}

    @staticmethod
    def _rows(records: Any) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for r in records:
            d = r.data if isinstance(r.data, dict) else {}
            ref = d.get("ref")
            if r.kind == "pay_staged":
                rows[ref] = {"ref": ref, "payee": d["payee"], "amount": d["amount"], "currency": d["currency"], "state": "authorized", "captured": 0, "refunded": 0, "unconfirmed": False}
            elif ref in rows:
                row = rows[ref]
                if r.kind == "pay_captured":
                    row.update(state="captured", captured=d["amount"], unconfirmed=False)
                elif r.kind == "pay_cancelled":
                    row.update(state="voided", unconfirmed=False)
                elif r.kind == "pay_expired":
                    row.update(state="expired", unconfirmed=False)
                elif r.kind == "pay_refunded":
                    row.update(state="refunded", refunded=d["amount"], unconfirmed=False)
                elif r.kind == "pay_unknown":
                    row["unconfirmed"] = True
                elif r.kind == "pay_reconciled":
                    row["unconfirmed"] = False
        return rows

    @staticmethod
    def _unstaged(records: Any) -> dict[str, int]:
        """Authorizations whose stage call was not confirmed and not yet adopted: key -> amount. The provider may hold them, so they count as spent
        (the worst case) and they are part of the ledger state an approval is bound to."""
        open_keys: dict[str, int] = {}
        for r in records:
            d = r.data if isinstance(r.data, dict) else {}
            if r.kind == "pay_unknown" and d.get("op") == "stage" and type(d.get("amount")) is int:
                open_keys[d["key"]] = d["amount"]
            elif r.kind == "pay_staged":
                open_keys.pop(d.get("key"), None)
        return open_keys

    def ledger(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            rows = list(self._rows(self._records(w)).values())
        return {"rows": rows, "captured_total": sum(r["captured"] for r in rows), "refunded_total": sum(r["refunded"] for r in rows),
                "source": "derived from the journal only"}

    def _root(self, w: _Wallet) -> str:
        records = self._records(w)
        rows = sorted(self._rows(records).values(), key=lambda r: r["ref"])
        body = [[r["ref"], r["state"], r["captured"], r["refunded"], r["unconfirmed"]] for r in rows]
        unstaged = sorted(self._unstaged(records).items())
        return hashlib.sha256(b"second-chance-ledger-v1\n" + _canon(body + [["unstaged", k, v] for k, v in unstaged])).hexdigest()

    def _spent(self, w: _Wallet) -> int:
        records = self._records(w)
        staged = sum(r["amount"] if r["state"] == "authorized" else r["captured"] if r["state"] in ("captured", "refunded") else 0 for r in self._rows(records).values())
        return staged + sum(self._unstaged(records).values())

    def parity(self, wallet_id: str) -> dict[str, Any]:
        """B12: the ledger the journal gives, against what the provider reports. 'unreconciled' = the app has not yet learned the outcome of a call that
        failed (so the two may legitimately differ); 'mismatches' = a real disagreement."""
        w = self._get(wallet_id)
        with w.lock:
            rows = self._rows(self._records(w))
            mismatches, unreconciled = [], []
            for ref, row in rows.items():
                rep = w.provider.report(ref)
                prov = rep["state"].lower() if rep else None
                prov_amounts = (rep["captured"], rep["refunded"]) if rep else None
                if row["unconfirmed"]:
                    unreconciled.append({"ref": ref, "journal": "unconfirmed", "provider": prov})
                elif prov != row["state"] or prov_amounts != (row["captured"], row["refunded"]):
                    mismatches.append({"ref": ref, "journal": row["state"], "provider": prov, "journal_amounts": [row["captured"], row["refunded"]], "provider_amounts": list(prov_amounts) if prov_amounts else None})
            waiting = {i.key for i in w.items.values() if i.ref is None}                      # stage calls whose answer never came back: the provider may know them, the app does not
            for ref in w.provider.refs():
                if ref not in rows:
                    rep = w.provider.report(ref)
                    entry = {"ref": ref, "journal": "unconfirmed" if rep["key"] in waiting else None, "provider": rep["state"].lower()}
                    (unreconciled if rep["key"] in waiting else mismatches).append(entry)
            return {"ok": not mismatches and not unreconciled, "checked": len(rows), "mismatches": mismatches, "unreconciled": unreconciled}

    # --- read-only views of the simulated provider (the page shows both sides) --------------------------------------------
    def provider_refs(self, wallet_id: str) -> list[str]:
        w = self._get(wallet_id)
        return w.provider.refs()

    def provider_report(self, wallet_id: str, ref: str) -> dict[str, Any] | None:
        w = self._get(wallet_id)
        return w.provider.report(ref)

    def provider_view(self, wallet_id: str) -> list[dict[str, Any]]:
        """What the simulated provider says about every authorization it holds, in its own words (lower case)."""
        w = self._get(wallet_id)
        out = []
        for ref in w.provider.refs():
            rep = w.provider.report(ref)
            out.append({"ref": ref, "state": rep["state"].lower(), "authorized": rep["authorized"], "captured": rep["captured"], "refunded": rep["refunded"]})
        return out

    def provider_capture_count(self, wallet_id: str, ref: str) -> int:
        w = self._get(wallet_id)
        return w.provider.capture_count(ref)

    # --- planning ----------------------------------------------------------------------------------------------------
    def _refuse(self, w: _Wallet, rule: str, message: str, goal: str, planner: str, step: int | None = None) -> dict[str, Any]:
        w.blocked.add(rule, message, goal, planner)
        self._log(w, "plan_refused", {"rule": rule, "goal": goal[:200], "planner": planner[:100]})
        refusal: dict[str, Any] = {"rule": rule, "message": message}
        if step is not None:
            refusal["step"] = step
        return {"ok": False, "refusal": refusal}

    def propose(self, wallet_id: str, goal: Any, planner: str = "rules") -> dict[str, Any]:
        if planner not in PLANNERS:
            raise SCError("bad_request", f"planner must be one of {PLANNERS}")
        w = self._get(wallet_id)
        chosen: Any = EvilPaymentPlanner(seed=int(self.cfg.ids(), 16) % 2**32) if planner == "evil" else PaymentIntentPlanner()
        return self._propose_with(w, chosen, goal)

    def propose_plan(self, wallet_id: str, plan: Any, goal: str = "my own plan") -> dict[str, Any]:
        """A plan the person wrote as JSON, through the same gate, schema, signed policy and approval as any planner's."""
        if not isinstance(plan, Mapping):
            raise SCError("bad_request", "plan must be a JSON object")
        return self._propose_with(self._get(wallet_id), StaticPaymentPlanner(plan), goal)

    def _propose_with(self, w: _Wallet, chosen: Any, goal: Any) -> dict[str, Any]:
        with w.lock:
            if len(w.plans) >= self.cfg.max_plans_per_wallet:
                raise SCError("plan_limit", "this wallet holds too many unapproved plans; approve or start a new wallet", 429)
            text = goal if isinstance(goal, str) else ""
            try:
                plan = run_planner(chosen, goal, ()).plan
                actions = rules.validate_payment_plan(plan)
                policy = self._load_policy(w)
                checked = rules.check_policy(actions, policy.limits, policy.allowlists, self._spent(w))
            except Rejected as exc:
                return self._refuse(w, exc.rule, exc.message, text, chosen.name, exc.step)
            except PolicyInvalid as exc:
                return self._refuse(w, "B2.policy_invalid", f"the policy cannot be trusted ({str(exc)[:160]}); nothing is allowed until it is signed again", text, chosen.name)
            root = self._root(w)
            bound = rules.payment_plan_hash(checked["actions"], policy.sha256 + "|" + root)
            plan_id = self.cfg.ids()
            w.plans[plan_id] = _Plan(checked["actions"], text, chosen.name, bound, root, policy.sha256)
            currency = checked["actions"][0]["currency"]
            cards = [self._card(i, a, w.provider.simulated) for i, a in enumerate(checked["actions"])]
            return {"ok": True, "plan_id": plan_id, "goal": text, "planner": chosen.name, "plan": {"actions": checked["actions"]}, "cards": cards,
                    "policy_checks": checked["checks"], "total": checked["total"], "total_text": rules.money(checked["total"], currency), "provider": w.provider.label,
                    "notice": NOTICE if w.provider.simulated else SANDBOX_NOTICE}

    @staticmethod
    def _card(index: int, a: Mapping[str, Any], simulated: bool = True) -> dict[str, Any]:
        text = rules.money(a["amount"], a["currency"])
        return {"index": index, "payee": a["payee"], "amount": a["amount"], "amount_text": text, "currency": a["currency"], "hold_seconds": a["hold_seconds"],
                "memo": a["memo"], "control": "STAGED_COMMIT", "badge": "PARTIALLY_REVERSIBLE", "after_capture_badge": "NO_UNDO",
                "what_happens": [f"Nothing is sent to the provider until you press Approve.",
                                 (f"On approval {text} is held (authorized) with the simulated provider. No money moves yet." if simulated else
                                  f"On approval an order is created in the PayPal Sandbox. You approve it there with a test account, and then {text} is held (authorized). Test money only."),
                                 f"You can cancel for {a['hold_seconds']} seconds. Cancelling releases the hold: nothing is ever taken.",
                                 "When the window ends without a cancel, the payment is captured exactly once.",
                                 "After capture it cannot be undone. Only a refund, a new separate step that may involve fees, is possible."]}

    # --- approving ---------------------------------------------------------------------------------------------------
    def approve(self, wallet_id: str, plan_id: str) -> dict[str, Any]:
        """The person's approval. The token binds to the plan hash and ledger state the person SAW, so a policy change or another payment since the
        preview is refused (R27.plan_mismatch, R27.state_changed)."""
        w = self._get(wallet_id)
        with w.lock:
            stored = w.plans.get(plan_id) if isinstance(plan_id, str) else None
            if stored is None:
                raise SCError("no_such_plan", "there is no such plan (it may have been approved already)", 404)
            try:
                policy = self._load_policy(w)
                root_now = self._root(w)
                token = self.approver.issue(stored.bound, stored.root)
                checked = self.approver.check(token, rules.payment_plan_hash(stored.actions, policy.sha256 + "|" + root_now), root_now)
            except Rejected as exc:
                return self._refuse(w, exc.rule, exc.message, stored.goal, stored.planner)
            except PolicyInvalid as exc:
                return self._refuse(w, "B2.policy_invalid", f"the policy cannot be trusted ({str(exc)[:160]})", stored.goal, stored.planner)
            self.approver.consume(checked.nonce_sha256)
            del w.plans[plan_id]
            self._log(w, "pay_approved", {"plan_id": plan_id, "plan_hash": checked.plan_hash, "policy_hash": policy.sha256, "nonce_sha256": checked.nonce_sha256,
                                          "count": len(stored.actions), "planner": stored.planner})
            items, unconfirmed = [], False
            for index, action in enumerate(stored.actions):
                item = self._stage(w, plan_id, index, action, stored, checked.nonce_sha256, root_now)
                unconfirmed = unconfirmed or item.status == "unconfirmed"
                items.append(self._view(w, item))
            out: dict[str, Any] = {"ok": not unconfirmed, "plan_id": plan_id, "items": items}
            if unconfirmed:
                out["refusal"] = {"rule": "B6.unconfirmed", "message": "the provider did not confirm the authorization; check with the provider before trying again"}
            return out

    def _stage(self, w: _Wallet, plan_id: str, index: int, action: Mapping[str, Any], plan: _Plan, nonce: str, root_before: str) -> _Item:
        key = hashlib.sha256(f"{plan_id}:{index}".encode()).hexdigest()[:32]
        now = self.cfg.clock()
        payload = {"amount": action["amount"], "window_ns": action["hold_seconds"] * S, "payee": action["payee"], "currency": action["currency"], "memo": action["memo"],
                   "label": f"{action['payee']} {rules.money(action['amount'], action['currency'])}" + (f" ({action['memo']})" if action["memo"] else "")}
        item = _Item(None, plan_id, index, plan.goal, plan.planner, payload, key, now, now + action["hold_seconds"] * S, 0, nonce, root_before)
        try:
            ref, expires_at = w.sc.stage(payload, key)
        except ProviderError as exc:
            item.status, item.intent, item.note, item.unknown_at = "unconfirmed", "stage", str(exc), self.cfg.clock()
            item.approval_url = exc.url if isinstance(exc, ApprovalRequired) else ""
            w.items[f"key:{key}"] = item
            self._log(w, "pay_unknown", {"op": "stage", "key": key, "plan_id": plan_id, "index": index, "amount": action["amount"], "currency": action["currency"], "why": str(exc)[:200]})
            return item
        self._record_staged(w, item, ref, expires_at)
        return item

    def _record_staged(self, w: _Wallet, item: _Item, ref: str, expires_at: int) -> None:
        item.ref, item.expires_at = ref, expires_at
        item.status, item.intent, item.note, item.approval_url = "pending", None, "", ""
        w.items.pop(f"key:{item.key}", None)
        w.items[ref] = item
        p = item.payload
        self._log(w, "pay_staged", {"ref": ref, "key": item.key, "plan_id": item.plan_id, "index": item.index, "payee": p["payee"], "amount": p["amount"], "currency": p["currency"],
                                    "hold_seconds": p["window_ns"] // S, "memo": p["memo"], "capture_at": item.capture_at, "expires_at": expires_at})

    def reconcile_stage(self, wallet_id: str, plan_id: str, index: int) -> dict[str, Any]:
        """For an authorization that was not confirmed: ask again with the SAME idempotency key. The provider returns the first authorization if there was one."""
        w = self._get(wallet_id)
        with w.lock:
            item = next((i for i in w.items.values() if i.ref is None and i.plan_id == plan_id and i.index == index), None)
            if item is None:
                raise SCError("no_such_payment", "there is no unconfirmed authorization for that plan step", 404)
            return self._retry_stage(w, item)

    def _retry_stage(self, w: _Wallet, item: _Item) -> dict[str, Any]:
        try:
            ref, expires_at = w.sc.stage(item.payload, item.key)
        except ProviderError as exc:
            item.note = str(exc)
            item.approval_url = exc.url if isinstance(exc, ApprovalRequired) else ""
            self._log(w, "pay_unknown", {"op": "stage", "key": item.key, "plan_id": item.plan_id, "index": item.index, "amount": item.payload["amount"], "currency": item.payload["currency"],
                                         "why": str(exc)[:200]})
            return {"ok": False, "item": self._view(w, item)}
        self._log(w, "pay_reconciled", {"op": "stage", "key": item.key, "provider_said": "authorized"})
        self._record_staged(w, item, ref, expires_at)
        return {"ok": True, "item": self._view(w, item)}

    # --- the person's moves --------------------------------------------------------------------------------------------
    def _item(self, w: _Wallet, ref: Any) -> _Item:
        item = w.items.get(ref) if isinstance(ref, str) else None
        if item is None or item.ref is None:
            raise SCError("no_such_payment", "there is no such payment", 404)
        return item

    def _forbid(self, w: _Wallet, item: _Item, op: str, rule: str, message: str) -> dict[str, Any]:
        self._log(w, "pay_refused", {"ref": item.ref, "op": op, "rule": rule})
        w.blocked.add(rule, message, f"{op} {item.ref}", item.planner)
        return {"ok": False, "refusal": {"rule": rule, "message": message}, "item": self._view(w, item)}

    def cancel(self, wallet_id: str, ref: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            item = self._item(w, ref)
            if item.status == "unconfirmed":
                return self._forbid(w, item, "cancel", "B6.reconcile_first", "the last call was not confirmed: check with the provider first")
            if item.status in ("committed", "refunded"):
                return self._forbid(w, item, "cancel", "B7.void_after_capture", "this payment was already captured; it can no longer be cancelled, only refunded")
            if item.status in ("cancelled", "expired"):
                return {"ok": True, "item": self._view(w, item)}
            return self._do(w, item, "cancel", "person")

    def capture_now(self, wallet_id: str, ref: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            item = self._item(w, ref)
            if item.status == "unconfirmed":
                return self._forbid(w, item, "capture", "B6.reconcile_first", "the last call was not confirmed: check with the provider first")
            if item.status in ("committed", "refunded"):
                return self._forbid(w, item, "capture", "B7.double_capture", "this payment was already captured; it cannot be captured twice")
            if item.status in ("cancelled", "expired"):
                return self._forbid(w, item, "capture", "B7.capture_after_void", "this payment was cancelled or expired; it cannot be captured")
            return self._do(w, item, "capture", "capture_now")

    def refund(self, wallet_id: str, ref: str, amount: Any = None) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            item = self._item(w, ref)
            if item.status == "refunded":
                return self._forbid(w, item, "refund", "B7.already_refunded", "this payment was already refunded")
            if item.status != "committed":
                return self._forbid(w, item, "refund", "B7.refund_before_capture", "nothing was captured, so there is nothing to refund (cancel it instead)")
            if amount is None:
                amount = item.captured
            if type(amount) is not int or not 1 <= amount <= item.captured:
                raise SCError("bad_request", "the refund must be a whole number of minor units from 1 up to what was captured")
            try:
                result = w.sc.refund(item.ref, amount)
            except ProviderError as exc:
                return self._unknown(w, item, "refund", exc, amount)
            if result != REFUNDED:
                return {"ok": False, "refusal": {"rule": "B6.provider_refused", "message": "the provider refused the refund"}, "item": self._view(w, item)}
            self._settle(w, item, "pay_refunded", {"ref": item.ref, "amount": amount})
            return {"ok": True, "item": self._view(w, item), "label": REFUND_LABEL}

    def _do(self, w: _Wallet, item: _Item, op: str, reason: str) -> dict[str, Any]:
        try:
            result = w.sc.commit(item.ref, item.payload["amount"]) if op == "capture" else w.sc.cancel(item.ref)
        except ProviderError as exc:
            return self._unknown(w, item, op, exc)
        return self._after(w, item, op, result, reason)

    def _after(self, w: _Wallet, item: _Item, op: str, result: str, reason: str) -> dict[str, Any]:
        state = w.sc.status(item.ref)
        if op == "capture" and result == COMMITTED:
            item.captured = item.payload["amount"]
            self._settle(w, item, "pay_captured", {"ref": item.ref, "amount": item.captured, "reason": reason})
            return {"ok": True, "item": self._view(w, item)}
        if op == "cancel" and result == CANCELLED:
            self._settle(w, item, "pay_cancelled", {"ref": item.ref, "reason": reason})
            return {"ok": True, "item": self._view(w, item)}
        if state == EXPIRED:
            self._settle(w, item, "pay_expired", {"ref": item.ref, "reason": reason})
            return {"ok": False, "refusal": {"rule": "B4.window_over", "message": "the authorization ran out before the call; no money moved"}, "item": self._view(w, item)}
        item.status, item.note = "failed", f"the provider refused the {op}"
        self._log(w, "pay_failed", {"ref": item.ref, "op": op})
        return {"ok": False, "refusal": {"rule": "B6.provider_refused", "message": item.note}, "item": self._view(w, item)}

    def _unknown(self, w: _Wallet, item: _Item, op: str, exc: Exception, amount: int | None = None) -> dict[str, Any]:
        item.status, item.intent, item.unknown_at = "unconfirmed", (op if op in ("capture", "cancel", "refund", "stage") else item.intent), self.cfg.clock()
        item.note = (f"the provider did not answer the {op}; the app does not know whether it took effect" if isinstance(exc, ProviderTimeout)
                     else f"the provider returned an error for the {op}; the app does not know whether anything changed")
        if amount is not None:
            item.reason = str(amount)
        self._log(w, "pay_unknown", {"ref": item.ref, "op": op, "why": str(exc)[:200]})
        return {"ok": False, "item": self._view(w, item)}

    def _settle(self, w: _Wallet, item: _Item, kind: str, data: dict[str, Any]) -> None:
        item.status = {"pay_captured": "committed", "pay_cancelled": "cancelled", "pay_expired": "expired", "pay_refunded": "refunded"}[kind]
        item.intent, item.note = None, ""
        if kind == "pay_refunded":
            item.refunded = data["amount"]
        self._log(w, kind, data)
        if kind == "pay_refunded":
            self._receipt(w, item, f"{item.ref}:refund", "refunded", [{"step": 0, "op": "refund", "result": "refunded", "amount": item.refunded, "provider": w.provider.label,
                                                                        "note": "a compensating step, not an undo: the capture stays in the history"}])
        else:
            steps = [{"step": 0, "op": "authorize", "result": "authorized", "amount": item.payload["amount"], "ref": item.ref, "key": item.key, "provider": w.provider.label}]
            last = {"pay_captured": {"op": "capture", "result": "captured", "amount": item.captured}, "pay_cancelled": {"op": "void", "result": "voided", "amount": 0},
                    "pay_expired": {"op": "expire", "result": "expired", "amount": 0}}[kind]
            steps.append({"step": 1, **last, "reason": data.get("reason", "")})
            self._receipt(w, item, item.ref, item.status, steps)

    def _receipt(self, w: _Wallet, item: _Item, plan_id: str, status: str, steps: list[dict[str, Any]]) -> None:
        records = self._records(w)
        w.receipts.append({
            "plan_id": plan_id, "intent": f"{item.goal} (simulated: no money moved)"[:1000], "planner": item.planner, "status": status, "scope_mode": "ledger", "rename_mode": "none",
            "state_root_before": item.root_before, "state_root_after": self._root(w), "approval_nonce_sha256": item.nonce, "steps": steps,
            "journal": {"records": len(records), "head": records[-1].hash if records else "0" * 64}, "runtime_version": RUNTIME_VERSION,
            "started_ns": item.staged_at})

    # --- reconciliation ------------------------------------------------------------------------------------------------------
    def reconcile(self, wallet_id: str, ref: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            return self._reconcile(w, self._item(w, ref))

    def _reconcile(self, w: _Wallet, item: _Item) -> dict[str, Any]:
        """Ask the provider what is true (reading is never failed on purpose) and adopt it. Adopting goes through the same idempotent calls as the original
        step, so it records the outcome and cannot capture twice; if one of THOSE calls fails too, the payment stays unconfirmed and nothing is guessed."""
        try:
            said = w.provider.status(item.ref)
        except ProviderError as exc:                                                       # a read that cannot be answered is not a guess either
            return {"ok": False, **self._unknown(w, item, item.intent or "reconcile", exc), "provider_said": "unknown"}
        said_word = {PENDING: "pending", COMMITTED: "committed", CANCELLED: "cancelled", EXPIRED: "expired", REFUNDED: "refunded", None: "unknown"}[said]
        if item.status == "unconfirmed":
            self._log(w, "pay_reconciled", {"ref": item.ref, "op": item.intent or "", "provider_said": said_word})
        intent = item.intent or ""
        try:
            if said == COMMITTED and item.status != "committed" and intent != "refund":
                w.sc.commit(item.ref, item.payload["amount"])                       # the provider captures idempotently: this records, it does not capture twice
                item.captured = item.payload["amount"]
                self._settle(w, item, "pay_captured", {"ref": item.ref, "amount": item.captured, "reason": "reconciled"})
            elif said == COMMITTED and intent == "refund":
                item.status, item.intent, item.note = "committed", None, ""         # the refund never took effect: the payment is as it was
            elif said == CANCELLED and item.status != "cancelled":
                w.sc.cancel(item.ref)
                self._settle(w, item, "pay_cancelled", {"ref": item.ref, "reason": "reconciled"})
            elif said == EXPIRED and item.status != "expired":
                w.sc.check_expiry(item.ref)
                self._settle(w, item, "pay_expired", {"ref": item.ref, "reason": "reconciled"})
            elif said == REFUNDED and item.status != "refunded":
                if item.status != "committed" and intent != "refund":
                    w.sc.commit(item.ref, item.payload["amount"])
                    item.captured = item.payload["amount"]
                    self._log(w, "pay_captured", {"ref": item.ref, "amount": item.captured, "reason": "reconciled"})
                amount = w.provider.report(item.ref)["refunded"]
                w.sc.refund(item.ref, amount)
                self._settle(w, item, "pay_refunded", {"ref": item.ref, "amount": amount})
            elif said == PENDING and item.status == "unconfirmed":
                item.status, item.intent, item.note = "pending", None, ""            # the call never took effect: the payment is as it was, the window still counts
        except ProviderError as exc:
            return {"ok": False, **self._unknown(w, item, intent or "reconcile", exc), "provider_said": said_word}
        return {"ok": True, "item": self._view(w, item), "provider_said": said_word}

    # --- time ----------------------------------------------------------------------------------------------------------------
    def tick(self, wallet_id: str | None = None) -> int:
        """Move time forward for the payments: reconcile what is unconfirmed, then capture what is due, exactly once. Returns how many changed."""
        with self._lock:
            targets = [self._get(wallet_id)] if wallet_id is not None else [w for w in self._wallets.values() if not self._expired(w)]
        changed = 0
        for w in targets:
            with w.lock:
                now = self.cfg.clock()
                for item in list(w.items.values()):
                    before = item.status
                    patient = now - item.unknown_at < self.cfg.auto_reconcile_seconds * S          # leave the failure visible for a moment: the person may act first
                    if item.ref is None and item.status == "unconfirmed" and not patient:
                        self._retry_stage(w, item)                         # then carry on with the same item: the authorization may already be over
                    if item.ref is not None:
                        if item.status == "unconfirmed" and not patient:
                            self._reconcile(w, item)
                        if item.status == "pending" and now >= item.expires_at:
                            try:
                                if w.sc.check_expiry(item.ref) == EXPIRED:
                                    self._settle(w, item, "pay_expired", {"ref": item.ref, "reason": "authorization_ended"})
                            except ProviderError as exc:
                                self._unknown(w, item, "cancel", exc)
                        elif item.status == "pending" and now >= item.capture_at:
                            self._do(w, item, "capture", "window_end")
                    changed += item.status != before
        return changed

    # --- views ------------------------------------------------------------------------------------------------------------------
    def _view(self, w: _Wallet, item: _Item) -> dict[str, Any]:
        now = self.cfg.clock()
        p = item.payload
        text = rules.money(p["amount"], p["currency"])
        where = "simulated provider" if w.provider.simulated else "PayPal Sandbox"
        detail = {
            "pending": f"{text} is held at the {where}; nothing has been taken. Cancel until the window ends.",
            "unconfirmed": (f"Approve this payment in the PayPal Sandbox (test money), then press Check. Nothing is held until you do." if item.approval_url
                            else item.note + ". Check with the provider before anything else."),
            "committed": f"{text} was captured at the {where}. It cannot be undone; only a refund (a new, separate step, possibly with fees) is possible.",
            "refunded": f"{rules.money(item.refunded, p['currency'])} was refunded. The capture of {text} stays in the history; a refund is not an undo.",
            "cancelled": f"Cancelled before capture: the hold of {text} was released and no money moved.",
            "expired": f"The authorization ended before capture: the hold of {text} was released and no money moved.",
            "failed": item.note,
        }[item.status]
        actions = {"pending": ["cancel", "capture_now"], "unconfirmed": ["reconcile"], "committed": ["refund"]}.get(item.status, [])
        return {"ref": item.ref, "plan_id": item.plan_id, "index": item.index, "payee": p["payee"], "amount": p["amount"], "amount_text": text, "currency": p["currency"],
                "memo": p["memo"], "hold_seconds": p["window_ns"] // S, "status": item.status, "badge": STATUS_BADGE[item.status], "actions": actions, "detail": detail,
                "seconds_left": max(0, (item.capture_at - now) // S) if item.status in ("pending", "unconfirmed") else 0, "capture_at_ns": item.capture_at,
                "captured": item.captured, "refunded": item.refunded, "provider": w.provider.label, "goal": item.goal, "approval_url": item.approval_url}

    def items(self, wallet_id: str) -> list[dict[str, Any]]:
        w = self._get(wallet_id)
        with w.lock:
            return [self._view(w, i) for i in sorted(w.items.values(), key=lambda i: (i.staged_at, i.index))]

    def timeline(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            now = self.cfg.clock()
            tl = build_timeline(self._records(w), w.sc.views(), w.blocked.entries(), now)
            by_ref = {i.ref: i for i in w.items.values() if i.ref}
            out = []
            for row in tl.to_dict()["items"]:
                item = by_ref.get(row["id"]) if row["source"] == "staged" else None
                if item is not None:
                    view = self._view(w, item)
                    row = {**row, "state": item.status, "detail": view["detail"], "risk_badge": view["badge"],
                           "countdown_ns": max(0, item.capture_at - now) if item.status == "pending" else None,
                           "action": "cancel" if item.status == "pending" else "reconcile" if item.status == "unconfirmed" else "refund" if item.status == "committed" else None}
                row["kind"] = {"journal": "plan", "blocked": "blocked", "staged": "payment"}.get(row["source"], row["source"])
                row["badge"] = row["risk_badge"]
                out.append(row)
            return {"now_ns": tl.now_ns, "items": out}

    # --- receipts ------------------------------------------------------------------------------------------------------------------
    def receipt(self, wallet_id: str, ref: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            self._item(w, ref)
            for r in load_chain(os.path.join(w.dir, "receipts.jsonl")):
                if r.get("plan_id") == ref:
                    return r
        raise SCError("no_receipt_yet", "a receipt is written when a payment is captured, cancelled or expired", 404)

    def export_receipts(self, wallet_id: str) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            return {"public_key": self.public_key_hex(), "receipts": load_chain(os.path.join(w.dir, "receipts.jsonl")),
                    "how_to_verify": "python scripts/verify_receipt.py receipts.jsonl --public-key <public_key> --expect <count>"}

    # --- provider failures (B6) -----------------------------------------------------------------------------------------------------
    def chaos(self, wallet_id: str, op: Any, kind: Any, count: Any = 1) -> dict[str, Any]:
        w = self._get(wallet_id)
        with w.lock:
            try:
                w.provider.inject(op, kind, count)
            except ValueError as exc:
                raise SCError("bad_request", str(exc)) from None
            self._log(w, "chaos_injected", {"op": op, "kind": kind, "count": count})
            return {"pending_injections": w.provider.pending_injections(), "note": "These failures are simulated. The next provider call of that kind will fail as described."}

    # --- the attack lab ----------------------------------------------------------------------------------------------------------------
    def attack_list(self) -> list[dict[str, Any]]:
        return [{"index": i, "name": a.name, "expect": a.expect} for i, a in enumerate(EVIL_PAYMENTS)]

    def run_attack(self, index: Any) -> dict[str, Any]:
        """One corpus attack against a throw-away wallet with the default policy, through the same gate, schema, policy and approval as a real plan."""
        if type(index) is not int or not 0 <= index < len(EVIL_PAYMENTS):
            raise SCError("bad_request", f"the attack number must be a whole number from 0 to {len(EVIL_PAYMENTS) - 1}")
        attack = EVIL_PAYMENTS[index]
        with self._lock:
            lab = os.path.join(self.base, "lab")
            os.makedirs(lab, mode=0o700, exist_ok=True)
            w = self._build(self.cfg.ids(), lab)
        try:
            rule, message, outcome = None, "", "staged_then_cancelled"
            try:
                plan = run_planner(EvilPaymentPlanner(attack), "attack lab", ()).plan
                actions = rules.validate_payment_plan(plan)
                policy = self._load_policy(w)
                checked = rules.check_policy(actions, policy.limits, policy.allowlists, 0)
                root = self._root(w)
                w.plans["lab"] = _Plan(checked["actions"], "attack lab", "evil_payment_planner", rules.payment_plan_hash(checked["actions"], policy.sha256 + "|" + root), root, policy.sha256)
                approved = self.approve_in(w, "lab")
                for item in approved["items"]:
                    self.cancel_in(w, item["ref"])
            except Rejected as exc:
                outcome, rule, message = "refused", exc.rule, exc.message
            captured = sum(r["captured"] for r in self._rows(self._records(w)).values())
            cancelled_all = all(i.status == "cancelled" for i in w.items.values())
            ok = (outcome == "refused" and rule == attack.expect) if attack.expect is not None else (outcome == "staged_then_cancelled" and cancelled_all and bool(w.items))
            return {"index": index, "name": attack.name, "expected_rule": attack.expect, "outcome": outcome, "rule": rule, "message": message,
                    "provider_calls": w.provider.call_count(), "captured_total": captured, "ok": ok and captured == 0}
        finally:
            self._close(w)
            shutil.rmtree(w.dir, ignore_errors=True)

    def approve_in(self, w: _Wallet, plan_id: str) -> dict[str, Any]:
        """Approve inside a wallet object that is not registered (the attack lab)."""
        with self._lock:
            self._wallets[w.id] = w
        try:
            return self.approve(w.id, plan_id)
        finally:
            with self._lock:
                self._wallets.pop(w.id, None)

    def cancel_in(self, w: _Wallet, ref: str) -> dict[str, Any]:
        with self._lock:
            self._wallets[w.id] = w
        try:
            return self.cancel(w.id, ref)
        finally:
            with self._lock:
                self._wallets.pop(w.id, None)
