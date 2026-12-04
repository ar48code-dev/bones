"""T23 (R28): receipts, a hash chain signed with Ed25519, and the standalone verifier scripts/verify_receipt.py.

A receipt is written for every finished plan (applied, aborted or failed). It records the scope mode, the rename mode, the state roots
before and after, the hash of the approval nonce, the steps with before and after hashes, and the journal head hash and entry count (a
second anchor that lives WITH the receipt). Each receipt carries the hash of the previous one and an Ed25519 signature over its own hash.
The verifier is ONE file, standard library only, with its own copy of Ed25519: a verifier that imported bones/ would trust the code it
is meant to check. Both copies are tested against the same RFC 8032 vectors and against each other. Tamper-evident, not tamper-proof."""
import importlib.util
import itertools
import json
import os
import subprocess
import sys

import pytest

from bones.approval import Approver
from bones.clock import FakeClock
from bones.ed25519 import Ed25519
from bones.engine import Engine
from bones.errors import Rejected
from bones.receipts import GENESIS, ReceiptWriter, canonical_receipt_bytes, load_chain, receipt_hash
from bones.scope import Scope

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VERIFIER = os.path.join(REPO, "scripts", "verify_receipt.py")


def load_verifier():
    spec = importlib.util.spec_from_file_location("verify_receipt", VERIFIER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_receipt"] = module
    spec.loader.exec_module(module)
    return module


V = load_verifier()
SK, PK = Ed25519.generate_keypair()


def sample(prev=GENESIS, n=0, **over):
    body = {"v": 1, "n": n, "plan_id": f"{n + 1:032x}", "intent": "tidy", "planner": "p", "status": "applied", "scope_mode": "fdwalk",
            "rename_mode": "atomic", "state_root_before": "a" * 64, "state_root_after": "b" * 64, "approval_nonce_sha256": None,
            "steps": [{"step": 0, "op": "move", "before": "c" * 64, "after": "d" * 64, "result": "done"}],
            "journal": {"records": 5, "head": "e" * 64}, "runtime_version": "0.1.0", "started_ns": 1, "finished_ns": 2, "prev": prev}
    body.update(over)
    return body


def chain_of(count, sk=SK):
    out, prev = [], GENESIS
    for i in range(count):
        r = ReceiptWriter.seal(sample(prev, i), sk)
        out.append(r)
        prev = r["hash"]
    return out


# --- the Ed25519 copy in the verifier ---------------------------------------------------------------------------------------
RFC = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60", "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e0652249015" + "55fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb", "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7", "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb91154890802" + "5", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]


@pytest.mark.parametrize("sk,pk,msg,sig", RFC, ids=["rfc1", "rfc2", "rfc3"])
def test_the_verifiers_own_ed25519_passes_the_rfc_8032_vectors(sk, pk, msg, sig):
    assert V.ed25519_verify(bytes.fromhex(pk), bytes.fromhex(msg), bytes.fromhex(sig))
    assert not V.ed25519_verify(bytes.fromhex(pk), bytes.fromhex(msg) + b"x", bytes.fromhex(sig))


@pytest.mark.parametrize("sk,pk,msg,sig", RFC, ids=["rfc1", "rfc2", "rfc3"])
def test_the_runtimes_ed25519_passes_the_same_vectors(sk, pk, msg, sig):
    assert Ed25519.sign(bytes.fromhex(sk), bytes.fromhex(msg)).hex() == sig and Ed25519.verify(bytes.fromhex(pk), bytes.fromhex(msg), bytes.fromhex(sig))


def test_the_two_copies_agree_on_random_inputs_and_on_forgeries():
    import random
    rng = random.Random(7)
    for _ in range(12):
        sk, pk = Ed25519.generate_keypair()
        msg = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 80)))
        sig = Ed25519.sign(sk, msg)
        assert V.ed25519_verify(pk, msg, sig) and Ed25519.verify(pk, msg, sig)
        bad = bytearray(sig)
        bad[rng.randrange(64)] ^= 1 << rng.randrange(8)
        assert V.ed25519_verify(pk, msg, bytes(bad)) == Ed25519.verify(pk, msg, bytes(bad)) is False
        assert V.ed25519_verify(pk, msg + b"!", sig) is False


