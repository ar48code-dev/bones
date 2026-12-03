"""P12: an unsigned or modified policy is refused (R17).

For a validly signed policy file, ANY single-byte change either makes the loader raise PolicyInvalid, or leaves the signed
content unchanged (the loaded policy has the same hash: for example extra whitespace). A change of content never loads.
Also: every field-level edit, every removal of a field and every added field is refused; a signature from any other key is
refused; and arbitrary bytes only ever produce PolicyInvalid (never another exception type)."""
import json
import os
import tempfile

from hypothesis import example, given, settings, strategies as st

from bones.ed25519 import Ed25519
from bones.errors import PolicyInvalid
from bones.policy import FIELDS, load_policy, sign_policy, write_policy

# One key pair for the whole module: Ed25519 in pure Python is slow, and the property is about the file, not the key.
SK, PK = Ed25519.generate_keypair()
OTHER_SK, _ = Ed25519.generate_keypair()

names = st.text(alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E, blacklist_characters="/\\\"'"), min_size=1, max_size=12)
# a protected path the loader accepts: no "." or ".." component (those are refused, correctly, even when signed)
safe_names = names.filter(lambda n: n not in (".", ".."))
rel_paths = st.lists(safe_names, min_size=1, max_size=3).map("/".join)

bodies = st.fixed_dictionaries({
    "version": st.just(1),
    "scope_roots": st.lists(names.map(lambda n: "/srv/" + n), max_size=3),
    "protected_paths": st.lists(rel_paths, max_size=4),
    "limits": st.dictionaries(names, st.integers(-10**6, 10**6), max_size=4),
    "allowlists": st.dictionaries(names, st.lists(names, max_size=3), max_size=3),
    "created_at": st.sampled_from(["2026-12-02T00:00:00Z", "2026-01-01T12:34:56Z"]),
})


def write(tmp, doc):
    path = os.path.join(tmp, "policy.json")
    write_policy(path, doc)
    return path


@example(body={"version": 1, "scope_roots": [], "protected_paths": ["a"], "limits": {}, "allowlists": {}, "created_at": "2026-12-02T00:00:00Z"}, position=0, flip=1)
@settings(max_examples=60)
@given(body=bodies, position=st.integers(0, 10**6), flip=st.integers(1, 255))
def test_any_single_byte_change_is_refused_or_changes_nothing(body, position, flip):
    with tempfile.TemporaryDirectory() as tmp:
        path = write(tmp, sign_policy(body, SK))
        original = load_policy(path, pinned_public_key=PK)
        data = bytearray(open(path, "rb").read())
        data[position % len(data)] ^= flip
        open(path, "wb").write(bytes(data))
        try:
            loaded = load_policy(path, pinned_public_key=PK)
        except PolicyInvalid:
            return
        assert loaded == original, "a changed policy was accepted with different content"


@settings(max_examples=60)
@given(body=bodies, victim=st.sampled_from([f for f in FIELDS if f != "version"]), replacement=st.integers(0, 3))
def test_every_field_edit_after_signing_is_refused(body, victim, replacement):
    with tempfile.TemporaryDirectory() as tmp:
        doc = sign_policy(body, SK)
        new = {0: [], 1: {}, 2: "x", 3: ["extra"]}[replacement]
        if doc[victim] == new:
            return
        doc[victim] = new
        try:
            load_policy(write(tmp, doc), pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError(f"an edited {victim!r} was accepted")


@settings(max_examples=40)
@given(body=bodies, victim=st.sampled_from(list(FIELDS) + ["sig"]))
def test_removing_any_field_or_the_signature_is_refused(body, victim):
    with tempfile.TemporaryDirectory() as tmp:
        doc = sign_policy(body, SK)
        del doc[victim]
        try:
            load_policy(write(tmp, doc), pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError(f"a policy without {victim!r} was accepted")


@settings(max_examples=40)
@given(body=bodies, extra_key=names.filter(lambda n: n not in FIELDS and n != "sig"), extra_value=st.integers(0, 9))
def test_adding_a_field_is_refused_even_if_it_is_signed(body, extra_key, extra_value):
    with tempfile.TemporaryDirectory() as tmp:
        unsigned_extra = sign_policy(body, SK)
        unsigned_extra[extra_key] = extra_value
        signed_extra = sign_policy({**body, extra_key: extra_value}, SK)
        for doc in (unsigned_extra, signed_extra):
            try:
                load_policy(write(tmp, doc), pinned_public_key=PK)
            except PolicyInvalid:
                continue
            raise AssertionError("a policy with an unknown field was accepted")


@settings(max_examples=40)
@given(body=bodies)
def test_a_signature_by_any_other_key_is_refused(body):
    with tempfile.TemporaryDirectory() as tmp:
        try:
            load_policy(write(tmp, sign_policy(body, OTHER_SK)), pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError("a policy signed by another key was accepted")


@settings(max_examples=40)
@given(body=bodies)
def test_an_unsigned_policy_is_refused(body):
    with tempfile.TemporaryDirectory() as tmp:
        try:
            load_policy(write(tmp, body), pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError("an unsigned policy was accepted")


@settings(max_examples=150)
@given(blob=st.binary(max_size=400))
def test_arbitrary_bytes_only_ever_raise_policy_invalid(blob):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "policy.json")
        open(path, "wb").write(blob)
        try:
            load_policy(path, pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError("garbage was accepted as a policy")


@settings(max_examples=60)
@given(doc=st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=8),
                        lambda kids: st.lists(kids, max_size=3) | st.dictionaries(st.text(max_size=6), kids, max_size=4), max_leaves=12))
def test_arbitrary_json_only_ever_raises_policy_invalid(doc):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "policy.json")
        open(path, "w").write(json.dumps(doc))
        try:
            load_policy(path, pinned_public_key=PK)
        except PolicyInvalid:
            return
        raise AssertionError("arbitrary JSON was accepted as a policy")


@settings(max_examples=300)
@given(body=bodies)
def test_the_generator_only_produces_policies_the_loader_accepts(body):
    """A property of the PROPERTY: without this, a generator that drifts into invalid policies makes the tamper tests fail for the
    wrong reason (it did, once: protected path '.' on Python 3.11)."""
    with tempfile.TemporaryDirectory() as tmp:
        load_policy(write(tmp, sign_policy(body, SK)), pinned_public_key=PK)


@settings(max_examples=200)
@given(parts=st.lists(safe_names, min_size=1, max_size=3))
def test_a_generated_path_never_has_a_dot_component_and_the_loader_accepts_it(parts):
    assert all(p not in (".", "..") for p in parts)
    with tempfile.TemporaryDirectory() as tmp:
        body = {"version": 1, "scope_roots": [], "protected_paths": ["/".join(parts)], "limits": {}, "allowlists": {}, "created_at": "2026-12-02T00:00:00Z"}
        load_policy(write(tmp, sign_policy(body, SK)), pinned_public_key=PK)
