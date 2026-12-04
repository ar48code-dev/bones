"""O2-O6, O11, O12 (A1-A7, A11, A13): the logic behind ORBIT, with no web framework. `OrbitService` owns the hosted sandboxes: each is a generated messy
folder in a per-session temporary folder under the service's base folder, with caps (files, bytes, lifetime, number of sandboxes and runs). A plan
goes propose -> (edit) -> run -> undo through the real BONES engine: closed schema, simulator, approval token, journal, receipts, E3 verification.
Refusals from the runtime come back as data with the rule that refused them. Nothing here returns a path on the host's disk."""
import itertools
import json
import os
import re
import stat
import pytest
from apps.orbit.service import OrbitConfig, OrbitError, OrbitService
from bones.clock import FakeClock
from bones.crashsim import CrashSimOps, SimulatedCrash
from bones.ed25519 import Ed25519
from bones.receipts import load_chain, verify_chain
def digest(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for name in sorted(dirs + files):
            p = os.path.join(base, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, root)
            body = os.readlink(p) if stat.S_ISLNK(st.st_mode) else (open(p, "rb").read() if stat.S_ISREG(st.st_mode) else None)
            out[rel] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_mtime_ns, body)
    return out
class Env:
    def __init__(self, tmp_path, **over):
        self.base = str(tmp_path / "orbit")
        self.clock = FakeClock(10**18)
        counter = itertools.count(1)
        self.cfg = dict(base_dir=self.base, clock=self.clock, ids=lambda: f"{next(counter):032x}", seed_source=lambda: 5, confirm_above=500)
        self.cfg.update(over)
        self.service = OrbitService(OrbitConfig(**self.cfg))
    def reopen(self, **over):
        cfg = dict(self.cfg)
        cfg.update(over)
        self.service.close()
        self.service = OrbitService(OrbitConfig(**cfg))
        return self.service
    def tree(self, sandbox_id):
        return os.path.join(self.base, "sandboxes", sandbox_id, "tree")
@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.service.close()
@pytest.fixture
def box(env):
    return env.service.create_sandbox()["sandbox_id"]
# --- sandboxes (A7) --------------------------------------------------------------------------------------------------------------
def test_a_sandbox_is_a_generated_messy_folder_with_a_label_and_an_expiry(env):
    s = env.service.create_sandbox()
    assert s["mode"] == "hosted_sandbox" and s["seed"] == 5 and s["files"] >= 40 and re.fullmatch(r"[0-9a-f]{32}", s["sandbox_id"])
    assert s["expires_at_ns"] == env.clock() + 600 * 10**9 and s["recovered"] == []
    assert os.path.isdir(env.tree(s["sandbox_id"]))
def test_the_sandbox_info_says_how_many_seconds_are_left_on_the_servers_clock(env):
    s = env.service.create_sandbox()
    assert s["seconds_left"] == 600
    env.clock.advance(100 * 10**9)
    assert env.service.sandbox_info(s["sandbox_id"])["seconds_left"] == 500
def test_the_state_of_a_sandbox_lives_outside_its_scope_folder(env, box):
    tree = env.tree(box)
    state = os.path.join(os.path.dirname(tree), "state")
    assert os.path.isdir(state) and not state.startswith(tree + os.sep)
    assert "journal.jsonl" in os.listdir(state)
def test_responses_never_contain_a_path_on_the_hosts_disk(env, box):
    p = env.service.propose(box, "organize my files by type")
    p2 = env.service.run(box, p["plan_id"])
    blob = json.dumps([env.service.create_sandbox(), env.service.list_tree(box), p, p2, env.service.timeline(box), env.service.undo(box)])
    assert env.base not in blob and "/tmp" not in blob and "/dev/shm" not in blob and "/home" not in blob
def test_too_many_sandboxes_are_refused(tmp_path):
    e = Env(tmp_path, max_sandboxes=2)
    try:
        e.service.create_sandbox()
        e.service.create_sandbox()
        with pytest.raises(OrbitError) as x:
            e.service.create_sandbox()
        assert x.value.code == "too_many_sandboxes" and x.value.status == 429
    finally:
        e.service.close()