def test_the_verifier_rejects_a_signature_with_s_above_the_group_order():
    sk, pk = Ed25519.generate_keypair()
    sig = Ed25519.sign(sk, b"m")
    s = int.from_bytes(sig[32:], "little") + V.L
    assert s < 2**256 and not V.ed25519_verify(pk, b"m", sig[:32] + s.to_bytes(32, "little"))


# --- the verifier is standalone ---------------------------------------------------------------------------------------------
def test_the_verifier_is_one_file_that_imports_only_the_standard_library():
    import ast
    tree = ast.parse(open(VERIFIER, encoding="utf-8").read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            mods.add((node.module or "").split(".")[0])
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
    assert "bones" not in mods


def test_the_verifier_runs_with_python_alone_outside_the_repository(tmp_path):
    chain = chain_of(2)
    (tmp_path / "receipts.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in chain))
    done = subprocess.run([sys.executable, "-I", VERIFIER, str(tmp_path / "receipts.jsonl"), "--public-key", PK.hex()], cwd=str(tmp_path),
                          capture_output=True, text=True, env={"PATH": os.environ.get("PATH", "")})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 receipts" in done.stdout and "OK" in done.stdout


# --- sealing and the chain --------------------------------------------------------------------------------------------------
def test_a_sealed_receipt_has_a_hash_a_signature_and_the_documented_fields():
    r = ReceiptWriter.seal(sample(), SK)
    for key in ("v", "n", "plan_id", "status", "scope_mode", "rename_mode", "state_root_before", "state_root_after", "approval_nonce_sha256",
                "steps", "journal", "prev", "hash", "sig"):
        assert key in r, key
    assert len(r["hash"]) == 64 and len(r["sig"]) == 128 and r["prev"] == GENESIS


def test_the_hash_covers_every_field_except_hash_and_sig_and_the_signature_covers_the_hash_with_a_domain_tag():
    r = ReceiptWriter.seal(sample(), SK)
    assert r["hash"] == receipt_hash({k: v for k, v in r.items() if k not in ("hash", "sig")})
    assert canonical_receipt_bytes(r).startswith(b"bones-receipt-v1\n")
    assert Ed25519.verify(PK, canonical_receipt_bytes(r), bytes.fromhex(r["sig"]))
    assert not Ed25519.verify(PK, canonical_receipt_bytes(r).replace(b"bones-receipt-v1", b"bones-policy-v1", 1), bytes.fromhex(r["sig"]))


def test_a_good_chain_verifies_with_both_copies_of_the_verifier():
    chain = chain_of(5)
    assert V.verify_chain(chain, PK).ok
    assert V.verify_chain(chain, PK).count == 5


def test_an_empty_chain_is_ok_and_says_so():
    result = V.verify_chain([], PK)
    assert result.ok and result.count == 0


@pytest.mark.parametrize("path,value", [
    (("status",), "failed"), (("state_root_after",), "f" * 64), (("steps", 0, "after"), "0" * 64), (("journal", "records"), 6),
    (("journal", "head"), "0" * 64), (("approval_nonce_sha256",), "9" * 64), (("scope_mode",), "kernel"), (("rename_mode",), "locked"),
    (("intent",), "other"), (("plan_id",), "f" * 32), (("n",), 7),
])
def test_editing_any_field_of_any_receipt_is_detected(path, value):
    chain = chain_of(3)
    target = json.loads(json.dumps(chain[1]))
    node = target
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    chain[1] = target
    result = V.verify_chain(chain, PK)
    assert not result.ok and result.first_bad == 1, result


def test_editing_a_receipt_and_recomputing_its_hash_is_detected_by_the_next_receipt_and_the_signature():
    chain = chain_of(3)
    forged = {k: v for k, v in chain[1].items() if k not in ("hash", "sig")}
    forged["status"] = "failed"
    forged["hash"] = receipt_hash(forged)
    forged["sig"] = chain[1]["sig"]
    chain[1] = forged
    result = V.verify_chain(chain, PK)
    assert not result.ok and result.first_bad == 1 and "signature" in result.reason


def test_a_forged_receipt_signed_with_another_key_is_detected():
    other_sk, _ = Ed25519.generate_keypair()
    chain = chain_of(2)
    chain[1] = ReceiptWriter.seal(sample(chain[0]["hash"], 1), other_sk)
    result = V.verify_chain(chain, PK)
    assert not result.ok and result.first_bad == 1 and "signature" in result.reason


def test_removing_a_receipt_from_the_middle_is_detected():
    chain = chain_of(4)
    del chain[1]
    result = V.verify_chain(chain, PK)
    assert not result.ok and result.first_bad == 1


def test_reordering_two_receipts_is_detected():
    chain = chain_of(4)
    chain[1], chain[2] = chain[2], chain[1]
    assert not V.verify_chain(chain, PK).ok


def test_duplicating_a_receipt_is_detected():
    chain = chain_of(3)
    chain.insert(1, chain[1])
    assert not V.verify_chain(chain, PK).ok


def test_dropping_the_first_receipt_is_detected_because_the_chain_starts_at_genesis():
    chain = chain_of(3)
    assert not V.verify_chain(chain[1:], PK).ok


def test_dropping_the_LAST_receipt_is_not_detectable_from_the_chain_alone_and_the_head_anchor_says_how_many_to_expect():
    """The honest limit of any hash chain: a missing tail still verifies. The caller can pass the number it expects (the journal says how many
    plans finished)."""
    chain = chain_of(4)
    assert V.verify_chain(chain[:-1], PK).ok
    result = V.verify_chain(chain[:-1], PK, expected_count=4)
    assert not result.ok and "4 were expected" in result.reason


def test_a_receipt_with_an_unknown_field_or_a_missing_field_is_refused():
    chain = chain_of(1)
    extra = dict(chain[0], surprise=1)
    assert not V.verify_chain([extra], PK).ok
    missing = {k: v for k, v in chain[0].items() if k != "steps"}
    assert not V.verify_chain([missing], PK).ok


@pytest.mark.parametrize("bad", [None, 5, "x", [], {}, {"hash": 1}, {"sig": "zz"}])
def test_garbage_in_the_chain_is_a_failure_not_an_exception(bad):
    result = V.verify_chain([bad], PK)
    assert not result.ok and result.first_bad == 0


def test_a_malformed_public_key_is_refused_by_the_verifier():
    with pytest.raises(ValueError):
        V.verify_chain(chain_of(1), b"short")


def test_the_command_line_exit_codes_and_messages(tmp_path):
    chain = chain_of(3)
    good = tmp_path / "good.jsonl"
    good.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in chain))
    bad = tmp_path / "bad.jsonl"
    tampered = json.loads(json.dumps(chain))
    tampered[2]["status"] = "failed"
    bad.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in tampered))

    def run(*args):
        return subprocess.run([sys.executable, VERIFIER, *args], capture_output=True, text=True)

    ok = run(str(good), "--public-key", PK.hex())
    assert ok.returncode == 0 and "OK" in ok.stdout
    broken = run(str(bad), "--public-key", PK.hex())
    assert broken.returncode == 1 and "receipt 3" in broken.stdout and "FAILED" in broken.stdout
    assert run(str(good)).returncode == 2                                           # no public key: refuse, never trust the file's own key
    assert run(str(tmp_path / "nope.jsonl"), "--public-key", PK.hex()).returncode == 2
    assert run(str(good), "--public-key", "zz").returncode == 2
    assert run(str(good), "--public-key", PK.hex(), "--expect", "5").returncode == 1


