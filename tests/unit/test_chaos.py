"""P-2, P-6, P-7 (proof playground): the bounded chaos runner behind the 'break it yourself' panel of both apps. `bones.chaos.chaos_events` runs a limited number
of random trials of a limited set of checks, stops at a time cap, and yields plain events (start, one per trial with live counters, end). A failing trial is
ALWAYS reported with its key (so it can be replayed alone) and is never retried or hidden; a trial that was not run because of the cap is counted as not run.
`replay` runs exactly one trial from its key. The clock and the trial function are injected, so these tests need no disk and no waiting."""
import pytest
from bones import chaos
from bones.chaos import ChaosError, Trial, chaos_events, replay
class Clock:
    def __init__(self):
        self.t = 0.0
    def __call__(self):
        return self.t
def trial_fn(log, fail=(), skip=(), step=0.0, clock=None):
    def run(kind, mode, index, seed):
        log.append((kind, mode, index, seed))
        if clock:
            clock.t += step
        key = f"{seed}:{kind}:{mode}:{index}"
        if key in fail:
            return Trial(key, "fail", f"{kind} broke at {index}")
        if key in skip:
            return Trial(key, "skip", "nothing to do")
        return Trial(key, "pass", "")
    return run
def run_all(**kw):
    kw.setdefault("kinds", ("clean", "crash"))
    kw.setdefault("modes_for", lambda kind: ("fdwalk", "kernel"))
    kw.setdefault("seed", 7)
    kw.setdefault("trials", 3)
    kw.setdefault("time_cap_seconds", 20)
    kw.setdefault("allowed_kinds", ("clean", "crash", "conflict"))
    log = kw.pop("log", [])
    kw.setdefault("run", trial_fn(log))
    return list(chaos_events(**kw)), log
def test_the_events_are_start_then_one_per_trial_then_end_in_a_fixed_order():
    events, log = run_all()
    assert events[0]["event"] == "start" and events[-1]["event"] == "end" and [e["event"] for e in events[1:-1]] == ["trial"] * 12
    assert events[0]["total"] == 12 and events[0]["seed"] == 7 and events[0]["kinds"] == ["clean", "crash"] and events[0]["trials_per_check"] == 3
    assert log[:4] == [("clean", "fdwalk", 0, 7), ("clean", "kernel", 0, 7), ("crash", "fdwalk", 0, 7), ("crash", "kernel", 0, 7)] and log[4][2] == 1
def test_live_counters_are_per_check_and_add_up():
    events, _ = run_all(run=trial_fn([], skip={"7:clean:fdwalk:1"}, fail={"7:crash:kernel:2"}))
    last = events[-2]
    assert last["done"] == 12 and last["counters"]["clean"] == {"passed": 5, "failed": 0, "skipped": 1} and last["counters"]["crash"] == {"passed": 5, "failed": 1, "skipped": 0}
    end = events[-1]
    assert end["completed"] == 12 and end["passed"] == 10 and end["failed"] == 1 and end["skipped"] == 1 and end["ok"] is False and end["stopped"] == "finished"
def test_a_failure_is_reported_with_its_key_and_a_replay_hint_and_never_retried():
    log = []
    events, _ = run_all(run=trial_fn(log, fail={"7:clean:kernel:1"}), log=log)
    bad = [e for e in events if e["event"] == "trial" and e["status"] == "fail"]
    assert len(bad) == 1 and bad[0]["key"] == "7:clean:kernel:1" and bad[0]["message"] == "clean broke at 1"
    end = events[-1]
    assert end["failures"] == [{"key": "7:clean:kernel:1", "message": "clean broke at 1", "replay": "7:clean:kernel:1"}] and end["failures_total"] == 1
    assert log.count(("clean", "kernel", 1, 7)) == 1                                  # run once, not again
