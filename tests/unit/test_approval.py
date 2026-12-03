"""T22 (R27): plan hash, plan-bound HMAC tokens, single use, and the engine gate.

A token approves ONE plan on ONE state of the folder, once, for a short time:
  plan hash   SHA-256 of the canonical JSON of {actions, scope id, lint settings, state root before, policy hash, runtime version}
  token       HMAC-SHA256 over (plan hash, random nonce, expiry); the secret exists only in the process that approves
  executor    recomputes the plan hash from the plan it is about to run and refuses a mismatch, a changed state root, an expired
              token, or a reused one; the nonce (as a hash) is journaled BEFORE the plan starts, so a crash cannot make a token reusable."""
import base64
import itertools

import pytest

from bones.approval import (
    DEFAULT_TTL_NS, Approver, lint_settings_dict, plan_hash, scope_id,
)
from bones.clock import FakeClock
from bones.engine import Engine
from bones.errors import Rejected
from bones.linter import LintSettings
from bones.manifest import build_manifest, state_root
from bones.scope import Scope

ACTIONS = [{"op": "move", "src": "a.txt", "dst": "b.txt"}]
BASE = dict(actions=ACTIONS, scope_id="s" * 32, lint_settings=None, state_root_before="r" * 64, policy_hash="p" * 64, runtime_version="1.0")


def h(**over):
    return plan_hash(**{**BASE, **over})


# --- the plan hash ---------------------------------------------------------------------------------------------------------
def test_the_plan_hash_is_a_stable_sha256_hex_digest():
    assert len(h()) == 64 and int(h(), 16) >= 0 and h() == h()


@pytest.mark.parametrize("field,value", [
    ("actions", [{"op": "move", "src": "a.txt", "dst": "c.txt"}]), ("actions", ACTIONS + ACTIONS), ("actions", []),
    ("scope_id", "t" * 32), ("lint_settings", {"blast_entries": 0.4}), ("state_root_before", "q" * 64), ("policy_hash", "o" * 64),
    ("runtime_version", "1.1"),
])
def test_changing_any_component_changes_the_plan_hash(field, value):
    assert h(**{field: value}) != h()


def test_key_order_does_not_matter_but_action_order_does():
    assert h(actions=[{"dst": "b.txt", "src": "a.txt", "op": "move"}]) == h()
    two = [{"op": "mkdir", "path": "d"}, {"op": "trash", "path": "x"}]
    assert h(actions=two) != h(actions=list(reversed(two)))


def test_lint_settings_are_part_of_the_hash_so_loosening_a_rule_voids_the_token():
    strict, loose = lint_settings_dict(LintSettings(never_touch=("keep",))), lint_settings_dict(LintSettings())
    assert strict != loose and h(lint_settings=strict) != h(lint_settings=loose) != h(lint_settings=None)


def test_scope_ids_differ_by_folder_and_are_stable(tmp_path):
    assert scope_id(str(tmp_path / "a")) == scope_id(str(tmp_path / "a")) != scope_id(str(tmp_path / "b"))
    assert len(scope_id("/x")) == 32


# --- tokens ----------------------------------------------------------------------------------------------------------------
@pytest.fixture
def parts():
    clock = FakeClock(10**18)
    return clock, Approver(secret=b"k" * 32, clock=clock)


def test_a_token_is_accepted_for_the_plan_it_was_issued_for(parts):
    clock, ap = parts
    token = ap.issue(h())
    checked = ap.check(token, h())
    assert len(checked.nonce_sha256) == 64 and checked.expires_ns == 10**18 + DEFAULT_TTL_NS


def test_the_default_lifetime_is_120_seconds(parts):
    assert DEFAULT_TTL_NS == 120 * 10**9


def test_a_token_is_refused_for_any_other_plan_hash(parts):
    _, ap = parts
    with pytest.raises(Rejected) as err:
        ap.check(ap.issue(h()), h(policy_hash="z" * 64))
    assert err.value.rule == "R27.plan_mismatch"


def test_a_changed_state_root_is_reported_as_such_when_the_issuer_remembers_it(parts):
    _, ap = parts
    token = ap.issue(h(), state_root="r" * 64)
    with pytest.raises(Rejected) as err:
        ap.check(token, h(state_root_before="q" * 64), expected_state_root="q" * 64)
    assert err.value.rule == "R27.state_changed"


def test_a_token_is_valid_until_its_expiry_and_not_at_it(parts):
    clock, ap = parts
    token = ap.issue(h())
    clock.set(10**18 + DEFAULT_TTL_NS - 1)
    ap.check(token, h())
    clock.set(10**18 + DEFAULT_TTL_NS)
    with pytest.raises(Rejected) as err:
        ap.check(token, h())
    assert err.value.rule == "R27.expired"