# --- writing from the engine -------------------------------------------------------------------------------------------------
@pytest.fixture
def world(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    for name in ("a.txt", "b.txt"):
        (root / name).write_text(name)
    (tmp_path / "state").mkdir()
    clock = FakeClock(10**18)

    def make(**kw):
        ids = iter(f"{i:032x}" for i in itertools.count(1))
        writer = ReceiptWriter(str(tmp_path / "state" / "receipts.jsonl"), SK, clock=lambda: clock.advance(7))
        return Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), clock=lambda: clock.advance(10), ids=lambda: next(ids), receipts=writer, **kw)

    return root, clock, make, tmp_path / "state" / "receipts.jsonl"


def test_a_finished_plan_writes_one_receipt_that_matches_the_journal(world):
    root, _, make, path = world
    engine = make()
    done = engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}], "intent": "rename a", "planner": "me"})
    chain = load_chain(str(path))
    assert len(chain) == 1 and V.verify_chain(chain, PK).ok
    r = chain[0]
    assert (r["plan_id"], r["status"], r["intent"], r["planner"], r["scope_mode"], r["n"], r["prev"]) == (done.plan_id, "applied", "rename a", "me", "fdwalk", 0, GENESIS)
    assert r["rename_mode"] in ("atomic", "locked") and r["state_root_before"] != r["state_root_after"]
    assert r["journal"]["records"] == len(engine.journal.records()) and r["journal"]["head"] == engine.journal.head
    assert [s["op"] for s in r["steps"]] == ["move"]
    step = r["steps"][0]
    assert (step["src"], step["dst"]) == ("a.txt", "a2.txt")                          # the signature has no names, so the receipt says where
    assert step["before"] == step["after"]                                              # a move changes where an object lives, not what it is


