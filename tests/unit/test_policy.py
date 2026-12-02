"""T11: the signed policy (R17).

A policy lists scope roots, protected paths, limits and allow-lists. It is signed with Ed25519; the runtime verifies the
signature against a PINNED public key (given by the caller or the BONES_POLICY_PUBKEY environment variable, never read from
the policy file) and refuses to run with an unsigned, modified or malformed policy. The private key lives in a mode-0600 file
outside the repository. Tamper-evident, not tamper-proof against the machine's own user."""
import json
import os
import stat

import pytest

from bones.ed25519 import Ed25519
from bones.errors import PolicyInvalid
from bones.policy import (
    PUBKEY_ENV, Policy, canonical_policy_bytes, generate_key_file, load_policy, load_private_key, public_key_of,
    sign_policy, write_policy,
)

BODY = {
    "version": 1,
    "scope_roots": ["/srv/orbit/session-1"],
    "protected_paths": [".git", "docs/keep"],
    "limits": {"max_actions": 200, "max_payment": 5000},
    "allowlists": {"payees": ["alice", "bob"]},
    "created_at": "2026-12-02T00:00:00Z",
}


@pytest.fixture
def keys(tmp_path):
    key_file = tmp_path / "keys" / "policy.key"
    generate_key_file(str(key_file))
    return str(key_file), public_key_of(load_private_key(str(key_file)))


def signed(keys, **overrides):
    key_file, _ = keys
    return sign_policy({**BODY, **overrides}, load_private_key(key_file))


# --- the private key file -----------------------------------------------------------------------------------------
def test_generated_key_file_is_mode_0600_and_32_bytes(tmp_path):
    path = tmp_path / "k" / "policy.key"
    generate_key_file(str(path))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert len(load_private_key(str(path))) == 32


def test_generate_refuses_to_overwrite_an_existing_key(tmp_path):
    path = tmp_path / "policy.key"
    generate_key_file(str(path))
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        generate_key_file(str(path))
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o604, 0o660, 0o777])
def test_a_key_file_readable_by_others_is_refused(tmp_path, mode):
    path = tmp_path / "policy.key"
    generate_key_file(str(path))
    os.chmod(path, mode)
    with pytest.raises(PolicyInvalid):
        load_private_key(str(path))


def test_a_key_file_of_the_wrong_size_is_refused(tmp_path):
    path = tmp_path / "policy.key"
    path.write_bytes(b"short")
    os.chmod(path, 0o600)
    with pytest.raises(PolicyInvalid):
        load_private_key(str(path))


def test_a_key_file_that_is_a_symlink_is_refused(tmp_path):
    real = tmp_path / "real.key"
    generate_key_file(str(real))
    link = tmp_path / "link.key"
    link.symlink_to(real)
    with pytest.raises(PolicyInvalid):
        load_private_key(str(link))


def test_the_key_file_must_not_live_inside_the_repository():
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with pytest.raises(PolicyInvalid):
        generate_key_file(os.path.join(repo, "policy.key"))
    assert not os.path.exists(os.path.join(repo, "policy.key"))


# --- sign and load -------------------------------------------------------------------------------------------------
def test_a_signed_policy_loads_and_round_trips(tmp_path, keys):
    _, pub = keys
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys))
    policy = load_policy(str(path), pinned_public_key=pub)
    assert isinstance(policy, Policy)
    assert policy.scope_roots == ("/srv/orbit/session-1",)
    assert policy.protected_paths == (".git", "docs/keep")
    assert policy.limits == {"max_actions": 200, "max_payment": 5000}
    assert policy.allowlists == {"payees": ("alice", "bob")}
    assert policy.created_at == "2026-12-02T00:00:00Z"
    assert len(policy.sha256) == 64                 # the policy hash that plan hashes will bind to (R27)


def test_the_policy_hash_changes_with_any_field(tmp_path, keys):
    _, pub = keys
    hashes = set()    # `version` is not tweaked: only version 1 exists and the loader refuses any other
    for tweak in ({}, {"scope_roots": ["/x"]}, {"protected_paths": [".git"]}, {"limits": {}},
                  {"allowlists": {}}, {"created_at": "2026-12-03T00:00:00Z"}):
        path = tmp_path / f"p{len(hashes)}.json"
        write_policy(str(path), signed(keys, **tweak))
        hashes.add(load_policy(str(path), pinned_public_key=pub).sha256)
    assert len(hashes) == 6


def test_an_unsigned_policy_is_refused(tmp_path, keys):
    _, pub = keys
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(BODY))
    with pytest.raises(PolicyInvalid) as err:
        load_policy(str(path), pinned_public_key=pub)
    assert "sig" in str(err.value)


def test_a_modified_policy_is_refused(tmp_path, keys):
    _, pub = keys
    doc = signed(keys)
    doc["protected_paths"] = []                      # someone removes the protection
    path = tmp_path / "policy.json"
    write_policy(str(path), doc)
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_a_policy_signed_by_another_key_is_refused(tmp_path, keys):
    _, pub = keys
    other = tmp_path / "other.key"
    generate_key_file(str(other))
    path = tmp_path / "policy.json"
    write_policy(str(path), sign_policy(BODY, load_private_key(str(other))))
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_the_public_key_inside_the_file_is_never_trusted(tmp_path, keys):
    """An attacker who edits the policy and re-signs it with their own key, putting their public key beside it, must lose."""
    _, pub = keys
    attacker_sk, attacker_pk = Ed25519.generate_keypair()
    doc = sign_policy({**BODY, "protected_paths": []}, attacker_sk)
    doc["public_key"] = attacker_pk.hex()
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_no_pinned_key_means_refusal_not_trust(tmp_path, keys, monkeypatch):
    monkeypatch.delenv(PUBKEY_ENV, raising=False)
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys))
    with pytest.raises(PolicyInvalid) as err:
        load_policy(str(path))
    assert "pinned" in str(err.value)