def test_a_token_is_single_use(parts):
    _, ap = parts
    token = ap.issue(h())
    ap.consume(ap.check(token, h()).nonce_sha256)
    with pytest.raises(Rejected) as err:
        ap.check(token, h())
    assert err.value.rule == "R27.reused"


def test_checking_does_not_consume_only_consume_does(parts):
    _, ap = parts
    token = ap.issue(h())
    ap.check(token, h())
    ap.check(token, h())


def test_a_reused_token_is_reported_as_reused_even_when_the_plan_differs(parts):
    _, ap = parts
    token = ap.issue(h())
    ap.consume(ap.check(token, h()).nonce_sha256)
    with pytest.raises(Rejected) as err:
        ap.check(token, h(policy_hash="z" * 64))
    assert err.value.rule == "R27.reused"


def test_two_tokens_for_the_same_plan_have_different_nonces(parts):
    _, ap = parts
    a, b = ap.issue(h()), ap.issue(h())
    assert a != b and ap.check(a, h()).nonce_sha256 != ap.check(b, h()).nonce_sha256


def test_a_token_made_with_another_secret_is_refused(parts):
    clock, ap = parts
    other = Approver(secret=b"j" * 32, clock=clock)
    with pytest.raises(Rejected) as err:
        ap.check(other.issue(h()), h())
    assert err.value.rule == "R27.bad_token"


def test_changing_any_single_character_of_a_token_is_refused_including_the_padding_bits_of_each_part(parts):
    """Every position, and two different replacements. The last character of a base64 part carries bits that decode to nothing: a loose
    decoder would accept the altered text as the same token. The token is canonical, so it must be refused."""
    _, ap = parts
    token = ap.issue(h())
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    refused = 0
    for i, ch in enumerate(token):
        if ch == ".":
            continue
        for step in (1, 5):
            bad = token[:i] + alphabet[(alphabet.index(ch) + step) % len(alphabet)] + token[i + 1:]
            with pytest.raises(Rejected) as err:
                ap.check(bad, h())
            assert err.value.rule == "R27.bad_token", (i, step, err.value.rule)
            refused += 1
    assert refused >= 2 * (len(token) - 1)
    ap.check(token, h())                                    # the real one still works: nothing above consumed it


@pytest.mark.parametrize("text", ["", ".", "abc", "a.b", "....", "x" * 5000, "!!!.???", "A" * 75 + "." + "A" * 43, None, 5, b"bytes", ["x"]])
def test_malformed_tokens_are_refused_with_a_named_rule_not_an_exception(parts, text):
    _, ap = parts
    with pytest.raises(Rejected) as err:
        ap.check(text, h())
    assert err.value.rule == "R27.bad_token"


def test_a_token_whose_payload_has_the_wrong_length_is_refused_even_with_a_valid_mac(parts):
    import hashlib
    import hmac
    from bones.approval import MAC_DOMAIN
    _, ap = parts
    payload = b"short"
    mac = hmac.new(b"k" * 32, MAC_DOMAIN + payload, hashlib.sha256).digest()
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    with pytest.raises(Rejected) as err:
        ap.check(b64(payload) + "." + b64(mac), h())
    assert err.value.rule == "R27.bad_token"


def test_secrets_that_are_too_short_are_refused():
    for bad in (b"", b"x" * 15, "text", 5, ["k"]):
        with pytest.raises(ValueError):
            Approver(secret=bad)
    Approver(secret=b"x" * 16)


def test_without_a_secret_each_approver_makes_its_own_random_one():
    clock = FakeClock(10**18)
    token = Approver(clock=clock).issue(h())
    with pytest.raises(Rejected) as err:
        Approver(clock=clock).check(token, h())
    assert err.value.rule == "R27.bad_token"


def test_the_lifetime_must_be_positive_and_is_capped():
    for bad in (0, -1, True, 1.5, 10**20):
        with pytest.raises(ValueError):
            Approver(secret=b"k" * 32, ttl_ns=bad)


def test_used_nonces_can_be_loaded_from_the_journal(parts):
    clock, ap = parts
    token = ap.issue(h())
    nonce = ap.check(token, h()).nonce_sha256
    fresh = Approver(secret=b"k" * 32, clock=clock, used=[nonce])
    with pytest.raises(Rejected) as err:
        fresh.check(token, h())
    assert err.value.rule == "R27.reused"


def test_a_token_never_contains_the_secret_or_the_plan_in_clear(parts):
    _, ap = parts
    token = ap.issue(h())
    padded = lambda part: part + "=" * (-len(part) % 4)
    raw = base64.urlsafe_b64decode(padded(token.split(".")[0]))
    assert b"k" * 32 not in raw and len(raw) == 32 + 16 + 8              # the plan hash, the nonce and the expiry, nothing else


