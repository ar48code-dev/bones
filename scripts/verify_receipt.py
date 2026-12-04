#!/usr/bin/env python3
"""Verify a BONES receipt chain with nothing but Python (R28). One file, standard library only, no import from bones.

    python verify_receipt.py receipts.jsonl --public-key <64 hex digits> [--expect N]

Checks, for every receipt in order: the exact set of fields; that `n` is its position; that `prev` is the previous receipt's hash (the
first one starts from 64 zeros); that `hash` is SHA-256 of the receipt without `hash` and `sig`; and that `sig` is a valid Ed25519
signature of the hash under the PUBLIC KEY YOU GIVE. The key inside a file is never trusted, and no key means no verdict.

Exit codes: 0 chain verified, 1 the chain is wrong (the first bad receipt is named), 2 the check could not be made (no key, unreadable file).

What it cannot see: receipts removed from the END of the chain still verify (any hash chain has this limit); pass --expect N, the number of
plans the journal says finished, to catch it. Tamper-evident, not tamper-proof: whoever holds the signing key can sign new receipts.
The Ed25519 below is RFC 8032, pure Python and NOT constant-time (it only verifies, with public data). It is tested against the RFC vectors
and against the runtime's own copy."""
import argparse
import hashlib
import json
import sys
from collections import namedtuple

GENESIS = "0" * 64
HASH_DOMAIN = b"bones-receipt-hash-v1\n"
SIG_DOMAIN = b"bones-receipt-v1\n"
FIELDS = ("v", "n", "plan_id", "intent", "planner", "status", "scope_mode", "rename_mode", "state_root_before", "state_root_after",
          "approval_nonce_sha256", "steps", "journal", "runtime_version", "started_ns", "finished_ns", "prev", "hash", "sig")
STATUSES = ("applied", "aborted", "failed", "committed", "cancelled", "expired", "refunded")      # file plans, then the end states of a staged payment
Result = namedtuple("Result", "ok count first_bad reason head")

# --- Ed25519 verify (RFC 8032 section 5.1) ---------------------------------------------------------------------------------
P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)


def _inv(x):
    return pow(x, P - 2, P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % P
    b = (p[1] + p[0]) * (q[1] + q[0]) % P
    c = 2 * p[3] * q[3] * D % P
    d = 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(s, p):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _equal(p, q):
    return (p[0] * q[2] - q[0] * p[2]) % P == 0 and (p[1] * q[2] - q[1] * p[2]) % P == 0


def _recover_x(y, sign):
    if y >= P:
        return None
    x2 = (y * y - 1) * _inv(D * y * y + 1) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P != 0:
        x = x * SQRT_M1 % P
    if (x * x - x2) % P != 0:
        return None
    return P - x if (x & 1) != sign else x


def _decompress(data):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % P)


_GY = 4 * _inv(5) % P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % P)


def ed25519_verify(public, message, signature):
    """True only for a valid signature. Never raises on bad input: it returns False."""
    try:
        if len(public) != 32 or len(signature) != 64:
            return False
        a_point, r_enc = _decompress(public), signature[:32]
        r_point = _decompress(r_enc)
        s = int.from_bytes(signature[32:], "little")
        if a_point is None or r_point is None or s >= L:
            return False
        k = int.from_bytes(hashlib.sha512(r_enc + public + message).digest(), "little") % L
        return _equal(_mul(s, _G), _add(r_point, _mul(k, a_point)))
    except (TypeError, ValueError):
        return False


# --- receipts --------------------------------------------------------------------------------------------------------------
def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _is_hex(text, n):
    return isinstance(text, str) and len(text) == n and all(c in "0123456789abcdef" for c in text)