def test_the_pinned_key_can_come_from_the_environment(tmp_path, keys, monkeypatch):
    _, pub = keys
    monkeypatch.setenv(PUBKEY_ENV, pub.hex())
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys))
    assert load_policy(str(path)).protected_paths == (".git", "docs/keep")


def test_a_malformed_pinned_key_is_refused(tmp_path, keys):
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys))
    for bad in (b"", b"\x00" * 31, "zz" * 32, None):
        with pytest.raises(PolicyInvalid):
            load_policy(str(path), pinned_public_key=bad) if bad is not None else load_policy(str(path), pinned_public_key=b"")


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", '"x"', "{", '{"a":1,"a":2}'])
def test_garbage_files_are_refused(tmp_path, keys, text):
    _, pub = keys
    path = tmp_path / "policy.json"
    path.write_text(text)
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_a_missing_file_is_a_policy_error_not_a_crash(tmp_path, keys):
    _, pub = keys
    with pytest.raises(PolicyInvalid):
        load_policy(str(tmp_path / "nope.json"), pinned_public_key=pub)


def test_a_huge_file_is_refused_before_parsing(tmp_path, keys):
    _, pub = keys
    path = tmp_path / "policy.json"
    path.write_text(" " * (2 * 1024 * 1024))
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


@pytest.mark.parametrize("field,value", [
    ("version", 2), ("version", "1"), ("version", True),
    ("scope_roots", "/x"), ("scope_roots", [1]), ("scope_roots", ["relative/root"]), ("scope_roots", [""]),
    ("protected_paths", [".."]), ("protected_paths", ["/abs"]), ("protected_paths", [""]), ("protected_paths", ["a\x00b"]),
    ("protected_paths", ["a/../b"]), ("protected_paths", [5]), ("protected_paths", "x"),
    ("limits", []), ("limits", {"x": 1.5}), ("limits", {"x": "1"}), ("limits", {"x": True}),
    ("allowlists", {"payees": "alice"}), ("allowlists", {"payees": [1]}), ("allowlists", []),
    ("created_at", 5), ("created_at", None),
])
def test_a_correctly_signed_but_malformed_policy_is_refused(tmp_path, keys, field, value):
    """A valid signature does not make a nonsense policy acceptable."""
    _, pub = keys
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys, **{field: value}))
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_unknown_fields_are_refused_even_when_signed(tmp_path, keys):
    _, pub = keys
    path = tmp_path / "policy.json"
    write_policy(str(path), signed(keys, surprise="x"))
    with pytest.raises(PolicyInvalid):
        load_policy(str(path), pinned_public_key=pub)


def test_canonical_bytes_are_domain_tagged_and_ignore_sig_and_key_order():
    a = canonical_policy_bytes({"version": 1, "scope_roots": [], "protected_paths": [], "limits": {}, "allowlists": {},
                                "created_at": "t", "sig": "ignored"})
    b = canonical_policy_bytes({"created_at": "t", "allowlists": {}, "limits": {}, "protected_paths": [], "scope_roots": [],
                                "version": 1})
    assert a == b
    assert a.startswith(b"bones-policy-v1\n")       # a policy signature can never be replayed as a receipt signature


def test_the_signature_is_not_valid_for_the_same_bytes_under_another_domain(keys):
    key_file, pub = keys
    doc = signed(keys)
    raw = canonical_policy_bytes(doc)
    assert Ed25519.verify(pub, raw, bytes.fromhex(doc["sig"]))
    assert not Ed25519.verify(pub, raw.replace(b"bones-policy-v1", b"bones-receipt-v1", 1), bytes.fromhex(doc["sig"]))


def test_with_no_pinned_key_even_a_policy_signed_by_a_guessable_key_is_refused(tmp_path, monkeypatch):
    """The refusal must come from the missing pin itself, not from a later signature mismatch with some default key."""
    monkeypatch.delenv(PUBKEY_ENV, raising=False)
    path = tmp_path / "policy.json"
    for weak in (bytes(32), b"\x01" * 32):
        write_policy(str(path), sign_policy(BODY, weak))
        with pytest.raises(PolicyInvalid) as err:
            load_policy(str(path))
        assert "no pinned public key" in str(err.value)


def test_duplicate_keys_are_refused_even_when_the_last_one_is_the_signed_value(tmp_path, keys):
    """Two JSON readers can disagree about which duplicate wins. The file below parses (last wins) to exactly the signed
    content, but a first-wins reader would see an empty protected_paths. The loader must refuse the ambiguity."""
    _, pub = keys
    doc = signed(keys)
    text = json.dumps(doc, sort_keys=True)
    path = tmp_path / "policy.json"
    path.write_text('{"protected_paths": [], ' + text[1:])
    with pytest.raises(PolicyInvalid) as err:
        load_policy(str(path), pinned_public_key=pub)
    assert "duplicate" in str(err.value)


@pytest.mark.parametrize("umask", [0o000, 0o022, 0o077, 0o277, 0o222])
def test_the_key_file_is_0600_whatever_the_umask(tmp_path, umask):
    old = os.umask(umask)
    try:
        generate_key_file(str(tmp_path / "k" / "policy.key"))
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(tmp_path / "k" / "policy.key").st_mode) == 0o600
