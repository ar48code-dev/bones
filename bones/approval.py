"""Plan-bound approval (R27, T22): the person's yes is a token, and the token is good for ONE plan, on ONE state of the folder, ONCE.

plan hash   SHA-256 of the canonical JSON of {actions, scope id, lint settings, state root before, policy hash, runtime version}.
            The goal text and the planner name are NOT in it: what is approved is what will happen.
token       `b64url(plan_hash[32] | nonce[16] | expiry_ns[8]) . b64url(HMAC-SHA256(secret, domain | payload))`. The secret is made when
            the approving process starts and is never written to disk. Comparison is constant-time. The text form is canonical: a token
            with any character changed (even the unused bits of a base64 tail) is refused, never normalised into a valid one.
executor    recomputes the plan hash from the plan it is about to run and refuses a mismatch, a changed state root, an expired token or
            a reused one. A refused token is not consumed. A token is consumed only when the engine has written its nonce (as a hash) to
            the journal, BEFORE the plan starts, so a crash cannot make a token reusable and a restart still knows it was used.

HMAC-SHA256 is used only here (short-lived approval tokens); policies and receipts use Ed25519. A token proves the approving process said
yes; it does not prove WHO is at the keyboard: that is the job of the human-facing listener (session, CSRF, Origin: bones/access.py).
Documented limit (R27): a local agent with a shell running as the same OS user could read this process's memory and the secret. That is
not claimed to be prevented.
Standard library only."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from .clock import system_clock
from .errors import Rejected
from .journal import canonical
from .version import RUNTIME_VERSION

DEFAULT_TTL_NS = 120 * 10**9
MAX_TTL_NS = 3600 * 10**9
MAC_DOMAIN = b"bones-approval-v1\n"
_PAYLOAD = 32 + 16 + 8
_MAX_TOKEN = 400


def lint_settings_dict(settings: Any) -> Optional[dict]:
    """The lint settings as plain JSON for the plan hash (None when linting is off)."""
    if settings is None:
        return None
    return {"blast_entries": float(settings.blast_entries), "blast_bytes": float(settings.blast_bytes),
            "never_touch": list(settings.never_touch), "must_exist": list(settings.must_exist)}


def scope_id(root_path: str) -> str:
    """A short stable id of a scope: the first 32 hex digits of SHA-256 of its real path."""
    return hashlib.sha256(os.fsencode(root_path)).hexdigest()[:32]


def plan_hash(actions: Sequence[Mapping[str, Any]], scope_id: str, lint_settings: Optional[Mapping[str, Any]], state_root_before: str,
              policy_hash: str, runtime_version: str = RUNTIME_VERSION) -> str:
    body = {"actions": list(actions), "scope_id": scope_id, "lint_settings": lint_settings, "state_root_before": state_root_before,
            "policy_hash": policy_hash, "runtime_version": runtime_version}
    return hashlib.sha256(b"bones-plan-v1\n" + canonical(body)).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    """Strict: only the URL-safe alphabet, no padding, and re-encoding must give the same text (so the unused tail bits are zero)."""
    if not text or len(text) > _MAX_TOKEN or not all(c.isascii() and (c.isalnum() or c in "-_") for c in text):
        raise ValueError("bad base64")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if _b64(raw) != text:
        raise ValueError("not canonical")
    return raw


@dataclass(frozen=True)
class CheckedToken:
    plan_hash: str
    nonce_sha256: str          # what the journal records and what "used" means: the nonce itself is never stored
    expires_ns: int


class Approver:
    """Issues and checks approval tokens in ONE process. Holds the secret and the set of used nonces."""

    def __init__(self, secret: Optional[bytes] = None, clock: Callable[[], int] = system_clock, ttl_ns: int = DEFAULT_TTL_NS,
                 used: Iterable[str] = ()) -> None:
        if secret is None:
            secret = secrets.token_bytes(32)
        if not isinstance(secret, (bytes, bytearray)) or len(secret) < 16:
            raise ValueError("the approval secret must be at least 16 bytes")
        if isinstance(ttl_ns, bool) or not isinstance(ttl_ns, int) or not 0 < ttl_ns <= MAX_TTL_NS:
            raise ValueError(f"the token lifetime must be an integer number of nanoseconds, above 0 and at most {MAX_TTL_NS}")
        self._secret, self._clock, self._ttl = bytes(secret), clock, ttl_ns
        self._used = set(used)
        self._issued: dict[str, str] = {}                  # nonce_sha256 -> state root it was issued for (so a changed folder is named as such)

    def _mac(self, payload: bytes) -> bytes:
        return hmac.new(self._secret, MAC_DOMAIN + payload, hashlib.sha256).digest()

    def issue(self, plan_hash_hex: str, state_root: Optional[str] = None) -> str:
        nonce = secrets.token_bytes(16)
        expires = self._clock() + self._ttl
        payload = bytes.fromhex(plan_hash_hex) + nonce + expires.to_bytes(8, "big")
        if state_root is not None:
            self._issued[hashlib.sha256(nonce).hexdigest()] = state_root
        return _b64(payload) + "." + _b64(self._mac(payload))

    def check(self, token: Any, plan_hash_hex: str, expected_state_root: Optional[str] = None) -> CheckedToken:
        """Validate without consuming. Order: shape, MAC, reuse, expiry, plan. Raises Rejected with a named R27 rule."""
        if not isinstance(token, str):
            raise Rejected("R27.bad_token", "an approval token is text")
        try:
            left, right = token.split(".")
            payload, mac = _unb64(left), _unb64(right)
        except ValueError:
            raise Rejected("R27.bad_token", "the approval token is malformed") from None
        if len(payload) != _PAYLOAD or len(mac) != 32 or not hmac.compare_digest(mac, self._mac(payload)):
            raise Rejected("R27.bad_token", "the approval token was not issued by this approver")
        nonce_hash = hashlib.sha256(payload[32:48]).hexdigest()
        if nonce_hash in self._used:
            raise Rejected("R27.reused", "this approval was already used; a new one is needed")
        expires = int.from_bytes(payload[48:], "big")
        if self._clock() >= expires:
            raise Rejected("R27.expired", "the approval expired; ask again")
        if not hmac.compare_digest(payload[:32].hex(), plan_hash_hex):
            issued_for = self._issued.get(nonce_hash)
            if issued_for is not None and expected_state_root is not None and issued_for != expected_state_root:
                raise Rejected("R27.state_changed", "the folder changed after the preview this approval was given for")
            raise Rejected("R27.plan_mismatch", "this approval was given for a different plan, folder state, policy or setting")
        return CheckedToken(plan_hash_hex, nonce_hash, expires)

    def consume(self, nonce_sha256: str) -> None:
        self._used.add(nonce_sha256)

    def is_used(self, nonce_sha256: str) -> bool:
        return nonce_sha256 in self._used