# --- the engine ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def world(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (root / name).write_text(name)
    (tmp_path / "state").mkdir()
    clock = FakeClock(10**18)
    ap = Approver(secret=b"s" * 32, clock=clock)

    def make(approver=None, **kw):
        ids = iter(f"{i:032x}" for i in itertools.count(1))
        return Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), approver=approver or ap, require_approval=True, policy_hash="p" * 64,
                      clock=lambda: clock.advance(10), ids=lambda: next(ids), **kw)

    return root, clock, ap, make


MOVE = {"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}], "intent": "rename"}


def approve(engine, ap, plan=MOVE):
    preview = engine.preview(plan)
    assert preview.ok and preview.plan_hash and preview.state_root
    return ap.issue(preview.plan_hash, state_root=preview.state_root)


def test_preview_carries_the_plan_hash_and_the_state_root_the_token_will_bind_to(world):
    root, clock, ap, make = world
    engine = make()
    preview = engine.preview(MOVE)
    assert preview.state_root == state_root(build_manifest(engine.scope, "deep"))
    expected = plan_hash(ACTIONS_OF(MOVE), scope_id(engine.scope.root_path), None, preview.state_root, "p" * 64)
    assert preview.plan_hash == expected


def ACTIONS_OF(plan):
    return plan["actions"]


def test_an_engine_that_requires_approval_refuses_a_plan_without_a_token_and_changes_nothing(world):
    root, _, _, make = world
    engine = make()
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE)
    assert err.value.rule == "R27.approval_required" and (root / "a.txt").exists() and engine.journal.records() == ()


def test_an_approved_plan_runs_once_and_the_nonce_hash_is_journaled_before_the_plan_starts(world):
    root, _, ap, make = world
    engine = make()
    result = engine.apply(MOVE, approval=approve(engine, ap))
    assert result.status == "applied" and (root / "a2.txt").exists()
    kinds = [r.kind for r in engine.journal.records()]
    assert kinds.index("approval") < kinds.index("plan_begin")                    # durable before anything can change
    record = next(r for r in engine.journal.records() if r.kind == "approval")
    assert len(record.data["nonce_sha256"]) == 64 and record.data["plan_id"] == result.plan_id


def test_the_same_token_cannot_run_a_second_time(world):
    """The folder is put back first, so the plan is valid again and the ONLY thing that can refuse it is the reused token."""
    root, _, ap, make = world
    engine = make()
    token = approve(engine, ap)
    engine.apply(MOVE, approval=token)
    (root / "a2.txt").rename(root / "a.txt")
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval=token)
    assert err.value.rule == "R27.reused"


def test_a_token_stays_used_after_the_engine_restarts(world):
    root, clock, ap, make = world
    engine = make()
    token = approve(engine, ap)
    engine.apply(MOVE, approval=token)
    engine.close()
    again = make(approver=Approver(secret=b"s" * 32, clock=clock))      # a NEW process: it knows nothing except what the journal says
    (root / "a2.txt").rename(root / "a.txt")                                   # put the folder back so ONLY reuse can be the reason
    with pytest.raises(Rejected) as err:
        again.apply(MOVE, approval=token)
    assert err.value.rule == "R27.reused"


def test_an_edited_plan_is_refused(world):
    root, _, ap, make = world
    engine = make()
    token = approve(engine, ap)
    evil = {"actions": [{"op": "trash", "path": "a.txt"}], "intent": "rename"}
    with pytest.raises(Rejected) as err:
        engine.apply(evil, approval=token)
    assert err.value.rule == "R27.plan_mismatch" and (root / "a.txt").exists()


def test_a_folder_that_changed_after_the_approval_is_refused_and_says_so(world):
    root, _, ap, make = world
    engine = make()
    token = approve(engine, ap)
    (root / "c.txt").write_text("changed after the person looked at the preview")
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval=token)
    assert err.value.rule == "R27.state_changed" and (root / "a.txt").exists()


def test_an_expired_token_is_refused(world):
    root, clock, ap, make = world
    engine = make()
    token = approve(engine, ap)
    clock.advance(DEFAULT_TTL_NS + 1)
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval=token)
    assert err.value.rule == "R27.expired"


def test_a_refused_token_is_not_consumed_so_the_person_can_still_use_it_on_the_right_plan(world):
    root, _, ap, make = world
    engine = make()
    token = approve(engine, ap)
    with pytest.raises(Rejected):
        engine.apply({"actions": [{"op": "trash", "path": "a.txt"}]}, approval=token)
    assert engine.apply(MOVE, approval=token).status == "applied"


