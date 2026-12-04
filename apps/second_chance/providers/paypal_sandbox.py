"""PayPalSandboxProvider: the provider port of `bones.commit` (stage, commit, cancel, refund, status) on PayPal's REST APIs, SANDBOX ONLY.

Flow, after PayPal's "authorize and capture later" pattern (Orders v2 with intent AUTHORIZE, then Payments v2):
  stage    create an order (one per idempotency key, `PayPal-Request-Id`). A buyer must approve it at PayPal first: until then `stage` raises
           `ApprovalRequired` with the sandbox link, which the app shows as an unconfirmed payment; after the approval the same call authorizes it.
  commit   capture the authorization once (`final_capture`), never above the authorized amount
  cancel   void the authorization (refused after capture)
  refund   refund the capture, never above it
  status   read the order, the authorization and the capture and answer in the port's words

Safety: the constructor accepts only `https://api-m.sandbox.paypal.com`; any other host (live PayPal included) is refused, so no real money can be moved.
Credentials come from the caller (the server reads environment variables) and never appear in `repr`, errors or logs. An answer that did not arrive, or a
5xx, is a `ProviderTimeout`: the outcome is unknown and the app must ask `status` before doing anything else. A clear 4xx refusal is `FAILED`.

Written from PayPal's published OpenAPI files and tested against `tests/unit/fake_paypal.py`, a stand-in of OUR making. It is proven against the real
sandbox only when `scripts/paypal_sandbox_check.py` has been run with real sandbox credentials."""
from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED

from .simulated import ProviderError, ProviderTimeout

SANDBOX_API = "https://api-m.sandbox.paypal.com"
SANDBOX_PAGE_PREFIX = "https://www.sandbox.paypal.com/"
CURRENCIES = ("USD", "EUR")                                      # two minor digits; the policy of the app allows only these
S = 10**9
TOKEN_MARGIN_NS = 60 * S
MAX_BODY = 1_000_000

Transport = Callable[[str, str, dict[str, str], "bytes | None"], "tuple[int, bytes]"]


