"""Receipts (R28, T23): a hash chain of signed records, one per finished plan.

A receipt says what a finished plan did, in a form someone else can check: the scope mode and rename mode, the state roots before and
after (R23), the hash of the approval nonce (R27), every step with the hash of the object before and after, and the journal's head hash
and entry count (a second anchor that lives WITH the receipt, beyond journal.head). Each receipt carries the hash of the previous one and
an Ed25519 signature over its own hash (R17: the only signature scheme), under its own domain tag.

`scripts/verify_receipt.py` is the standalone checker: one file, standard library only, its own copy of Ed25519. This module writes; it
has a verifier of its own only to refuse to extend a chain that does not verify.
Limits: tamper-evident, not tamper-proof (whoever holds the key can sign more). A hash chain cannot show that receipts were cut off its END:
compare the count with the plans the journal says finished. Only plans that finish get a receipt: a plan interrupted by a crash gets none
until someone decides what to do with it (recovery does not write one), and a refused plan, which changed nothing, gets none.
Standard library plus bones.ed25519 and bones.journal.canonical."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence

from .clock import system_clock
from .ed25519 import Ed25519
from .errors import BonesError
from .journal import canonical

GENESIS = "0" * 64
HASH_DOMAIN = b"bones-receipt-hash-v1\n"
SIG_DOMAIN = b"bones-receipt-v1\n"
FIELDS = ("v", "n", "plan_id", "intent", "planner", "status", "scope_mode", "rename_mode", "state_root_before", "state_root_after",
          "approval_nonce_sha256", "steps", "journal", "runtime_version", "started_ns", "finished_ns", "prev", "hash", "sig")


class ReceiptError(BonesError):
    """The receipt file is not a valid chain, or a receipt could not be written. The runtime refuses to extend a broken chain."""


def receipt_hash(body: Mapping[str, Any]) -> str:
    """SHA-256 of the receipt without `hash` and `sig`."""
    return hashlib.sha256(HASH_DOMAIN + canonical({k: v for k, v in body.items() if k not in ("hash", "sig")})).hexdigest()


def canonical_receipt_bytes(receipt: Mapping[str, Any]) -> bytes:
    """The bytes that are signed: the domain tag and the receipt's own hash (which covers every other field)."""
    return SIG_DOMAIN + str(receipt["hash"]).encode("ascii")


class Verdict(NamedTuple):
    ok: bool
    count: int
    first_bad: Optional[int]
    reason: str


def verify_chain(chain: Sequence[Any], public_key: bytes) -> Verdict:
    """The writer's own check, used to refuse to extend a broken chain. The standalone script is the one to hand to other people."""
    prev = GENESIS
    for i, r in enumerate(chain):
        if not isinstance(r, dict) or set(r) != set(FIELDS):
            return Verdict(False, i, i, "wrong fields")
        if r["n"] != i or r["prev"] != prev:
            return Verdict(False, i, i, "n or prev does not continue the chain")
        if r["hash"] != receipt_hash(r):
            return Verdict(False, i, i, "hash does not match the content")
        try:
            sig = bytes.fromhex(r["sig"])
        except (TypeError, ValueError):
            return Verdict(False, i, i, "signature is not hex")
        if not Ed25519.verify(public_key, canonical_receipt_bytes(r), sig):
            return Verdict(False, i, i, "signature is not valid for this key")
        prev = r["hash"]
    return Verdict(True, len(chain), None, "")


def _no_duplicates(pairs: list) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def load_chain(path: str) -> List[dict]:
    """Every receipt in the file, in order. A missing file is an empty chain. ValueError for anything that is not a JSON object per line."""
    if not os.path.exists(path):
        return []
    chain: List[dict] = []
    with open(path, "rb") as handle:
        for line in handle:
            if not line.strip():
                continue
            obj = json.loads(line.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            if not isinstance(obj, dict):
                raise ValueError("a receipt must be a JSON object")
            chain.append(obj)
    return chain


class ReceiptWriter:
    def __init__(self, path: str, signing_key: bytes, clock: Callable[[], int] = system_clock) -> None:
        self.path, self._sk, self._clock = path, signing_key, clock
        self.public_key = Ed25519.derive_public_key(signing_key)
        self._drop_a_torn_tail()
        try:
            chain = load_chain(path)
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ReceiptError(f"the receipt file {os.path.basename(path)} cannot be read: {str(exc)[:80]}") from None
        verdict = verify_chain(chain, self.public_key)
        if not verdict.ok:
            raise ReceiptError(f"the receipt chain in {os.path.basename(path)} does not verify at receipt {verdict.first_bad + 1}: {verdict.reason}; "
                               "it will not be extended")
        self._n, self._prev = len(chain), (chain[-1]["hash"] if chain else GENESIS)

    def _drop_a_torn_tail(self) -> None:
        """A crash in the middle of a write can leave a last line without its newline. That receipt never existed: cut it."""
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return
        if raw and not raw.endswith(b"\n"):
            with open(self.path, "r+b") as handle:
                handle.truncate(raw.rfind(b"\n") + 1)

    @staticmethod
    def seal(body: Mapping[str, Any], signing_key: bytes) -> Dict[str, Any]:
        """Add `hash` and `sig` to a complete body (which already carries `prev`)."""
        out = {k: v for k, v in body.items() if k not in ("hash", "sig")}
        out["hash"] = receipt_hash(out)
        out["sig"] = Ed25519.sign(signing_key, canonical_receipt_bytes(out)).hex()
        return out

    def append(self, body: Mapping[str, Any]) -> Dict[str, Any]:
        """Number, chain, seal and durably append one receipt. `body` has everything except `n`, `prev`, `hash`, `sig`, and optionally `finished_ns`."""
        full = dict(body)
        full.setdefault("finished_ns", self._clock())
        full.update(v=1, n=self._n, prev=self._prev)
        receipt = self.seal(full, self._sk)
        if set(receipt) != set(FIELDS):
            raise ReceiptError(f"a receipt needs exactly these fields; got a difference of {sorted(set(receipt) ^ set(FIELDS))}")
        line = json.dumps(receipt, sort_keys=True, ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"
        existed = os.path.exists(self.path)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        if not existed:
            dfd = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        self._n, self._prev = self._n + 1, receipt["hash"]
        return receipt