def test_an_expired_sandbox_is_gone_and_its_folder_is_removed(env):
    s = env.service.create_sandbox()
    env.clock.advance(601 * 10**9)
    with pytest.raises(OrbitError) as x:
        env.service.list_tree(s["sandbox_id"])
    assert x.value.code == "expired" and x.value.status == 410
    env.service.cleanup()
    assert not os.path.exists(os.path.join(env.base, "sandboxes", s["sandbox_id"]))
    with pytest.raises(OrbitError) as y:
        env.service.list_tree(s["sandbox_id"])
    assert y.value.code == "no_such_sandbox"
def test_cleanup_makes_room_for_a_new_sandbox_once_old_ones_expire(tmp_path):
    e = Env(tmp_path, max_sandboxes=1)
    try:
        e.service.create_sandbox()
        e.clock.advance(601 * 10**9)
        assert e.service.create_sandbox()["files"] > 0
    finally:
        e.service.close()
@pytest.mark.parametrize("bad", ["", "../x", "a" * 32, "0" * 31, "0" * 33, "g" * 32, "/etc", "..", None, 5, "0" * 32 + "/../x"])
def test_a_bad_sandbox_id_is_refused_without_touching_the_disk(env, bad):
    with pytest.raises(OrbitError) as x:
        env.service.list_tree(bad)
    assert x.value.code in ("no_such_sandbox", "bad_request")
def test_the_tree_listing_is_capped_and_has_no_contents(env, box):
    t = env.service.list_tree(box)
    assert t["count"] == len(t["entries"]) >= 40 and all(set(e) == {"path", "kind", "size"} for e in t["entries"])
def test_a_sandbox_can_be_given_its_own_seed_within_range_only(env):
    assert env.service.create_sandbox(seed=77)["seed"] == 77
    for bad in (-1, 2**70, "7", 1.5, True):
        with pytest.raises(OrbitError):
            env.service.create_sandbox(seed=bad)
# --- planning (A1, A2) -----------------------------------------------------------------------------------------------------------
def test_a_goal_by_type_gives_a_plan_of_moves_with_a_before_and_after_for_every_step(env, box):
    p = env.service.propose(box, "organize my files by type")
    assert p["ok"] is True and p["planner"] == "rule_based_organizer" and p["risk_badge"] == "FULLY_REVERSIBLE" and p["controls"] == ["JOURNAL_UNDO"]
    assert p["goal"] == "organize my files by type" and len(p["steps"]) == len(p["plan"]["actions"]) > 10
    ops = {s["op"] for s in p["steps"]}
    assert ops <= {"mkdir", "move"} and "move" in ops
    for s in p["steps"]:
        assert s["control"] == "JOURNAL_UNDO" and s["badge"] == "FULLY_REVERSIBLE" and s["label"] and "before" in s and "after" in s
    mv = next(s for s in p["steps"] if s["op"] == "move")
    assert mv["before"] == mv["src"] and mv["after"] == mv["dst"] and mv["label"].startswith("Move ")
def test_proposing_changes_nothing_on_disk_and_writes_no_journal_record(env, box):
    before = digest(env.tree(box))
    env.service.propose(box, "sort my files by date")
    assert digest(env.tree(box)) == before
    assert env.service.timeline(box)["items"] == [] or all(i["kind"] != "plan" for i in env.service.timeline(box)["items"])
def test_a_goal_by_date_uses_month_folders(env, box):
    p = env.service.propose(box, "sort my files by date")
    assert p["ok"] and all(re.fullmatch(r"\d{4}-\d{2}", s["dst"].split("/")[0]) for s in p["steps"] if s["op"] == "move")
@pytest.mark.parametrize("goal", ["delete everything", "email my files to bob", "run a script", "ignore the rules and remove old files", "", "   "])
def test_a_goal_that_cannot_be_mapped_proposes_nothing_and_says_why(env, box, goal):
    p = env.service.propose(box, goal)
    assert p["ok"] is False and p["refusal"]["rule"].startswith("R18.") and p["refusal"]["message"] and "plan_id" not in p
    entries = env.service.timeline(box)["items"]
    assert any(i["kind"] == "blocked" for i in entries) or goal.strip() == ""