def test_every_failure_is_counted_even_when_only_the_first_few_are_listed():
    fails = {f"7:clean:fdwalk:{i}" for i in range(60)}
    events, _ = run_all(trials=60, kinds=("clean",), modes_for=lambda k: ("fdwalk",), run=trial_fn([], fail=fails))
    end = events[-1]
    assert end["failures_total"] == 60 and len(end["failures"]) == chaos.MAX_LISTED_FAILURES and end["failed"] == 60 and end["ok"] is False
def test_the_time_cap_stops_the_run_and_says_how_much_was_not_run():
    clock, log = Clock(), []
    events, _ = run_all(trials=50, run=trial_fn(log, step=1.0, clock=clock), clock=clock, time_cap_seconds=10)
    end = events[-1]
    assert end["stopped"] == "time_cap" and end["completed"] == len(log) and 0 < end["completed"] < end["total"] and end["not_run"] == end["total"] - end["completed"]
    assert end["ok"] is True and "time cap" in end["note"].lower() and "not run" in end["note"].lower()
def test_a_run_that_was_cut_short_is_never_called_complete_even_if_nothing_failed():
    clock = Clock()
    events, _ = run_all(trials=50, run=trial_fn([], step=1.0, clock=clock), clock=clock, time_cap_seconds=5)
    assert events[-1]["complete"] is False and run_all()[0][-1]["complete"] is True
def test_a_trial_function_that_raises_is_a_reported_failure_not_a_crash():
    def boom(kind, mode, index, seed):
        if index == 1:
            raise RuntimeError("secret /home/x detail")
        return Trial(f"{seed}:{kind}:{mode}:{index}", "pass", "")
    events, _ = run_all(run=boom, kinds=("clean",), modes_for=lambda k: ("fdwalk",))
    end = events[-1]
    assert end["failed"] == 1 and "RuntimeError" in end["failures"][0]["message"] and "/home" not in end["failures"][0]["message"] and end["completed"] == 3
@pytest.mark.parametrize("kw", [
    {"trials": 0}, {"trials": -1}, {"trials": chaos.MAX_TRIALS + 1}, {"trials": 1.5}, {"trials": True}, {"trials": "5"},
    {"seed": -1}, {"seed": 2**63}, {"seed": "1"}, {"seed": True}, {"seed": 1.5},
    {"kinds": ()}, {"kinds": ("nope",)}, {"kinds": ("clean", "clean")}, {"kinds": "clean"}, {"kinds": (1,)},
    {"time_cap_seconds": 0}, {"time_cap_seconds": chaos.MAX_TIME_CAP + 1}, {"time_cap_seconds": "5"},
])
def test_bad_limits_are_refused_before_anything_runs(kw):
    log = []
    with pytest.raises(ChaosError):
        run_all(log=log, **kw)
    assert log == []
def test_the_total_number_of_trials_is_capped_not_only_the_count_per_check():
    with pytest.raises(ChaosError):
        run_all(trials=chaos.MAX_TRIALS, kinds=("clean", "crash", "conflict"), modes_for=lambda k: ("a", "b", "c", "d"))
def test_replay_runs_one_trial_from_its_key_and_returns_the_same_shape():
    log = []
    out = replay("7:crash:kernel:5", run=trial_fn(log, fail={"7:crash:kernel:5"}), allowed_kinds=("clean", "crash"), modes=("fdwalk", "kernel", "any"))
    assert out == {"key": "7:crash:kernel:5", "status": "fail", "message": "crash broke at 5", "replay": "7:crash:kernel:5"} and log == [("crash", "kernel", 5, 7)]
@pytest.mark.parametrize("key", ["", "1:2:3", "a:clean:fdwalk:1", "1:nope:fdwalk:1", "1:clean:nope:1", "1:clean:fdwalk:-1", "1:clean:fdwalk:x", "-1:clean:fdwalk:1", "1:clean:fdwalk:1:2", None, 5, "1:clean:fdwalk:" + "9" * 40, "1:clean:fdwalk:" + str(chaos.MAX_INDEX + 1)])
def test_a_bad_replay_key_is_refused_and_nothing_runs(key):
    log = []
    with pytest.raises(ChaosError):
        replay(key, run=trial_fn(log), allowed_kinds=("clean",), modes=("fdwalk", "any"))
    assert log == []