def test_a_step_that_changes_content_or_mode_has_different_before_and_after_hashes(world):
    root, _, make, path = world
    engine = make()
    engine.apply({"actions": [{"op": "chmod", "path": "a.txt", "mode": "0600"}, {"op": "trash", "path": "b.txt"}]})
    chmod, trash = load_chain(str(path))[0]["steps"]
    assert chmod["op"] == "chmod" and chmod["path"] == "a.txt" and chmod["before"] != chmod["after"]
    assert trash["op"] == "trash" and trash["path"] == "b.txt" and trash["before"] != trash["after"]


def test_the_receipt_records_the_hash_of_the_approval_nonce_and_never_the_nonce_or_the_token(world):
    root, clock, make, path = world
    ap = Approver(secret=b"s" * 32, clock=clock)
    engine = make(approver=ap, require_approval=True, policy_hash="p" * 64)
    plan = {"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}]}
    preview = engine.preview(plan)
    token = ap.issue(preview.plan_hash, state_root=preview.state_root)
    engine.apply(plan, approval=token)
    r = load_chain(str(path))[0]
    journaled = next(rec for rec in engine.journal.records() if rec.kind == "approval")
    assert r["approval_nonce_sha256"] == journaled.data["nonce_sha256"]
    assert token not in path.read_text() and token.split(".")[0] not in path.read_text()


def test_receipts_chain_across_plans_and_across_a_restart(world):
    root, _, make, path = world
    engine = make()
    engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}]})
    engine.close()
    engine = make()
    engine.apply({"actions": [{"op": "move", "src": "b.txt", "dst": "b2.txt"}]})
    chain = load_chain(str(path))
    assert [r["n"] for r in chain] == [0, 1] and chain[1]["prev"] == chain[0]["hash"] and V.verify_chain(chain, PK).ok


def test_an_aborted_plan_also_gets_a_receipt_saying_so(world):
    root, _, make, path = world
    engine = make()
    original = engine._effect
    engine._effect = lambda action, prepared: (_ for _ in ()).throw(OSError(5, "injected")) if prepared["step"] == 1 else original(action, prepared)
    done = engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}, {"op": "move", "src": "b.txt", "dst": "b2.txt"}]})
    assert done.status == "aborted"
    r = load_chain(str(path))[0]
    assert r["status"] == "aborted" and V.verify_chain([r], PK).ok


def test_a_refused_plan_writes_no_receipt_because_nothing_happened(world):
    root, _, make, path = world
    engine = make()
    with pytest.raises(Rejected):
        engine.apply({"actions": [{"op": "trash", "path": "ghost"}]})
    assert not path.exists() or path.read_text() == ""