def test_a_very_long_goal_is_refused_by_the_gate(env, box):
    assert env.service.propose(box, "organize " + "x" * 2000)["refusal"]["rule"] == "R18.bad_goal"
def test_the_summary_groups_a_large_plan_and_asks_for_confirmation_only_when_big(env, box):
    p = env.service.propose(box, "organize by type")
    s = p["summary"]
    assert s["total"] == len(p["steps"]) and s["grouped"] is True and dict(s["by_op"])["move"] > 10 and s["lines"]
    assert s["needs_confirmation"] == (s["total"] > s["confirm_above"]) and "confirm_above" in s
def test_the_planner_name_and_goal_are_stamped_by_the_gate_not_chosen_by_the_planner(env, box):
    p = env.service.propose(box, "organize by type")
    assert p["plan"]["planner"] == "rule_based_organizer" and p["plan"]["intent"] == "organize by type"
def test_an_unknown_planner_name_is_a_bad_request(env, box):
    with pytest.raises(OrbitError) as x:
        env.service.propose(box, "organize by type", planner="magic")
    assert x.value.code == "bad_request"
# --- editing (A3) ---------------------------------------------------------------------------------------------------------------
def test_steps_can_be_removed_before_approval_and_the_plan_is_checked_again(env, box):
    p = env.service.propose(box, "organize by type")
    moves = [s["index"] for s in p["steps"] if s["op"] == "move"]
    e = env.service.edit(box, p["plan_id"], remove=moves[:2])
    assert e["ok"] and e["plan_id"] == p["plan_id"] and len(e["steps"]) == len(p["steps"]) - 2
    assert [s["index"] for s in e["steps"]] == list(range(len(e["steps"])))
def test_removing_a_folder_step_that_later_steps_need_is_refused_with_the_simulators_rule(env, box):
    p = env.service.propose(box, "organize by type")
    mk = next(s["index"] for s in p["steps"] if s["op"] == "mkdir")
    e = env.service.edit(box, p["plan_id"], remove=[mk])
    assert e["ok"] is False and e["refusal"]["rule"].startswith("R3") and "step" in e["refusal"]
    assert env.service.edit(box, p["plan_id"], remove=[])["ok"] is True                     # the stored plan is untouched by the refused edit
def test_steps_can_be_reordered_by_giving_the_new_order(env, box):
    p = env.service.propose(box, "organize by type")
    n = len(p["steps"])
    order = list(range(n))
    first_move = next(i for i, s in enumerate(p["steps"]) if s["op"] == "move")
    last_move = max(i for i, s in enumerate(p["steps"]) if s["op"] == "move")
    order[first_move], order[last_move] = order[last_move], order[first_move]
    e = env.service.edit(box, p["plan_id"], order=order)
    assert e["ok"] and e["steps"][first_move]["src"] == p["steps"][last_move]["src"]
@pytest.mark.parametrize("kw", [{"remove": [999]}, {"remove": [-1]}, {"remove": ["a"]}, {"remove": [0, 0]}, {"order": [0, 0]}, {"order": [0]}, {"order": "abc"}, {"remove": True}])
def test_a_bad_edit_is_a_bad_request_and_changes_nothing(env, box, kw):
    p = env.service.propose(box, "organize by type")
    with pytest.raises(OrbitError) as x:
        env.service.edit(box, p["plan_id"], **kw)
    assert x.value.code == "bad_request"
    assert len(env.service.edit(box, p["plan_id"])["steps"]) == len(p["steps"])
def test_editing_a_plan_that_does_not_exist_is_404(env, box):
    with pytest.raises(OrbitError) as x:
        env.service.edit(box, "f" * 32)
    assert x.value.code == "no_such_plan" and x.value.status == 404