def test_the_default_clock_and_the_real_harness_work_together_for_a_small_run():
    from bones.fuzz import run_trial, KINDS
    events = list(chaos_events(trials=1, seed=3, kinds=("clean", "tamper", "commit"), modes_for=lambda k: ("any",) if k == "commit" else ("fdwalk",), time_cap_seconds=60,
                               run=lambda k, m, i, s: run_trial(k, m, i, s), allowed_kinds=KINDS))
    end = events[-1]
    assert end["completed"] == 3 and end["failed"] == 0 and end["ok"] is True and end["complete"] is True
def test_a_slow_trial_function_is_the_callers_to_bound_but_the_cap_is_checked_between_trials():
    import time
    def slow(kind, mode, index, seed):
        time.sleep(0.05)
        return Trial(f"{seed}:{kind}:{mode}:{index}", "pass", "")
    start = time.monotonic()
    events, _ = run_all(trials=200, run=slow, time_cap_seconds=1)
    assert time.monotonic() - start < 3 and events[-1]["stopped"] == "time_cap"
# --- what happened inside the trials (P-4): the numeric stats of every trial, added up per check --------------------------------------------------------------------
def stats_fn(by_kind):
    def run(kind, mode, index, seed):
        return Trial(f"{seed}:{kind}:{mode}:{index}", "pass", "", dict(by_kind[kind]))
    return run
def test_the_stats_of_every_trial_are_added_up_per_check_in_the_events_and_the_end():
    events, _ = run_all(kinds=("clean", "crash"), trials=4, modes_for=lambda k: ("fdwalk",), run=stats_fn({"clean": {"applied": 1, "lvl_E3": 1}, "crash": {"crashed": 1, "recovered_to_e3": 1, "no_crash": 0}}))
    assert events[-1]["details"] == {"clean": {"applied": 4, "lvl_E3": 4}, "crash": {"crashed": 4, "recovered_to_e3": 4, "no_crash": 0}}
    assert events[1]["details"]["clean"] == {"applied": 1, "lvl_E3": 1} and events[-2]["details"] == events[-1]["details"]
def test_only_whole_number_stats_are_added_and_a_hostile_stat_cannot_break_the_event():
    events, _ = run_all(kinds=("clean",), trials=2, modes_for=lambda k: ("fdwalk",), run=stats_fn({"clean": {"ok": 1, "text": "x", "flag": True, "big": 10**30, "neg": -1.5, "n" * 100: 1}}))
    d = events[-1]["details"]["clean"]
    assert d["ok"] == 2 and "text" not in d and "flag" not in d and "big" not in d and "neg" not in d and "n" * 100 not in d
def test_a_check_with_no_stats_has_empty_details():
    events, _ = run_all(kinds=("clean",), trials=1, modes_for=lambda k: ("fdwalk",))
    assert events[-1]["details"] == {"clean": {}}
def test_the_real_harness_reports_recovery_and_preserved_edits():
    from bones.fuzz import run_trial, KINDS
    events = list(chaos_events(trials=6, seed=20261127, kinds=("crash", "conflict"), modes_for=lambda k: ("fdwalk",), time_cap_seconds=60, run=lambda k, m, i, s: run_trial(k, m, i, s), allowed_kinds=KINDS))
    d = events[-1]["details"]
    assert d["crash"]["recovered_to_e3"] == 6 and d["crash"]["crashed"] + d["crash"]["no_crash"] == 6 and d["conflict"]["edit_preserved"] == d["conflict"]["applicable"] == d["conflict"]["blocked"]
