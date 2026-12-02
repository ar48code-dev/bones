"""Pure-Python Ed25519 (RFC 8032, section 5.1) for policies and receipts (R17).

Standard library only. Follows the structure of the RFC's reference code: points in extended homogeneous
coordinates (X, Y, Z, T) on the twisted Edwards curve  -x^2 + y^2 = 1 + d*x^2*y^2  over GF(2^255 - 19).

LIMIT: this code is NOT constant-time (Python big-integer arithmetic and branches depend on secret values).
It is meant for tamper-evidence of local files, not for protecting keys against a local timing attacker.
Checked against the RFC 8032 test vectors in tests/unit/test_ed25519.py."""
from __future__ import annotations

import hashlib
import os
from typing import Optional, Tuple

PUBLIC_KEY_LENGTH = 32
PRIVATE_KEY_LENGTH = 32
SIGNATURE_LENGTH = 64

P = 2**255 - 19                                   # field prime
L = 2**252 + 27742317777372353535851937790883648493   # order of the base point's subgroup
D = (-121665 * pow(121666, P - 2, P)) % P         # curve constant d = -121665/121666
SQRT_M1 = pow(2, (P - 1) // 4, P)                 # a square root of -1 (P = 5 mod 8)

Point = Tuple[int, int, int, int]


def _inv(x: int) -> int:
    return pow(x, P - 2, P)


def _add(p: Point, q: Point) -> Point:
    """Point addition for a = -1 (RFC 8032 section 5.1.4)."""
    a = (p[1] - p[0]) * (q[1] - q[0]) % P
    b = (p[1] + p[0]) * (q[1] + q[0]) % P
    c = 2 * p[3] * q[3] * D % P
    d = 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


_NEUTRAL: Point = (0, 1, 1, 0)


def _mul(s: int, p: Point) -> Point:
    q = _NEUTRAL
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _equal(p: Point, q: Point) -> bool:
    return (p[0] * q[2] - q[0] * p[2]) % P == 0 and (p[1] * q[2] - q[1] * p[2]) % P == 0


def _compress(p: Point) -> bytes:
    zinv = _inv(p[2])
    x = p[0] * zinv % P
    y = p[1] * zinv % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _recover_x(y: int, sign: int) -> Optional[int]:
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
    if (x & 1) != sign:
        x = P - x
    return x


def _decompress(data: bytes) -> Optional[Point]:
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


_G_Y = 4 * _inv(5) % P
_G_X = _recover_x(_G_Y, 0)
assert _G_X is not None
G: Point = (_G_X, _G_Y, 1, _G_X * _G_Y % P)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _sha512_modl(data: bytes) -> int:
    return int.from_bytes(_sha512(data), "little") % L


def _expand(secret: bytes) -> Tuple[int, bytes]:
    if len(secret) != PRIVATE_KEY_LENGTH:
        raise ValueError("Ed25519 private key must be 32 bytes")
    h = _sha512(secret)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


class Ed25519:
    """Namespace of static methods; keys and signatures are plain bytes."""

    @staticmethod
    def generate_keypair() -> Tuple[bytes, bytes]:
        secret = os.urandom(32)
        return secret, Ed25519.derive_public_key(secret)

    @staticmethod
    def derive_public_key(secret: bytes) -> bytes:
        a, _ = _expand(secret)
        return _compress(_mul(a, G))

    @staticmethod
    def sign(secret: bytes, message: bytes) -> bytes:
        a, prefix = _expand(secret)
        public = _compress(_mul(a, G))
        r = _sha512_modl(prefix + message)
        r_enc = _compress(_mul(r, G))
        k = _sha512_modl(r_enc + public + message)
        s = (r + k * a) % L
        return r_enc + int.to_bytes(s, 32, "little")

    @staticmethod
    def verify(public: bytes, message: bytes, signature: bytes) -> bool:
        if len(public) != PUBLIC_KEY_LENGTH or len(signature) != SIGNATURE_LENGTH:
            return False
        a_point = _decompress(public)
        if a_point is None:
            return False
        r_enc = signature[:32]
        r_point = _decompress(r_enc)
        if r_point is None:
            return False
        s = int.from_bytes(signature[32:], "little")
        if s >= L:
            return False
        k = _sha512_modl(r_enc + public + message)
        return _equal(_mul(s, G), _add(r_point, _mul(k, a_point)))


def generate_keypair() -> Tuple[bytes, bytes]:
    return Ed25519.generate_keypair()


def derive_public_key(secret: bytes) -> bytes:
    return Ed25519.derive_public_key(secret)


def sign(secret: bytes, message: bytes) -> bytes:
    return Ed25519.sign(secret, message)


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    return Ed25519.verify(public, message, signature)