def _structure_problem(r, index):
    if not isinstance(r, dict):
        return "not a JSON object"
    if set(r) != set(FIELDS):
        return f"wrong fields (missing {sorted(set(FIELDS) - set(r))}, unexpected {sorted(set(r) - set(FIELDS))})"
    if r["v"] != 1 or isinstance(r["v"], bool):
        return "unsupported version"
    if type(r["n"]) is not int or r["n"] != index:
        return f"n is {r['n']!r} but this is receipt number {index}"
    if r["status"] not in STATUSES:
        return "unknown status"
    for name in ("state_root_before", "state_root_after", "prev", "hash"):
        if not _is_hex(r[name], 64):
            return f"{name} is not a SHA-256 hex digest"
    if r["approval_nonce_sha256"] is not None and not _is_hex(r["approval_nonce_sha256"], 64):
        return "approval_nonce_sha256 is not a SHA-256 hex digest or null"
    if not _is_hex(r["sig"], 128):
        return "sig is not 64 bytes of hex"
    if not isinstance(r["steps"], list) or not all(isinstance(s, dict) for s in r["steps"]):
        return "steps must be a list of objects"
    j = r["journal"]
    if not (isinstance(j, dict) and set(j) == {"records", "head"} and type(j["records"]) is int and _is_hex(j["head"], 64)):
        return "journal must be {records, head}"
    return None


def verify_chain(chain, public_key, expected_count=None):
    """Result(ok, count, first_bad, reason, head). `first_bad` is the 0-based index of the first receipt that is wrong, or None."""
    if not isinstance(public_key, (bytes, bytearray)) or len(public_key) != 32:
        raise ValueError("the public key must be 32 bytes")
    prev = GENESIS
    for i, r in enumerate(chain):
        problem = _structure_problem(r, i)
        if problem is None and r["prev"] != prev:
            problem = "prev does not match the previous receipt's hash (removed, reordered or inserted receipt)"
        if problem is None:
            try:
                body = {k: v for k, v in r.items() if k not in ("hash", "sig")}
                if hashlib.sha256(HASH_DOMAIN + canonical(body)).hexdigest() != r["hash"]:
                    problem = "hash does not match the receipt's content (edited receipt)"
            except (TypeError, ValueError):
                problem = "the receipt cannot be encoded canonically"
        if problem is None and not ed25519_verify(bytes(public_key), SIG_DOMAIN + r["hash"].encode("ascii"), bytes.fromhex(r["sig"])):
            problem = "signature is not valid for this public key (forged, edited or signed by someone else)"
        if problem is not None:
            return Result(False, i, i, problem, prev)
        prev = r["hash"]
    if expected_count is not None and len(chain) != expected_count:
        return Result(False, len(chain), None, f"the chain has {len(chain)} receipts but {expected_count} were expected (receipts missing from the end?)", prev)
    return Result(True, len(chain), None, "", prev)


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def read_chain(path):
    chain = []
    with open(path, "rb") as handle:
        for number, line in enumerate(handle, 1):
            if line.strip():
                chain.append(json.loads(line.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c))))
    return chain


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify a BONES receipt chain (R28). Needs the public key; never trusts the file.")
    parser.add_argument("file", help="receipts.jsonl")
    parser.add_argument("--public-key", help="the signer's Ed25519 public key, 64 hex digits")
    parser.add_argument("--expect", type=int, help="how many receipts there should be (catches receipts cut off the end)")
    args = parser.parse_args(argv)
    if not args.public_key:
        print("no public key given: pass --public-key; a key inside the file would prove nothing", file=sys.stderr)
        return 2
    try:
        key = bytes.fromhex(args.public_key)
        if len(key) != 32:
            raise ValueError
    except ValueError:
        print("the public key must be exactly 64 hex digits", file=sys.stderr)
        return 2
    try:
        chain = read_chain(args.file)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        print(f"cannot read {args.file}: {str(exc)[:100]}", file=sys.stderr)
        return 2
    result = verify_chain(chain, key, args.expect)
    if result.ok:
        print(f"OK: {result.count} receipts, chain and signatures verified (head {result.head[:16]})")
        return 0
    where = f"receipt {result.first_bad + 1}" if result.first_bad is not None else "the chain"
    print(f"FAILED at {where}: {result.reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