class ApprovalRequired(ProviderError):
    """The order exists but the buyer has not approved it at PayPal yet. Nothing is held. `url` is the sandbox approval page."""

    def __init__(self, url: str) -> None:
        super().__init__("the payment is waiting for the buyer to approve it in the PayPal Sandbox")
        self.url = url


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    """The real transport: HTTPS with a timeout. Network failures propagate as OSError and become a ProviderTimeout."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:                 # noqa: S310 (the host is checked in the constructor)
            return response.status, response.read(MAX_BODY)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(MAX_BODY)


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string")
    return value


def _pos_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _value(minor: int) -> str:
    return f"{minor // 100}.{minor % 100:02d}"


def _minor(text: Any) -> int | None:
    if not isinstance(text, str) or text.count(".") != 1:
        return None
    whole, frac = text.split(".")
    return int(whole) * 100 + int(frac) if whole.isdigit() and frac.isdigit() and len(frac) == 2 else None


class PayPalSandboxProvider:
    label = "PayPal Sandbox"
    simulated = False

    def __init__(self, clock: Callable[[], int], client_id: Any, client_secret: Any, *, transport: Transport = urllib_transport, grace_ns: int = 60 * S,
                 base_url: str = SANDBOX_API, return_url: str = "http://127.0.0.1:8001/", cancel_url: str = "http://127.0.0.1:8001/") -> None:
        if base_url != SANDBOX_API:
            raise ValueError("only the PayPal sandbox host is allowed; this provider never talks to live PayPal")
        if type(grace_ns) is not int or grace_ns < 0:
            raise ValueError("grace_ns must be a whole number of nanoseconds, zero or more")
        self._id, self._secret = _text(client_id, "the client id"), _text(client_secret, "the client secret")
        for url in (return_url, cancel_url):
            _text(url, "return and cancel addresses")
        self._clock, self._grace, self._transport = clock, grace_ns, transport
        self._return, self._cancel = return_url, cancel_url
        self._lock = threading.RLock()
        self._token: str | None = None
        self._token_until = 0
        self._orders: dict[str, str] = {}                  # idempotency key -> order id
        self._auth: dict[str, str] = {}                    # order id -> authorization id
        self._cap_ids: dict[str, set[str]] = {}            # order id -> capture ids this app created
        self._cap: dict[str, str] = {}                     # order id -> the capture id that counts
        self._info: dict[str, dict[str, Any]] = {}         # order id -> what the app knows (amounts, times, key, last state)
        self._calls = 0

    def __repr__(self) -> str:
        return f"PayPalSandboxProvider(host={SANDBOX_API}, orders={len(self._info)})"

    # --- failure injection exists only on the simulation ----------------------------------------------------------------------------
    def inject(self, op: str, kind: str, count: int = 1) -> None:
        raise ValueError("failure injection exists only on the simulated provider; the PayPal Sandbox fails when it fails")

    def pending_injections(self) -> int:
        return 0

    # --- HTTP -------------------------------------------------------------------------------------------------------------------------
    def _fetch_token(self) -> str:
        basic = base64.b64encode(f"{self._id}:{self._secret}".encode()).decode()
        headers = {"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        try:
            status, raw = self._transport("POST", SANDBOX_API + "/v1/oauth2/token", headers, b"grant_type=client_credentials")
        except (OSError, TimeoutError):
            raise ProviderTimeout("PayPal Sandbox did not answer the sign-in") from None
        if status in (400, 401):
            raise ProviderError("PayPal Sandbox did not accept the credentials")
        if status != 200:
            raise ProviderTimeout("PayPal Sandbox could not sign in right now")
        try:
            body = json.loads(raw)
            token, ttl = body["access_token"], int(body.get("expires_in", 300))
        except (ValueError, KeyError, TypeError):
            raise ProviderTimeout("PayPal Sandbox sent an answer that cannot be read") from None
        self._token, self._token_until = token, self._clock() + max(0, ttl * S - TOKEN_MARGIN_NS)
        return token

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, request_id: str | None = None) -> tuple[int, dict[str, Any]]:
        """One authenticated call. Returns (status, json) for 2xx and 4xx. A lost answer or a 5xx is a ProviderTimeout (outcome unknown)."""
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        if method == "POST":
            self._calls += 1
        for attempt in (0, 1):
            token = self._token if self._token and self._clock() < self._token_until else self._fetch_token()
            headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            if request_id:
                headers["PayPal-Request-Id"] = request_id
            try:
                status, raw = self._transport(method, SANDBOX_API + path, headers, data)
            except (OSError, TimeoutError):
                raise ProviderTimeout(f"PayPal Sandbox did not answer ({method} {path.split('?')[0].rsplit('/', 1)[-1]})") from None
            if status == 401 and attempt == 0:
                self._token = None                                     # revoked or expired early: sign in again once
                continue
            if status == 401:
                raise ProviderError("PayPal Sandbox did not accept the credentials")
            if status >= 500 or status == 429:
                raise ProviderTimeout(f"PayPal Sandbox answered {status}; the outcome is not known")
            try:
                return status, (json.loads(raw) if raw else {})
            except ValueError:
                raise ProviderTimeout("PayPal Sandbox sent an answer that cannot be read") from None
        raise ProviderError("PayPal Sandbox did not accept the credentials")          # unreachable; keeps the type checker satisfied

    @staticmethod
    def _issue(body: dict[str, Any]) -> str:
        details = body.get("details") if isinstance(body, dict) else None
        return str(details[0].get("issue", "")) if isinstance(details, list) and details and isinstance(details[0], dict) else ""

    # --- the port ----------------------------------------------------------------------------------------------------------------------
    def stage(self, payload: dict[str, Any], idempotency_key: str) -> tuple[str, int]:
        if not isinstance(payload, dict) or not _pos_int(payload.get("amount")) or not _pos_int(payload.get("window_ns")):
            raise ValueError("a payment needs a positive whole 'amount' (minor units) and a positive 'window_ns'")
        if payload.get("currency") not in CURRENCIES:
            raise ValueError(f"the PayPal Sandbox provider handles only {', '.join(CURRENCIES)}")
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise ValueError("an idempotency key is needed")
        with self._lock:
            order_id = self._orders.get(idempotency_key)
            if order_id is None:
                text = f"Staged Pay test payment to {payload.get('payee', '')} {payload.get('memo', '')}".strip()[:120]
                status, body = self._call("POST", "/v2/checkout/orders", {
                    "intent": "AUTHORIZE",
                    "purchase_units": [{"reference_id": idempotency_key[:32], "custom_id": idempotency_key[:120], "description": text,
                                        "amount": {"currency_code": payload["currency"], "value": _value(payload["amount"])}}],
                    "payment_source": {"paypal": {"experience_context": {"return_url": self._return, "cancel_url": self._cancel, "user_action": "PAY_NOW",
                                                                         "shipping_preference": "NO_SHIPPING"}}}}, request_id=idempotency_key)
                if status not in (200, 201) or not isinstance(body.get("id"), str):
                    raise ProviderError("PayPal Sandbox refused to create the order")
                order_id = body["id"]
                self._orders[idempotency_key] = order_id
                self._info[order_id] = {"key": idempotency_key, "authorized": payload["amount"], "currency": payload["currency"], "captured": 0, "refunded": 0,
                                        "window_ns": payload["window_ns"], "staged_at": self._clock(), "expires_at": 0, "state": "PENDING_APPROVAL"}
                if body.get("status") not in ("APPROVED", "COMPLETED"):
                    raise ApprovalRequired(self._approval_url(body, order_id))
            info = self._info[order_id]
            if info["expires_at"]:
                return order_id, info["expires_at"]                     # already authorized: the same key changes nothing
            status, order = self._call("GET", f"/v2/checkout/orders/{order_id}")
            state = order.get("status")
            if status == 404 or state == "VOIDED":
                raise ProviderError("the order was cancelled at PayPal Sandbox")
            if state not in ("APPROVED", "COMPLETED"):
                raise ApprovalRequired(self._approval_url(order, order_id))
            if state == "APPROVED":
                status, order = self._call("POST", f"/v2/checkout/orders/{order_id}/authorize", request_id=idempotency_key + ":authorize")
                if status not in (200, 201):
                    if self._issue(order) == "PAYER_ACTION_REQUIRED":
                        raise ApprovalRequired(self._approval_url(order, order_id))
                    raise ProviderError("PayPal Sandbox refused to authorize the order")
            auth_id = self._authorization_id(order)
            if auth_id is None:
                raise ProviderError("PayPal Sandbox did not return an authorization")
            self._auth[order_id] = auth_id
            info["state"], info["expires_at"] = "AUTHORIZED", self._clock() + info["window_ns"] + self._grace
            return order_id, info["expires_at"]

    @staticmethod
    def _approval_url(body: dict[str, Any], order_id: str) -> str:
        for link in body.get("links") or []:
            if isinstance(link, dict) and link.get("rel") in ("payer-action", "approve") and str(link.get("href", "")).startswith(SANDBOX_PAGE_PREFIX):
                return link["href"]
        return f"{SANDBOX_PAGE_PREFIX}checkoutnow?token={order_id}"

    @staticmethod
    def _authorization_id(order: dict[str, Any]) -> str | None:
        for unit in order.get("purchase_units") or []:
            for auth in ((unit.get("payments") or {}).get("authorizations") or []) if isinstance(unit, dict) else []:
                if isinstance(auth, dict) and isinstance(auth.get("id"), str):
                    return auth["id"]
        return None

    def commit(self, ref: str, amount: int) -> str:
        with self._lock:
            info, auth_id = self._info.get(ref), self._auth.get(ref)
            if info is None or auth_id is None or not _pos_int(amount) or amount > info["authorized"]:
                return FAILED
            if info["state"] == "CAPTURED" and info["captured"]:
                return COMMITTED if amount == info["captured"] else FAILED      # the same capture again changes nothing; another amount is refused
            status, body = self._call("POST", f"/v2/payments/authorizations/{auth_id}/capture", {
                "amount": {"currency_code": info["currency"], "value": _value(amount)}, "final_capture": True}, request_id=f"capture:{ref}")
            if status in (200, 201) and isinstance(body.get("id"), str) and body.get("status") in ("COMPLETED", "PENDING"):
                self._cap_ids.setdefault(ref, set()).add(body["id"])
                self._cap[ref] = body["id"]
                info["captured"], info["state"] = amount, "CAPTURED"
                return COMMITTED
            if self._issue(body) == "PREVIOUSLY_CAPTURED" and info["captured"] == amount:
                return COMMITTED                                        # the same capture again: nothing new happened
            return FAILED

    def cancel(self, ref: str) -> str:
        with self._lock:
            info, auth_id = self._info.get(ref), self._auth.get(ref)
            if info is None:
                return FAILED
            if auth_id is None:                                         # never authorized: nothing is held, so nothing to release
                return CANCELLED if info["state"] == "PENDING_APPROVAL" else FAILED
            status, body = self._call("POST", f"/v2/payments/authorizations/{auth_id}/void", request_id=f"void:{ref}")
            if status in (200, 204) or self._issue(body) == "AUTHORIZATION_VOIDED":
                if info["state"] != "CAPTURED":
                    info["state"] = "VOIDED"
                return CANCELLED if info["state"] == "VOIDED" else FAILED
            return FAILED

    def refund(self, ref: str, amount: int) -> str:
        with self._lock:
            info, cap_id = self._info.get(ref), self._cap.get(ref)
            if info is None or cap_id is None or not _pos_int(amount) or amount > info["captured"]:
                return FAILED
            if info["state"] == "REFUNDED":
                return REFUNDED if amount == info["refunded"] else FAILED
            status, body = self._call("POST", f"/v2/payments/captures/{cap_id}/refund", {"amount": {"currency_code": info["currency"], "value": _value(amount)}},
                                      request_id=f"refund:{ref}")
            if status in (200, 201) and body.get("status") in ("COMPLETED", "PENDING"):
                info["refunded"], info["state"] = amount, "REFUNDED"
                return REFUNDED
            return FAILED

    def status(self, ref: str) -> str | None:
        """What PayPal says now, in the port's words. A read that cannot be answered is a ProviderTimeout, never a guess."""
        with self._lock:
            info = self._info.get(ref)
            if info is None:
                return None
            state = self._read_state(ref, info)
            return {"PENDING_APPROVAL": PENDING, "AUTHORIZED": PENDING, "CAPTURED": COMMITTED, "VOIDED": CANCELLED, "EXPIRED": EXPIRED, "REFUNDED": REFUNDED}[state]

    def _read_state(self, ref: str, info: dict[str, Any]) -> str:
        auth_id = self._auth.get(ref)
        if auth_id is None:
            status, order = self._call("GET", f"/v2/checkout/orders/{ref}")
            if status == 404:
                return info["state"]
            return "VOIDED" if order.get("status") == "VOIDED" else "PENDING_APPROVAL"
        status, auth = self._call("GET", f"/v2/payments/authorizations/{auth_id}")
        if status == 404:
            return info["state"]
        said = auth.get("status")
        if said in ("VOIDED", "DENIED"):
            info["state"] = "VOIDED"
        elif said in ("CAPTURED", "PARTIALLY_CAPTURED"):
            cap_id = self._cap.get(ref)
            state = "CAPTURED"
            if cap_id is not None:
                _, cap = self._call("GET", f"/v2/payments/captures/{cap_id}")
                if cap.get("status") in ("REFUNDED", "PARTIALLY_REFUNDED"):
                    state = "REFUNDED"
            info["state"] = state
        elif said in ("CREATED", "PENDING"):
            info["state"] = "AUTHORIZED"
        return info["state"]

    # --- what the app and the tests read -----------------------------------------------------------------------------------------------
    def report(self, ref: str) -> dict[str, Any] | None:
        with self._lock:
            info = self._info.get(ref)
            if info is None:
                return None
            stale = False
            try:
                self._read_state(ref, info)
            except ProviderError:
                stale = True                                            # the last view this app has; it says so
            state = "AUTHORIZED" if info["state"] == "PENDING_APPROVAL" else info["state"]
            out = {"state": state, "authorized": info["authorized"], "captured": info["captured"], "refunded": info["refunded"], "expires_at": info["expires_at"],
                   "staged_at": info["staged_at"], "key": info["key"]}
            if stale:
                out["stale"] = True
            return out

    def call_count(self) -> int:
        """How many changing calls the app made (reads and sign-in are not counted)."""
        with self._lock:
            return self._calls

    def refs(self) -> list[str]:
        with self._lock:
            return [ref for ref, info in self._info.items() if info["expires_at"]]

    def capture_count(self, ref: str) -> int:
        with self._lock:
            return len(self._cap_ids.get(ref, ()))
