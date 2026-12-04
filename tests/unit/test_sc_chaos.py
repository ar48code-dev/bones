"""Second Chance's chaos check (P-2): one trial is one random payment life (proposals, approvals, cancels, captures, refunds, provider failures and time passing)
run against the real service on the simulated provider, with the invariants of the property test: at most one capture, never above the authorization, never
after a void or expiry, the journal and the provider never disagree once settled, the journal chain and the receipts verify. A trial depends only on
(seed, index), so a failure replays alone. It never raises: a violation or an unexpected error comes back as a failed Trial."""
import pytest
from apps.second_chance import chaos
from apps.second_chance.chaos import KINDS, payments_trial
from bones.chaos import chaos_events, replay
def test_a_trial_passes_for_many_seeds_and_reports_what_it_did():
    for index in range(25):
        t = payments_trial("payments", "any", index, 20261127)
        assert t.status == "pass" and t.key == f"20261127:payments:any:{index}", t
        assert t.stats["ops"] >= 1
def test_a_trial_is_deterministic_for_its_key():
    a, b = payments_trial("payments", "any", 3, 99), payments_trial("payments", "any", 3, 99)
    assert (a.key, a.status, a.message, a.stats) == (b.key, b.status, b.message, b.stats)
    assert payments_trial("payments", "any", 4, 99).stats != a.stats or payments_trial("payments", "any", 5, 99).stats != a.stats
def test_the_lives_really_use_captures_failures_and_time():
    seen = {"captured": 0, "cancelled": 0, "refunded": 0, "unconfirmed_seen": 0, "expired": 0, "refused": 0}
    for index in range(60):
        t = payments_trial("payments", "any", index, 1)
        assert t.status == "pass", t
        for k in seen:
            seen[k] += t.stats.get(k, 0)
    assert all(v > 0 for v in seen.values()), seen
def test_a_violation_is_a_failed_trial_with_a_message_and_not_an_exception(monkeypatch):
    from apps.second_chance import service
    monkeypatch.setattr(service.SecondChanceService, "parity", lambda self, wid: {"ok": False, "checked": 1, "mismatches": [{"ref": "SIM-000001", "journal": "authorized", "provider": "voided"}], "unreconciled": []})
    t = payments_trial("payments", "any", 0, 5)
    assert t.status == "fail" and "disagree" in t.message.lower() and t.key == "5:payments:any:0"
def test_an_unexpected_error_inside_a_life_is_a_failed_trial(monkeypatch):
    from apps.second_chance import service
    monkeypatch.setattr(service.SecondChanceService, "create_wallet", lambda self: (_ for _ in ()).throw(RuntimeError("boom /home/x")))
    t = payments_trial("payments", "any", 0, 5)
    assert t.status == "fail" and "RuntimeError" in t.message and "/home" not in t.message
def test_the_commit_check_of_the_runtime_is_also_offered():
    assert KINDS == ("commit", "payments")
    t = chaos.run("commit", "any", 0, 11)
    assert t.status == "pass" and t.key == "11:commit:any:0"
def test_the_trials_leave_no_folder_behind(tmp_path, monkeypatch):
    import tempfile, os
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    for i in range(5):
        payments_trial("payments", "any", i, 3)
    assert os.listdir(tmp_path) == []
def test_the_generic_runner_and_replay_work_with_it():
    events = list(chaos_events(trials=3, seed=8, kinds=KINDS, modes_for=lambda k: ("any",), time_cap_seconds=30, run=chaos.run, allowed_kinds=KINDS))
    assert events[-1]["completed"] == 6 and events[-1]["ok"] is True and events[-1]["complete"] is True
    out = replay("8:payments:any:2", run=chaos.run, allowed_kinds=KINDS, modes=("any",))
    assert out["status"] == "pass" and out["key"] == "8:payments:any:2"