def test_a_token_made_by_another_process_secret_is_refused(world):
    root, clock, ap, make = world
    engine = make()
    foreign = Approver(secret=b"x" * 32, clock=clock)
    preview = engine.preview(MOVE)
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval=foreign.issue(preview.plan_hash))
    assert err.value.rule == "R27.bad_token"


def test_undo_never_needs_a_token(world):
    root, _, ap, make = world
    engine = make()
    done = engine.apply(MOVE, approval=approve(engine, ap))
    assert engine.undo(done.plan_id).fully_restored


def test_an_engine_without_an_approver_behaves_exactly_as_before(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"))
    assert engine.preview(MOVE).plan_hash is None
    assert engine.apply(MOVE).status == "applied"


def test_a_token_given_to_an_engine_that_has_no_approver_is_an_error_not_silently_ignored(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"))
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval="whatever")
    assert err.value.rule == "R27.no_approver" and (root / "a.txt").exists()


def test_require_approval_without_an_approver_is_refused_at_construction(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (tmp_path / "state").mkdir()
    with pytest.raises(ValueError):
        Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), require_approval=True)


def test_a_blocking_lint_finding_is_still_refused_after_a_valid_approval(world, tmp_path):
    root, clock, ap, _ = world
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state2"), approver=ap, require_approval=True, policy_hash="p" * 64,
                    lint_settings=LintSettings(never_touch=("a.txt",)), clock=lambda: clock.advance(1))
    preview = engine.preview(MOVE)
    with pytest.raises(Rejected) as err:
        engine.apply(MOVE, approval=ap.issue(preview.plan_hash))
    assert err.value.rule == "R26.blocked_by_lint"


def test_the_goal_and_the_planner_name_are_not_part_of_the_approval_but_the_actions_are(world):
    """R27 lists actions, scope, lint settings, state root, policy hash and version. A different sentence for the same actions is the same
    approval; a different action is not."""
    root, _, ap, make = world
    engine = make()
    one = engine.preview({"actions": MOVE["actions"], "intent": "rename a", "planner": "x"}).plan_hash
    two = engine.preview({"actions": MOVE["actions"], "intent": "something else entirely", "planner": "y"}).plan_hash
    other = engine.preview({"actions": [{"op": "move", "src": "a.txt", "dst": "zzz.txt"}]}).plan_hash
    assert one == two != other


def test_a_token_for_one_scope_is_refused_in_another_folder(world, tmp_path):
    root, clock, ap, make = world
    engine = make()
    token = approve(engine, ap)
    other = tmp_path / "other"
    other.mkdir()
    (other / "a.txt").write_text("a")
    twin = Engine(Scope(str(other), "fdwalk"), str(tmp_path / "state_other"), approver=ap, require_approval=True, policy_hash="p" * 64,
                  clock=lambda: clock.advance(10))
    with pytest.raises(Rejected) as err:
        twin.apply(MOVE, approval=token)
    assert err.value.rule in ("R27.plan_mismatch", "R27.state_changed") and (other / "a.txt").exists()


def test_the_token_mac_is_exactly_hmac_sha256_of_the_domain_tag_and_the_payload():
    """Pinned by hand so the domain separation cannot silently disappear: the MAC key is the secret, the message is tag + payload."""
    import hashlib
    import hmac
    from bones.approval import MAC_DOMAIN
    ap = Approver(secret=b"k" * 32, clock=FakeClock(10**18))
    token = ap.issue(h())
    left, right = token.split(".")
    pad = lambda t: t + "=" * (-len(t) % 4)
    payload, mac = base64.urlsafe_b64decode(pad(left)), base64.urlsafe_b64decode(pad(right))
    assert mac == hmac.new(b"k" * 32, MAC_DOMAIN + payload, hashlib.sha256).digest()
    assert mac != hmac.new(b"k" * 32, payload, hashlib.sha256).digest()          # and it is NOT the plain MAC of the payload
    assert MAC_DOMAIN.startswith(b"bones-approval-v1")


def test_the_state_root_in_the_preview_is_the_one_of_the_snapshot_that_was_simulated_not_a_second_reading(world, monkeypatch):
    """Close the gap between 'what was simulated' and 'what was approved': a file that appears AFTER the snapshot was taken must not be
    folded into the state root the person approves, because the simulation never saw it."""
    import bones.engine as engine_module
    root, _, ap, make = world
    engine = make()
    before = state_root(build_manifest(engine.scope, "deep"))
    real_take = engine_module.take

    def take_then_change(scope, **kw):
        snap = real_take(scope, **kw)
        (root / "appeared-after-the-snapshot.txt").write_text("late")
        return snap

    monkeypatch.setattr(engine_module, "take", take_then_change)
    preview = engine.preview(MOVE)
    assert preview.state_root == before
    assert preview.state_root != state_root(build_manifest(engine.scope, "deep"))      # the folder really is different now
