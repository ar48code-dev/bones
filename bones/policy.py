"""Signed policy (R17): scope roots, protected paths, limits and allow-lists, verified before the runtime uses them.

* A policy is a JSON object with the fields `version, scope_roots, protected_paths, limits, allowlists, created_at, sig`.
* `sig` is an Ed25519 signature (bones.ed25519, the only signature scheme) over the domain-tagged canonical encoding of every
  other field, so a policy signature can never be replayed as a receipt signature.
* The public key is PINNED: it comes from the caller or from the BONES_POLICY_PUBKEY environment variable (64 hex digits),
  never from the policy file. A file that carries its own key proves nothing, so any such field is ignored (and unknown fields
  are refused). No pinned key means refusal, not trust.
* The private key is a 32-byte file with mode 0600, owned by the current user, not a symlink, outside the repository.
  Loading refuses anything readable by others.
* A correctly signed policy is still validated field by field: a valid signature does not make a nonsense policy acceptable.

Limits (say so wherever the policy is mentioned): tamper-EVIDENT, not tamper-proof. Anyone who can read the private key file,
or replace the pinned public key, can issue a policy; the machine's own user is inside the trust boundary.
Standard library plus bones.ed25519 and bones.journal.canonical."""
from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from typing import Any, Mapping, Tuple

from .ed25519 import PRIVATE_KEY_LENGTH, PUBLIC_KEY_LENGTH, SIGNATURE_LENGTH, Ed25519
from .errors import PolicyInvalid
from .journal import canonical

PUBKEY_ENV = "BONES_POLICY_PUBKEY"
DOMAIN = b"bones-policy-v1\n"
MAX_POLICY_BYTES = 1024 * 1024
MAX_ITEMS = 256
MAX_TEXT = 4096
FIELDS = ("version", "scope_roots", "protected_paths", "limits", "allowlists", "created_at")
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


@dataclass(frozen=True)
class Policy:
    version: int
    scope_roots: Tuple[str, ...]
    protected_paths: Tuple[str, ...]
    limits: Mapping[str, int]
    allowlists: Mapping[str, Tuple[str, ...]]
    created_at: str
    sha256: str           # SHA-256 of the signed bytes: the policy hash that plan hashes bind to (R27)


# --- protected paths ---------------------------------------------------------------------------------------------------
def normalize_protected(path: Any) -> Tuple[str, ...]:
    """A protected path as components, or ValueError. Relative, no NUL, no `..`; `.` and empty components are dropped."""
    if not isinstance(path, str) or not path or len(path) > MAX_TEXT:
        raise ValueError("a protected path must be a non-empty string")
    if "\x00" in path:
        raise ValueError("a protected path cannot contain a NUL byte")
    if path.startswith("/"):
        raise ValueError("a protected path must be relative to the scope root")
    parts = tuple(p for p in path.split("/") if p not in ("", "."))
    if not parts:
        raise ValueError("a protected path cannot be the scope root itself")
    if ".." in parts:
        raise ValueError("a protected path cannot contain '..'")
    return parts


# --- signing -----------------------------------------------------------------------------------------------------------
def canonical_policy_bytes(doc: Mapping[str, Any]) -> bytes:
    """The bytes that are signed: the domain tag, then the canonical JSON of every field except `sig`."""
    return DOMAIN + canonical({k: v for k, v in doc.items() if k != "sig"})


def sign_policy(body: Mapping[str, Any], private_key: bytes) -> dict:
    """Return `body` plus a `sig`. Signing does not validate: `load_policy` is the gate."""
    doc = {k: v for k, v in body.items() if k != "sig"}
    doc["sig"] = Ed25519.sign(private_key, canonical_policy_bytes(doc)).hex()
    return doc