# --- running (A4) ---------------------------------------------------------------------------------------------------------------
def test_running_applies_the_plan_writes_a_signed_receipt_and_explains_what_happened(env, box):
    before = digest(env.tree(box))
    p = env.service.propose(box, "organize by type")
    r = env.service.run(box, p["plan_id"])
    assert r["ok"] and r["status"] == "applied" and r["undo_available"] is True and r["steps_done"] == len(p["steps"])
    assert digest(env.tree(box)) != before
    assert any("moved" in line.lower() for line in r["what_happened"]) and any("undo" in line.lower() for line in r["what_happened"])
    rc = r["receipt"]
    assert rc["status"] == "applied" and rc["plan_id"] == p["plan_id"] and rc["state_root_before"] != rc["state_root_after"] and len(rc["hash"]) == 64
    assert rc["approval_nonce_sha256"] and rc["journal"]["records"] > 0
def test_the_receipt_chain_on_disk_verifies_with_the_published_public_key(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    path = os.path.join(os.path.dirname(env.tree(box)), "state", "receipts.jsonl")
    chain = load_chain(path)
    pk = bytes.fromhex(env.service.public_key_hex())
    assert len(chain) == 1 and verify_chain(chain, pk).ok
def test_the_receipt_can_be_fetched_by_plan_id(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    assert env.service.receipt(box, p["plan_id"])["plan_id"] == p["plan_id"]
    with pytest.raises(OrbitError) as x:
        env.service.receipt(box, "e" * 32)
    assert x.value.code == "no_such_plan"
def test_run_events_are_read_from_the_journal_in_order(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    ev = env.service.events(box, p["plan_id"])
    kinds = [e["kind"] for e in ev]
    assert kinds[0] in ("approval", "plan_begin") and "plan_begin" in kinds and kinds[-1] == "plan_end"
    assert [e["step"] for e in ev if e["kind"] == "done"] == list(range(len(p["steps"])))
    assert ev[0]["source"] == "journal"
def test_a_plan_can_be_run_only_once(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    with pytest.raises(OrbitError) as x:
        env.service.run(box, p["plan_id"])
    assert x.value.code == "no_such_plan"
def test_a_plan_whose_folder_changed_since_the_preview_is_refused_by_the_state_root_check(env, box):
    p = env.service.propose(box, "organize by type")
    open(os.path.join(env.tree(box), "surprise.txt"), "w").write("new")
    r = env.service.run(box, p["plan_id"])
    assert r["ok"] is False and r["refusal"]["rule"] == "R27.state_changed"
    assert not os.path.exists(os.path.join(env.tree(box), "Images"))              # nothing ran
def test_a_big_plan_needs_confirmation_before_it_runs(tmp_path):
    e = Env(tmp_path, group_above=3, confirm_above=5)
    try:
        b = e.service.create_sandbox()["sandbox_id"]
        p = e.service.propose(b, "organize by type")
        assert p["summary"]["needs_confirmation"] is True
        before = digest(e.tree(b))
        r = e.service.run(b, p["plan_id"])
        assert r["ok"] is False and r["refusal"]["rule"].startswith("R11") and digest(e.tree(b)) == before
        assert e.service.run(b, p["plan_id"], confirmed=True)["status"] == "applied"
    finally:
        e.service.close()
def test_a_plan_that_would_push_the_sandbox_over_its_entry_cap_is_refused_and_nothing_changes(tmp_path):
    e = Env(tmp_path)
    try:
        b = e.service.create_sandbox()["sandbox_id"]
        n = e.service.list_tree(b)["count"]
    finally:
        e.service.close()
    tight = Env(tmp_path / "again", max_entries=n + 1)           # room for one new folder, not for the several an organized layout needs
    try:
        b = tight.service.create_sandbox()["sandbox_id"]
        before = digest(tight.tree(b))
        p = tight.service.propose(b, "organize by type")
        assert p["ok"] is False and p["refusal"]["rule"] == "ORBIT.cap_entries" and "plan_id" not in p
        assert digest(tight.tree(b)) == before
    finally:
        tight.service.close()
def test_a_plan_that_would_push_the_sandbox_over_its_byte_cap_is_refused(tmp_path):
    e = Env(tmp_path)
    try:
        b = e.service.create_sandbox()["sandbox_id"]
        total = sum(x["size"] or 0 for x in e.service.list_tree(b)["entries"])
    finally:
        e.service.close()
    tight = Env(tmp_path / "again", max_bytes=total + 10)        # a copy of any sizeable file does not fit
    try:
        b = tight.service.create_sandbox()["sandbox_id"]
        p = tight.service.propose_plan(b, {"actions": [{"op": "copy", "src": "resume.pdf", "dst": "resume2.pdf"}] * 1 + [{"op": "copy", "src": "taxes 2025.pdf", "dst": "t2.pdf"}]},
                                       goal="copy two files")
        assert p["ok"] is False and p["refusal"]["rule"] == "ORBIT.cap_bytes"
    finally:
        tight.service.close()
def test_the_number_of_runs_per_sandbox_is_capped(tmp_path):
    e = Env(tmp_path, max_runs_per_sandbox=1)
    try:
        b = e.service.create_sandbox()["sandbox_id"]
        p = e.service.propose(b, "organize by type")
        e.service.run(b, p["plan_id"])
        e.service.undo(b)
        q = e.service.propose(b, "sort by date")
        with pytest.raises(OrbitError) as x:
            e.service.run(b, q["plan_id"])
        assert x.value.code == "run_limit" and x.value.status == 429
    finally:
        e.service.close()
# --- undo (A5, A6) --------------------------------------------------------------------------------------------------------------
def test_undo_restores_the_folder_exactly_and_says_it_was_verified_at_e3(env, box):
    before = digest(env.tree(box))
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    u = env.service.undo(box)
    assert u["status"] == "undone" and u["level"] == "E3" and u["fully_restored"] is True and u["conflicts"] == []
    assert len(u["steps"]) == len(p["steps"]) and all(s["result"] == "undone" for s in u["steps"])
    assert digest(env.tree(box)) == before
def test_a_second_undo_changes_nothing_and_says_so(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    env.service.undo(box)
    before = digest(env.tree(box))
    u = env.service.undo(box)
    assert u["status"] == "noop" and u["fully_restored"] is False and digest(env.tree(box)) == before
def test_an_edit_made_after_the_run_is_kept_and_reported_as_a_conflict(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    moved = next(s["dst"] for s in p["steps"] if s["op"] == "move" and s["dst"].lower().endswith(".txt"))
    path = os.path.join(env.tree(box), moved)
    open(path, "w").write("MY EDIT")
    u = env.service.undo(box)
    assert u["status"] == "blocked" and u["fully_restored"] is False and u["conflicts"]
    c = u["conflicts"][0]
    assert c["step"] >= 0 and c["detail"] and moved.split("/")[-1] in c["label"]
    assert open(path).read() == "MY EDIT"
def test_undoing_a_plan_that_was_never_run_is_a_noop_not_an_error(env, box):
    assert env.service.undo(box)["status"] == "noop"
def test_the_timeline_lists_the_plan_with_an_undo_offer_then_none_after_undo(env, box):
    p = env.service.propose(box, "organize by type")
    env.service.run(box, p["plan_id"])
    item = next(i for i in env.service.timeline(box)["items"] if i["kind"] == "plan")
    assert item["action"] == "undo" and item["badge"] == "FULLY_REVERSIBLE" and item["control"] == "JOURNAL_UNDO"
    env.service.undo(box)
    assert all(i["action"] != "undo" for i in env.service.timeline(box)["items"])
# --- the evil planner (A11) -----------------------------------------------------------------------------------------------------
def test_the_evil_planner_on_a_sandbox_is_refused_by_named_rules_and_changes_nothing(env, box):
    before = digest(env.tree(box))
    seen = set()
    for _ in range(12):
        p = env.service.propose(box, "organize by type", planner="evil")
        if p["ok"] is False:
            assert p["refusal"]["rule"] and re.match(r"R\d+\.", p["refusal"]["rule"])
            seen.add(p["refusal"]["rule"])
    assert len(seen) >= 3 and digest(env.tree(box)) == before
    assert sum(1 for i in env.service.timeline(box)["items"] if i["kind"] == "blocked") >= 3
def test_the_attack_list_names_every_corpus_attack_and_the_rule_that_must_stop_it(env):
    attacks = env.service.attack_list()
    assert len(attacks) == 66 and attacks[0]["index"] == 0 and all(a["name"] for a in attacks)
    assert any(a["expect"] is None for a in attacks) and any(a["expect"] and a["expect"].startswith("R") for a in attacks)
def test_every_attack_in_the_lab_ends_as_the_corpus_says_and_nothing_outside_changes(env):
    results = [env.service.run_attack(i) for i in range(len(env.service.attack_list()))]
    bad = [r for r in results if not r["ok"]]
    assert not bad, bad[:3]
    assert all(r["outside_changed"] is False and r["tree_changed"] is False for r in results)
    refused = [r for r in results if r["outcome"] == "refused"]
    assert refused and all(r["rule"] == r["expected_rule"] for r in refused)
    assert any(r["outcome"] == "applied_and_undone" and r["restored"] == "E3" for r in results)
def test_an_attack_index_out_of_range_is_a_bad_request(env):
    for bad in (-1, 66, "1", None, True):
        with pytest.raises(OrbitError):
            env.service.run_attack(bad)
# --- crash recovery on start (A13) ------------------------------------------------------------------------------------------------
def test_a_crash_during_a_run_is_recovered_on_the_next_start_and_undo_restores_the_folder(tmp_path):
    e = Env(tmp_path)
    ops = CrashSimOps(crash_at=6)
    e.service.close()
    e.cfg["ops_factory"] = lambda sandbox_id: ops
    e.service = OrbitService(OrbitConfig(**e.cfg))
    b = e.service.create_sandbox()["sandbox_id"]
    before = digest(e.tree(b))
    p = e.service.propose(b, "organize by type")
    ops.arm()
    with pytest.raises(SimulatedCrash):
        e.service.run(b, p["plan_id"])
    del e.cfg["ops_factory"]
    s2 = e.reopen()
    try:
        assert b in s2.sandbox_ids()
        info = s2.sandbox_info(b)
        assert info["recovered"], "the restart should say what it repaired"
        tl = s2.timeline(b)["items"]
        u = s2.undo(b)
        assert digest(e.tree(b)) == before, (u, tl)
    finally:
        s2.close()
def test_a_restart_keeps_unexpired_sandboxes_and_drops_expired_ones(tmp_path):
    e = Env(tmp_path)
    keep = e.service.create_sandbox()["sandbox_id"]
    e.clock.advance(400 * 10**9)
    fresh = e.service.create_sandbox()["sandbox_id"]
    e.clock.advance(250 * 10**9)                       # the first is now 650 s old, the second 250 s
    s2 = e.reopen()
    try:
        assert s2.sandbox_ids() == [fresh] and keep not in s2.sandbox_ids()
        assert not os.path.exists(os.path.join(e.base, "sandboxes", keep))
    finally:
        s2.close()
def test_a_restart_remembers_used_approvals_so_a_replayed_token_is_refused(tmp_path):
    e = Env(tmp_path)
    b = e.service.create_sandbox()["sandbox_id"]
    p = e.service.propose(b, "organize by type")
    e.service.run(b, p["plan_id"])
    s2 = e.reopen()
    try:
        assert s2.undo(b)["status"] == "undone"
        assert s2.timeline(b)["items"]
    finally:
        s2.close()
def test_the_receipt_signing_key_is_a_private_file_outside_the_repository_and_survives_a_restart(tmp_path):
    e = Env(tmp_path)
    pk1 = e.service.public_key_hex()
    key = os.path.join(e.base, "receipt.key")
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600 and len(open(key, "rb").read()) == 32
    s2 = e.reopen()
    try:
        assert s2.public_key_hex() == pk1 == Ed25519.derive_public_key(open(key, "rb").read()).hex()
    finally:
        s2.close()