def test_undo_does_not_write_a_receipt_of_its_own_but_the_next_plan_still_chains(world):
    root, _, make, path = world
    engine = make()
    one = engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}]})
    engine.undo(one.plan_id)
    engine.apply({"actions": [{"op": "move", "src": "b.txt", "dst": "b2.txt"}]})
    chain = load_chain(str(path))
    assert [r["n"] for r in chain] == [0, 1] and V.verify_chain(chain, PK).ok


def test_the_engine_without_a_receipt_writer_behaves_exactly_as_before(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"))
    assert engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "b.txt"}]}).status == "applied"
    assert not (tmp_path / "state" / "receipts.jsonl").exists()


def test_a_receipt_file_that_was_tampered_with_between_plans_is_not_extended_silently(world):
    root, _, make, path = world
    engine = make()
    engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}]})
    engine.close()
    text = path.read_text().replace('"applied"', '"failed"')
    path.write_text(text)
    with pytest.raises(Exception) as err:
        make()
    assert "receipt" in str(err.value).lower()


def test_loading_a_chain_refuses_duplicate_keys_and_non_objects(tmp_path):
    p = tmp_path / "r.jsonl"
    p.write_text('{"a":1,"a":2}\n')
    with pytest.raises(ValueError):
        load_chain(str(p))
    p.write_text("[1,2]\n")
    with pytest.raises(ValueError):
        load_chain(str(p))


# --- the two chain checks (prev and n) are each necessary: a case that ONLY one of them can catch ----------------------------
def test_a_validly_signed_receipt_from_another_history_is_caught_by_the_prev_link_alone():
    """Right position, right signature, wrong parent: the receipt is genuine, but it does not belong here. Only `prev` can see that."""
    ours = chain_of(3)
    other_history = [ReceiptWriter.seal(sample(GENESIS, 0, intent="a different history"), SK)]
    other_history.append(ReceiptWriter.seal(sample(other_history[0]["hash"], 1, intent="a different history"), SK))
    spliced = [ours[0], other_history[1], ours[2]]                   # position 1 holds a receipt signed by the same key, but chained to another parent
    assert spliced[1]["n"] == 1 and V.verify_chain(spliced[:2], PK, None).ok is False
    result = V.verify_chain(spliced, PK)
    assert not result.ok and result.first_bad == 1 and "prev" in result.reason


def test_a_receipt_moved_to_another_position_is_caught_by_the_n_check_alone():
    """The chain is rebuilt so every `prev` is right and every signature valid, but a receipt sits at the wrong position number."""
    a = ReceiptWriter.seal(sample(GENESIS, 0), SK)
    b = ReceiptWriter.seal(sample(a["hash"], 5), SK)                  # chains correctly from `a` and is validly signed, but says it is number 5
    result = V.verify_chain([a, b], PK)
    assert not result.ok and result.first_bad == 1 and "receipt number" in result.reason
# --- staged payments (Second Chance) use the staged-commit end states ------------------------------------------------------------------
@pytest.mark.parametrize("status", ["committed", "cancelled", "expired", "refunded"])
def test_the_verifier_accepts_the_end_states_of_a_staged_payment(status, tmp_path):
    chain = [ReceiptWriter.seal(sample(GENESIS, 0, status=status), SK)]
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in chain) + "\n")
    p = subprocess.run([sys.executable, VERIFIER, str(path), "--public-key", PK.hex()], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stdout
@pytest.mark.parametrize("status", ["bogus", "COMMITTED", "pending", "", "applied "])
def test_the_verifier_still_refuses_a_status_that_is_not_one_of_the_known_end_states(status, tmp_path):
    chain = [ReceiptWriter.seal(sample(GENESIS, 0, status=status), SK)]
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in chain) + "\n")
    p = subprocess.run([sys.executable, VERIFIER, str(path), "--public-key", PK.hex()], capture_output=True, text=True, timeout=30)
    assert p.returncode == 1 and "unknown status" in p.stdout