def write_policy(path: str, doc: Mapping[str, Any]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, sort_keys=True, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


# --- key files ---------------------------------------------------------------------------------------------------------
def _inside_repo(path: str) -> bool:
    real = os.path.realpath(path)
    return real == _REPO_ROOT or real.startswith(_REPO_ROOT + os.sep)


def generate_key_file(path: str) -> None:
    """Create a new private key file (mode 0600) outside the repository. Never overwrites."""
    if _inside_repo(os.path.dirname(os.path.abspath(path)) or "."):
        raise PolicyInvalid("the private key must live outside the repository")
    directory = os.path.dirname(os.path.abspath(path))
    missing = []
    probe = directory
    while not os.path.isdir(probe):                   # create missing folders one by one: makedirs' mode is cut by the umask
        missing.append(probe)
        probe = os.path.dirname(probe)
    for folder in reversed(missing):
        os.mkdir(folder)
        os.chmod(folder, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)                          # the umask must not weaken or strengthen it
        os.write(fd, os.urandom(PRIVATE_KEY_LENGTH))
        os.fsync(fd)
    finally:
        os.close(fd)


def load_private_key(path: str) -> bytes:
    try:
        before = os.lstat(path)
    except OSError as exc:
        raise PolicyInvalid(f"cannot read the private key file: {exc.strerror}") from exc
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise PolicyInvalid("the private key must be a regular file, not a link")
    if before.st_mode & 0o077:
        raise PolicyInvalid(f"the private key file is accessible by others (mode {stat.S_IMODE(before.st_mode):04o}); it must be 0600")
    if before.st_uid != os.geteuid():
        raise PolicyInvalid("the private key file is owned by another user")
    if before.st_size != PRIVATE_KEY_LENGTH:
        raise PolicyInvalid(f"the private key file must be exactly {PRIVATE_KEY_LENGTH} bytes")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise PolicyInvalid(f"cannot read the private key file: {exc.strerror}") from exc
    try:
        data = os.read(fd, PRIVATE_KEY_LENGTH + 1)
    finally:
        os.close(fd)
    if len(data) != PRIVATE_KEY_LENGTH:
        raise PolicyInvalid("the private key file changed while it was read")
    return data


def public_key_of(private_key: bytes) -> bytes:
    return Ed25519.derive_public_key(private_key)


# --- loading -----------------------------------------------------------------------------------------------------------
def _pinned_key(value: Any) -> bytes:
    if value is None:
        value = os.environ.get(PUBKEY_ENV)
        if not value:
            raise PolicyInvalid(f"no pinned public key: pass one or set {PUBKEY_ENV}; the key inside the file is never trusted")
    if isinstance(value, str):
        try:
            value = bytes.fromhex(value.strip())
        except ValueError as exc:
            raise PolicyInvalid("the pinned public key is not valid hex") from exc
    if not isinstance(value, (bytes, bytearray)) or len(value) != PUBLIC_KEY_LENGTH:
        raise PolicyInvalid(f"the pinned public key must be {PUBLIC_KEY_LENGTH} bytes")
    return bytes(value)


def _no_duplicates(pairs: list) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise PolicyInvalid(f"duplicate key {key!r} in the policy file")
        out[key] = value
    return out


def _read_json(path: str) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise PolicyInvalid(f"cannot read the policy file: {exc.strerror}") from exc
    try:
        raw = os.read(fd, MAX_POLICY_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyInvalid(f"the policy file is larger than {MAX_POLICY_BYTES} bytes")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except PolicyInvalid:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise PolicyInvalid(f"the policy file is not valid JSON: {str(exc)[:80]}") from exc
    if not isinstance(doc, dict):
        raise PolicyInvalid("the policy file must contain a JSON object")
    return doc


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strings(value: Any, name: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise PolicyInvalid(f"{name} must be a list of at most {MAX_ITEMS} strings")
    for item in value:
        if not isinstance(item, str) or not item or len(item) > MAX_TEXT or "\x00" in item:
            raise PolicyInvalid(f"{name} must contain only non-empty strings without NUL bytes")
    return tuple(value)


def _validate(doc: Mapping[str, Any]) -> Tuple[int, Tuple[str, ...], Tuple[str, ...], dict, dict, str]:
    unknown = sorted(k for k in doc if k not in FIELDS and k != "sig")
    if unknown:
        raise PolicyInvalid(f"unknown field(s) in the policy: {', '.join(repr(k)[:40] for k in unknown[:5])}")
    missing = [k for k in FIELDS if k not in doc]
    if missing:
        raise PolicyInvalid(f"missing field(s) in the policy: {', '.join(missing)}")
    if not _is_int(doc["version"]) or doc["version"] != 1:
        raise PolicyInvalid("unsupported policy version (expected the integer 1)")
    roots = _strings(doc["scope_roots"], "scope_roots")
    for root in roots:
        if not os.path.isabs(root):
            raise PolicyInvalid(f"scope root {root[:60]!r} must be an absolute path")
    protected = _strings(doc["protected_paths"], "protected_paths")
    for item in protected:
        try:
            normalize_protected(item)
        except ValueError as exc:
            raise PolicyInvalid(f"protected path {item[:60]!r}: {exc}") from exc
    limits = doc["limits"]
    if not isinstance(limits, dict) or len(limits) > MAX_ITEMS or not all(isinstance(k, str) and _is_int(v) for k, v in limits.items()):
        raise PolicyInvalid("limits must be an object of integers")
    lists = doc["allowlists"]
    if not isinstance(lists, dict) or len(lists) > MAX_ITEMS or not all(isinstance(k, str) for k in lists):
        raise PolicyInvalid("allowlists must be an object of string lists")
    allow = {k: _strings(v, f"allowlists.{k[:40]}") for k, v in lists.items()}
    created = doc["created_at"]
    if not isinstance(created, str) or not created or len(created) > 64:
        raise PolicyInvalid("created_at must be a short non-empty string")
    return 1, roots, protected, dict(limits), allow, created


def load_policy(path: str, pinned_public_key: Any = None) -> Policy:
    """Read, verify against the PINNED key, validate, and return the policy; otherwise raise PolicyInvalid."""
    pinned = _pinned_key(pinned_public_key)
    doc = _read_json(path)
    sig = doc.get("sig")
    if not isinstance(sig, str):
        raise PolicyInvalid("the policy is unsigned (no 'sig' field)")
    try:
        signature = bytes.fromhex(sig)
    except ValueError as exc:
        raise PolicyInvalid("the policy 'sig' is not valid hex") from exc
    if len(signature) != SIGNATURE_LENGTH:
        raise PolicyInvalid("the policy 'sig' has the wrong length")
    signed_bytes = canonical_policy_bytes(doc)
    try:
        ok = Ed25519.verify(pinned, signed_bytes, signature)
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise PolicyInvalid("the policy signature does not match the pinned public key: it is modified or signed by someone else")
    version, roots, protected, limits, allow, created = _validate(doc)
    return Policy(version, roots, protected, limits, allow, created, hashlib.sha256(signed_bytes).hexdigest())
