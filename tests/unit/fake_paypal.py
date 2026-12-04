"""A FAKE PayPal sandbox for tests: an in-memory state machine that answers the HTTP calls the adapter makes, shaped after PayPal's published OpenAPI
files (paypal-rest-api-specifications: checkout_orders_v2.json and payments_payment_v2.json): paths, the `PayPal-Request-Id` header, order statuses
CREATED, PAYER_ACTION_REQUIRED, APPROVED, COMPLETED, VOIDED, authorization statuses CREATED, CAPTURED, VOIDED, capture statuses COMPLETED, REFUNDED, the
`payer-action` link, and a 422 for an order that was not approved.

This is OUR reading of those files. It is not PayPal. The adapter has been checked against it, and only against it, until the owner runs
`scripts/paypal_sandbox_check.py` with real sandbox credentials. No network, no credentials."""
from __future__ import annotations

import base64
import itertools
import json
from typing import Any
from urllib.parse import urlsplit

SANDBOX = "https://api-m.sandbox.paypal.com"


class FakePayPal:
    def __init__(self, client_id: str = "test-client", secret: str = "test-secret") -> None:
        self.client_id, self.secret = client_id, secret
        self.ids = itertools.count(1)
        self.orders: dict[str, dict[str, Any]] = {}
        self.auths: dict[str, dict[str, Any]] = {}
        self.caps: dict[str, dict[str, Any]] = {}
        self.by_request: dict[str, tuple[int, dict[str, Any]]] = {}       # PayPal-Request-Id -> the first answer (idempotent replay)
        self.calls: list[tuple[str, str]] = []
        self.token_requests = 0
        self.fail_next: list[str] = []                                    # "timeout_before" | "timeout_after" | "http500" | "http422"
        self.token_ttl = 3600
        self.expired_tokens: set[str] = set()
        self.live_tokens: set[str] = set()

    # --- test controls ----------------------------------------------------------------------------------------------------------
    def approve(self, order_id: str) -> None:
        """The buyer approves at PayPal."""
        self.orders[order_id]["status"] = "APPROVED"

    def revoke_token(self, token: str) -> None:
        self.live_tokens.discard(token)

    # --- the transport the adapter calls -----------------------------------------------------------------------------------------
    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == "api-m.sandbox.paypal.com", url
        path = parts.path
        self.calls.append((method, path))
        if path == "/v1/oauth2/token":
            expected = "Basic " + base64.b64encode(f"{self.client_id}:{self.secret}".encode()).decode()
            if headers.get("Authorization") != expected:
                return 401, json.dumps({"error": "invalid_client"}).encode()
            self.token_requests += 1
            token = f"tok-{self.token_requests}"
            self.live_tokens.add(token)
            return 200, json.dumps({"access_token": token, "token_type": "Bearer", "expires_in": self.token_ttl}).encode()
        if headers.get("Authorization", "")[7:] not in self.live_tokens:
            return 401, json.dumps({"name": "AUTHENTICATION_FAILURE"}).encode()
        kind = self.fail_next.pop(0) if self.fail_next and method == "POST" else None
        if kind == "timeout_before":
            raise TimeoutError("the call never arrived")
        rid = headers.get("PayPal-Request-Id")
        if method == "POST" and rid and rid in self.by_request:
            status, payload = self.by_request[rid]
            return status, json.dumps(payload).encode() if payload is not None else b""
        status, payload = self._route(method, path, json.loads(body) if body else {}, rid)
        if method == "POST" and rid and status < 400:
            self.by_request[rid] = (status, payload)
        if kind == "timeout_after":
            raise TimeoutError("the call arrived but the answer was lost")
        if kind == "http500":
            return 500, b"{}"
        return status, json.dumps(payload).encode() if payload is not None else b""

    # --- routes ---------------------------------------------------------------------------------------------------------------------
    def _err(self, status: int, issue: str) -> tuple[int, dict[str, Any]]:
        return status, {"name": "UNPROCESSABLE_ENTITY", "details": [{"issue": issue}]}

    def _money(self, amount: dict[str, str]) -> int:
        whole, _, frac = amount["value"].partition(".")
        assert len(frac) == 2, amount
        return int(whole) * 100 + int(frac)

    def _route(self, method: str, path: str, body: dict[str, Any], rid: str | None) -> tuple[int, dict[str, Any] | None]:
        seg = path.strip("/").split("/")
        if method == "POST" and path == "/v2/checkout/orders":
            assert body["intent"] == "AUTHORIZE" and len(body["purchase_units"]) == 1
            unit = body["purchase_units"][0]
            ctx = body["payment_source"]["paypal"]["experience_context"]
            assert ctx["return_url"].startswith("http") and ctx["cancel_url"].startswith("http")
            oid = f"ORDER{next(self.ids):04d}"
            self.orders[oid] = {"id": oid, "status": "PAYER_ACTION_REQUIRED", "unit": unit, "intent": "AUTHORIZE"}
            return 200, {"id": oid, "status": "PAYER_ACTION_REQUIRED", "links": [
                {"rel": "self", "href": f"{SANDBOX}/v2/checkout/orders/{oid}", "method": "GET"},
                {"rel": "payer-action", "href": f"https://www.sandbox.paypal.com/checkoutnow?token={oid}", "method": "GET"}]}
        if seg[:3] == ["v2", "checkout", "orders"] and len(seg) >= 4:
            order = self.orders.get(seg[3])
            if order is None:
                return 404, {"name": "RESOURCE_NOT_FOUND"}
            if method == "GET" and len(seg) == 4:
                out = {"id": order["id"], "status": order["status"], "links": [{"rel": "payer-action", "href": f"https://www.sandbox.paypal.com/checkoutnow?token={order['id']}"}]}
                if order["status"] == "COMPLETED":
                    out["purchase_units"] = [{"payments": {"authorizations": [self._auth_view(a) for a in self.auths.values() if a["order"] == order["id"]]}}]
                return 200, out
            if method == "POST" and seg[4:] == ["authorize"]:
                if order["status"] == "COMPLETED":
                    return 200, {"id": order["id"], "status": "COMPLETED", "purchase_units": [{"payments": {"authorizations": [
                        self._auth_view(a) for a in self.auths.values() if a["order"] == order["id"]]}}]}
                if order["status"] != "APPROVED":
                    return self._err(422, "PAYER_ACTION_REQUIRED")
                aid = f"AUTH{next(self.ids):04d}"
                self.auths[aid] = {"id": aid, "order": order["id"], "status": "CREATED", "amount": dict(order["unit"]["amount"]), "captures": [], "created": next(self.ids)}
                order["status"] = "COMPLETED"
                return 201, {"id": order["id"], "status": "COMPLETED", "purchase_units": [{"payments": {"authorizations": [self._auth_view(self.auths[aid])]}}]}
        if seg[:3] == ["v2", "payments", "authorizations"] and len(seg) >= 4:
            auth = self.auths.get(seg[3])
            if auth is None:
                return 404, {"name": "RESOURCE_NOT_FOUND"}
            if method == "GET" and len(seg) == 4:
                return 200, self._auth_view(auth)
            if method == "POST" and seg[4:] == ["capture"]:
                if auth["status"] in ("CAPTURED", "PARTIALLY_CAPTURED"):
                    return self._err(409, "PREVIOUSLY_CAPTURED")
                if auth["status"] != "CREATED":
                    return self._err(422, "AUTHORIZATION_VOIDED")
                if body["amount"]["currency_code"] != auth["amount"]["currency_code"]:
                    return self._err(422, "AUTH_CURRENCY_MISMATCH")
                if self._money(body["amount"]) > self._money(auth["amount"]):
                    return self._err(422, "MAX_CAPTURE_AMOUNT_EXCEEDED")
                cid = f"CAP{next(self.ids):04d}"
                self.caps[cid] = {"id": cid, "auth": auth["id"], "status": "COMPLETED", "amount": dict(body["amount"]), "refunds": []}
                auth["captures"].append(cid)
                auth["status"] = "CAPTURED"
                return 201, {"id": cid, "status": "COMPLETED", "amount": body["amount"], "final_capture": True}
            if method == "POST" and seg[4:] == ["void"]:
                if auth["status"] in ("CAPTURED", "PARTIALLY_CAPTURED"):
                    return self._err(409, "PREVIOUSLY_CAPTURED")
                if auth["status"] == "VOIDED":
                    return self._err(422, "AUTHORIZATION_VOIDED")
                auth["status"] = "VOIDED"
                return 204, None
        if seg[:3] == ["v2", "payments", "captures"] and len(seg) >= 4:
            cap = self.caps.get(seg[3])
            if cap is None:
                return 404, {"name": "RESOURCE_NOT_FOUND"}
            if method == "GET" and len(seg) == 4:
                return 200, {"id": cap["id"], "status": cap["status"], "amount": cap["amount"]}
            if method == "POST" and seg[4:] == ["refund"]:
                if cap["status"] == "REFUNDED":
                    return self._err(422, "CAPTURE_FULLY_REFUNDED")
                if self._money(body["amount"]) > self._money(cap["amount"]):
                    return self._err(422, "REFUND_AMOUNT_EXCEEDED")
                rid2 = f"REF{next(self.ids):04d}"
                cap["refunds"].append(rid2)
                cap["status"] = "REFUNDED" if self._money(body["amount"]) == self._money(cap["amount"]) else "PARTIALLY_REFUNDED"
                return 201, {"id": rid2, "status": "COMPLETED", "amount": body["amount"]}
        return 404, {"name": "RESOURCE_NOT_FOUND", "path": path}

    @staticmethod
    def _auth_view(a: dict[str, Any]) -> dict[str, Any]:
        return {"id": a["id"], "status": a["status"], "amount": a["amount"], "expiration_time": "2099-01-01T00:00:00Z"}
