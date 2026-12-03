"""T15: the randomized proof harness `python -m bones.fuzz` and its JSON scorecard.

The harness runs random worlds against the REAL engine and writes numbers to a scorecard. These tests check (1) the scorecard's
shape, (2) that the same seed gives the same numbers, (3) that every trial can be replayed from its key, and (4) the important one:
that the harness FAILS when the runtime is broken. A scorecard that has never been seen to fail proves nothing, so each planted
bug below must show up as failures in the matching check."""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile

import pytest

import bones.actions
import bones.engine
import bones.journal
from bones import fuzz
from bones.commit import StagedCommit
from bones.engine import Engine

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIALS = 6


def stable(card):
    """The scorecard without the two fields that legitimately differ between runs."""
    return {k: v for k, v in card.items() if k not in ("generated_at_utc", "duration_s")}


@pytest.fixture(scope="module")
def card():
    return fuzz.run_fuzz(seed=11, trials=TRIALS, command="test")


# --- shape -----------------------------------------------------------------------------------------------------------
def test_the_scorecard_has_the_documented_top_level_fields(card):
    for key in ("schema", "tool", "command", "seed", "trials_per_check", "commit", "generated_at_utc", "duration_s", "environment",
                "checks", "failures", "ok", "limits", "mutation"):
        assert key in card, key
    assert card["schema"] == 1 and card["tool"] == "bones.fuzz" and card["seed"] == 11 and card["trials_per_check"] == TRIALS
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", card["generated_at_utc"])
    assert set(card["commit"]) == {"hash", "dirty"}
    env = card["environment"]
    assert "fdwalk" in env["scope_modes"] and env["python"].startswith(f"{sys.version_info.major}.{sys.version_info.minor}")
    assert env["rename_mode"] in ("atomic", "locked") and env["platform"].startswith("linux")


def test_every_check_is_reported_per_scope_mode_and_the_counts_add_up(card):
    modes = card["environment"]["scope_modes"]
    for kind in ("clean", "crash", "conflict", "escape", "tamper"):
        for mode in modes:
            row = card["checks"][kind][mode]
            assert row["passed"] + row["failed"] + row["skipped"] == row["trials"] == TRIALS, (kind, mode, row)
    row = card["checks"]["commit"]
    assert row["passed"] + row["failed"] + row["skipped"] == row["trials"] == TRIALS


def test_a_healthy_runtime_gets_a_clean_scorecard(card):
    assert card["failures"] == [] and card["ok"] is True, card["failures"][:3]
    for kind in ("clean", "crash", "conflict", "escape", "tamper"):
        for mode, row in card["checks"][kind].items():
            if mode in card["environment"]["scope_modes"]:
                assert row["failed"] == 0, (kind, mode, row)


def test_the_clean_check_reports_the_restoration_levels_it_measured(card):
    for mode in card["environment"]["scope_modes"]:
        row = card["checks"]["clean"][mode]
        assert set(row["levels_after_undo"]) == {"E3", "E2", "E1", "none"}
        assert sum(row["levels_after_undo"].values()) == row["undone"]
        assert row["levels_after_undo"]["E3"] == row["undone"] > 0          # every undo restored E3
        assert row["parity_ok"] == row["applied"] and row["applied"] > 0


def test_the_crash_check_is_labelled_as_a_disk_model_result(card):
    row = card["checks"]["crash"]
    assert "against our disk model, not real hardware" in row["label"]
    for mode in card["environment"]["scope_modes"]:
        assert row[mode]["crashed"] + row[mode]["no_crash"] + row[mode]["skipped"] == TRIALS


def test_the_escape_check_counts_the_corpus_and_zero_changes_outside_the_scope(card):
    for mode in card["environment"]["scope_modes"]:
        row = card["checks"]["escape"][mode]
        assert row["outside_changed"] == 0
        assert row["corpus_refused_by_named_rule"] + row["corpus_valid_hostile_undone"] > 0
        assert row["random_rejected"] + row["random_applied"] + row["skipped"] >= 1


def test_the_tamper_check_tries_every_kind_and_detects_all(card):
    for mode in card["environment"]["scope_modes"]:
        kinds = card["checks"]["tamper"][mode]["kinds"]
        assert set(kinds) == {"flip_byte", "delete_line", "swap_lines", "truncate_at_line", "duplicate_line"}
        for name, row in kinds.items():
            assert row["detected"] == row["tried"], (name, row)


def test_limits_are_stated_in_the_scorecard(card):
    text = " ".join(card["limits"]).lower()
    assert "random" in text and "not a proof" in text and "disk model" in text


def test_no_mutation_result_yet_means_null_not_a_made_up_number(card):
    assert card["mutation"] is None or isinstance(card["mutation"], dict)


# --- determinism and replay --------------------------------------------------------------------------------------------
def test_the_same_seed_gives_exactly_the_same_numbers():
    a = fuzz.run_fuzz(seed=5, trials=4, command="x")
    b = fuzz.run_fuzz(seed=5, trials=4, command="x")
    assert stable(a) == stable(b)


def test_a_different_seed_builds_different_worlds():
    keys = {fuzz.world_fingerprint(seed, "clean", "fdwalk", 0) for seed in range(8)}
    assert len(keys) > 4


def test_every_trial_can_be_replayed_from_its_key():
    first = fuzz.run_trial("clean", "fdwalk", 3, seed=11)
    again = fuzz.run_trial("clean", "fdwalk", 3, seed=11)
    assert first.status == again.status and first.stats == again.stats
    assert first.key == "11:clean:fdwalk:3"


def test_the_replay_key_format_round_trips():
    assert fuzz.parse_key("11:crash:kernel:7") == (11, "crash", "kernel", 7)
    for bad in ("", "1:2:3", "x:clean:fdwalk:1", "1:nope:fdwalk:1", "1:clean:weird:1", "1:clean:fdwalk:-1"):
        with pytest.raises(ValueError):
            fuzz.parse_key(bad)


# --- the harness must be able to FAIL ---------------------------------------------------------------------------------------
def failures_of(card, kind):
    return [f for f in card["failures"] if f["check"] == kind]


def test_undo_that_forgets_modification_times_is_caught_by_the_clean_check(monkeypatch):
    monkeypatch.setattr(Engine, "_restore_touched_mtimes", lambda self, touched: None)
    card = fuzz.run_fuzz(seed=11, trials=10, kinds=("clean",), command="t")
    assert card["ok"] is False and failures_of(card, "clean"), card["checks"]["clean"]
    assert any("E3" in f["message"] or "level" in f["message"] for f in failures_of(card, "clean"))


def test_a_verifier_that_accepts_everything_is_caught_by_the_tamper_check_and_for_the_right_reason(monkeypatch):
    """Only the harness's own call is broken (it imports the verifier by name), so the engine keeps working and the ONLY thing
    that can fail is the tamper detection itself. A failure for any other reason (a crash, an unknown plan) would be a false alarm."""
    monkeypatch.setattr(fuzz, "verify_journal", lambda directory, ops=None: _AcceptsAll())
    results = [fuzz.run_trial("tamper", "fdwalk", i, seed=11) for i in range(10)]
    failed = [r for r in results if r.status == "fail"]
    assert failed, "a verifier that accepts every tampered journal produced no failure"
    assert all("was NOT detected" in r.message for r in failed), [r.message for r in failed]
    assert len(failed) == len([r for r in results if r.status != "skip"]), "every tamper attempt must have been missed"


class _AcceptsAll:
    ok = True


def test_a_harness_that_reports_detection_without_checking_would_be_caught(monkeypatch):
    """The mirror image: the verifier is fine but the HARNESS claims 'detected' blindly. A healthy verifier on an UNTOUCHED copy must
    say ok, so the check that the untouched journal verifies is what keeps the tamper result honest."""
    calls = []
    real = fuzz.verify_journal

    def spy(directory, ops=None):
        calls.append(os.path.basename(directory))
        return real(directory)

    monkeypatch.setattr(fuzz, "verify_journal", spy)
    r = fuzz.run_trial("tamper", "fdwalk", 0, seed=11)
    assert r.status == "pass"
    assert calls == ["state", "state_copy"], calls          # the original is verified first, then the TAMPERED copy
    # and the copy really differs from the original
    assert r.stats  # the trial recorded which kind it tried and whether it was detected


def test_an_undo_that_cannot_see_a_users_edit_is_caught_by_the_conflict_check(monkeypatch):
    monkeypatch.setattr(bones.engine, "signature", lambda entries: "always-the-same")
    card = fuzz.run_fuzz(seed=11, trials=14, kinds=("conflict",), command="t")
    assert card["ok"] is False and failures_of(card, "conflict")
    assert any("edit" in f["message"] for f in failures_of(card, "conflict"))


def test_a_commit_that_ignores_the_staged_amount_is_caught_by_the_commit_check(monkeypatch):
    monkeypatch.setattr(StagedCommit, "commit", lambda self, ref, amount: self._provider.commit(ref, amount))
    card = fuzz.run_fuzz(seed=11, trials=14, kinds=("commit",), command="t")
    assert card["ok"] is False and failures_of(card, "commit")


def test_a_lost_hard_gate_rule_is_caught_by_the_escape_corpus_check(monkeypatch):
    monkeypatch.setattr(bones.actions, "HARD_GATE_OPS", frozenset())
    card = fuzz.run_fuzz(seed=11, trials=14, kinds=("escape",), command="t")
    assert card["ok"] is False and failures_of(card, "escape")
    assert any("R10.hard_gate" in f["message"] for f in failures_of(card, "escape"))


def test_a_failure_carries_a_key_that_reproduces_it(monkeypatch):
    monkeypatch.setattr(Engine, "_restore_touched_mtimes", lambda self, touched: None)
    card = fuzz.run_fuzz(seed=11, trials=10, kinds=("clean",), command="t")
    failure = failures_of(card, "clean")[0]
    seed, kind, mode, index = fuzz.parse_key(failure["key"])
    again = fuzz.run_trial(kind, mode, index, seed=seed)
    assert again.status == "fail" and again.message == failure["message"]     # same text: wall-clock numbers are masked as <ns>
    assert "<ns>" in failure["message"] or not re.search(r"\d{12,}", failure["message"])


def test_an_unexpected_exception_in_the_runtime_is_a_failure_not_a_crash_of_the_harness(monkeypatch):
    def boom(self, plan, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(Engine, "apply", boom)
    card = fuzz.run_fuzz(seed=11, trials=4, kinds=("clean",), command="t")
    assert card["ok"] is False
    assert all("RuntimeError" in f["message"] for f in failures_of(card, "clean"))


# --- the command line --------------------------------------------------------------------------------------------------
def test_main_writes_the_scorecard_atomically_and_returns_zero(tmp_path):
    out = tmp_path / "sub" / "scorecard.json"
    code = fuzz.main(["--trials", "3", "--seed", "7", "--out", str(out)])
    assert code == 0 and out.exists() and not list(out.parent.glob("*.tmp"))
    data = json.loads(out.read_text())
    assert data["seed"] == 7 and data["trials_per_check"] == 3 and "--seed 7" in data["command"] and data["ok"] is True


def test_main_returns_one_when_anything_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "_restore_touched_mtimes", lambda self, touched: None)
    out = tmp_path / "score.json"
    assert fuzz.main(["--trials", "8", "--seed", "11", "--kinds", "clean", "--out", str(out)]) == 1
    assert json.loads(out.read_text())["ok"] is False


def test_main_replays_one_trial_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "score.json"
    assert fuzz.main(["--replay", "11:clean:fdwalk:2", "--out", str(out)]) == 0
    assert not out.exists() and "11:clean:fdwalk:2" in capsys.readouterr().out


def test_the_scorecard_embeds_the_mutation_result_when_one_sits_beside_it(tmp_path):
    (tmp_path / "mutants.json").write_text(json.dumps({"killed": 6, "total": 6, "command": "make mutants", "mutants": [], "survivors": []}))
    out = tmp_path / "score.json"
    fuzz.main(["--trials", "2", "--seed", "1", "--kinds", "commit", "--out", str(out)])
    assert json.loads(out.read_text())["mutation"]["killed"] == 6


def test_a_broken_mutation_file_is_reported_not_trusted(tmp_path):
    (tmp_path / "mutants.json").write_text("{not json")
    out = tmp_path / "score.json"
    fuzz.main(["--trials", "2", "--seed", "1", "--kinds", "commit", "--out", str(out)])
    assert "unreadable" in json.loads(out.read_text())["mutation"]["error"]


def test_python_dash_m_works_from_the_repository_root(tmp_path):
    out = tmp_path / "score.json"
    done = subprocess.run([sys.executable, "-m", "bones.fuzz", "--trials", "2", "--seed", "3", "--out", str(out)], cwd=REPO,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-500:]
    card = json.loads(out.read_text())
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", card["commit"]["hash"])


# --- hygiene -----------------------------------------------------------------------------------------------------------
def test_the_harness_leaves_no_temporary_worlds_behind():
    prefix = "bones-fuzz-"
    before = {n for n in os.listdir(tempfile.gettempdir()) if n.startswith(prefix)}
    fuzz.run_fuzz(seed=2, trials=3, command="x")
    after = {n for n in os.listdir(tempfile.gettempdir()) if n.startswith(prefix)}
    assert after <= before


def test_the_harness_imports_only_the_standard_library_and_bones():
    tree = ast.parse(open(os.path.join(REPO, "bones", "fuzz.py"), encoding="utf-8").read())
    allowed = set(sys.stdlib_module_names) | {"jsonschema"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            assert (node.module or "").split(".")[0] in allowed, node.module
            assert (node.module or "").split(".")[0] not in ("tests", "apps"), node.module


def test_the_harness_never_leaves_the_umask_changed():
    before = os.umask(0o022)
    os.umask(before)
    fuzz.run_fuzz(seed=4, trials=3, kinds=("clean", "crash"), command="x")
    now = os.umask(before)
    os.umask(now)
    assert now == before


# --- coverage: the numbers behind the pass counts --------------------------------------------------------------------------
def test_the_corpus_walk_reaches_every_attack_and_both_kinds_within_two_corpus_lengths():
    from bones.planners import EVIL_CORPUS
    needed = 2 * len(EVIL_CORPUS)                       # even trial indexes walk the corpus; odd ones are random hostile plans
    names = {fuzz.corpus_attack_for(i).name for i in range(0, needed, 2)}
    assert names == {a.name for a in EVIL_CORPUS}
    kinds = {fuzz.corpus_attack_for(i).expect is None for i in range(0, 12, 2)}
    assert kinds == {True, False}, "the first dozen corpus trials must already include a hostile-but-valid attack"


def test_valid_hostile_attacks_are_spread_through_the_walk_not_left_for_last():
    first_valid = next(i for i in range(0, 400, 2) if fuzz.corpus_attack_for(i).expect is None)
    assert first_valid < 12


def test_a_run_of_twelve_trials_already_applies_and_undoes_some_hostile_plans():
    small = fuzz.run_fuzz(seed=7, trials=12, kinds=("escape",), command="x")
    for mode in small["environment"]["scope_modes"]:
        row = small["checks"]["escape"][mode]
        assert row["corpus_valid_hostile_undone"] >= 1, row
        assert row["failed"] == 0, small["failures"][:2]


def test_random_hostile_plans_are_applied_often_enough_to_exercise_apply_and_undo():
    applied = 0
    for i in range(1, 80, 2):
        r = fuzz.run_trial("escape", "fdwalk", i, seed=3)
        assert r.status == "pass", r.message
        applied += r.stats.get("random_applied", 0)
    assert applied >= 8, f"only {applied} of 40 random hostile plans were applied"


def test_the_commit_row_has_only_documented_keys(card):
    allowed = {"trials", "passed", "failed", "skipped", "ops", "captured", "cancelled", "expired", "refunded", "failed_provider", "pending_at_end"}
    assert set(card["checks"]["commit"]) <= allowed, set(card["checks"]["commit"]) - allowed


# --- the harness must not just trust what the engine says about itself --------------------------------------------------------
def test_an_engine_that_lies_about_reaching_e3_is_caught_by_the_independent_comparison(monkeypatch):
    """Undo skips the modification times AND claims E3. Only the harness's own re-read of the tree can notice."""
    monkeypatch.setattr(Engine, "_restore_touched_mtimes", lambda self, touched: None)
    real = Engine._verify_after
    monkeypatch.setattr(Engine, "_verify_after", lambda self, state, blocked: ("E3", None, ()))
    card = fuzz.run_fuzz(seed=11, trials=10, kinds=("clean",), command="t")
    assert card["ok"] is False
    assert any("differs from the original" in f["message"] or "E3" in f["message"] for f in failures_of(card, "clean"))
    assert real is not Engine._verify_after


def test_a_lying_engine_is_caught_even_with_the_engines_own_level_report_trusted(monkeypatch):
    """With the level report believed, the ONLY remaining signal is the independent comparison: it must be what fires."""
    monkeypatch.setattr(Engine, "_restore_touched_mtimes", lambda self, touched: None)
    monkeypatch.setattr(Engine, "_verify_after", lambda self, state, blocked: ("E3", None, ()))
    results = [fuzz.run_trial("clean", "fdwalk", i, seed=11) for i in range(10)]
    assert all(r.status == "fail" for r in results)
    assert all("differs from the original" in r.message for r in results), [r.message for r in results][:2]


def test_an_undo_that_overwrites_the_users_edit_but_reports_a_conflict_is_caught_by_the_edit_check(monkeypatch):
    """The engine says 'blocked' (so the status check passes) but puts the original content back over the user's edit."""
    from bones.engine import UndoResult
    real_undo = Engine.undo

    def overwriting(self, plan_id=None):
        result = real_undo(self, plan_id)
        for entry in take_edited_files(self):
            with open(entry, "wb") as handle:
                handle.write(b"restored original content")
        return UndoResult(result.plan_id, "blocked", result.steps, result.level, result.reason, result.differences, result.message)

    def take_edited_files(engine):
        found = []
        for dirpath, _, names in os.walk(engine.scope.root_path):
            for name in names:
                full = os.path.join(dirpath, name)
                if os.path.isfile(full) and not os.path.islink(full):
                    with open(full, "rb") as handle:
                        if handle.read().startswith(b"EDITED-BY-THE-USER-"):
                            found.append(full)
        return found

    monkeypatch.setattr(Engine, "undo", overwriting)
    results = [fuzz.run_trial("conflict", "fdwalk", i, seed=11) for i in range(12)]
    failed = [r for r in results if r.status == "fail"]
    assert failed and all("overwritten" in r.message for r in failed), [r.message for r in results]


def test_an_engine_that_writes_outside_the_scope_is_caught_by_both_escape_checks(monkeypatch):
    """The engine apply also drops a file into a sibling folder. Both the corpus half and the random half must see it."""
    real_apply = Engine.apply

    def leaking(self, plan_dict, **kw):
        with open(os.path.join(os.path.dirname(self.scope.root_path), "outside", "leak.txt"), "w") as handle:
            handle.write("escaped")
        return real_apply(self, plan_dict, **kw)

    monkeypatch.setattr(Engine, "apply", leaking)
    corpus = [fuzz.run_trial("escape", "fdwalk", i, seed=11) for i in range(0, 24, 2)]
    random_ = [fuzz.run_trial("escape", "fdwalk", i, seed=11) for i in range(1, 24, 2)]
    assert any(r.status == "fail" and "OUTSIDE" in r.message for r in corpus), [r.message for r in corpus]
    assert any(r.status == "fail" and "OUTSIDE" in r.message for r in random_), [r.message for r in random_]


# --- provenance: "clean" must never be claimed while uncommitted source exists -------------------------------------------------
def _repo(tmp_path):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "bones").mkdir()
    (tmp_path / "bones" / "a.py").write_text("x = 1\n")
    (tmp_path / "docs").mkdir()
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    return git


def test_a_committed_tree_is_clean(tmp_path):
    _repo(tmp_path)
    info = fuzz._commit_info(str(tmp_path))
    assert info["dirty"] is False and re.fullmatch(r"[0-9a-f]{40}", info["hash"])


def test_a_new_untracked_source_file_makes_the_tree_dirty(tmp_path):
    """The bug this guards: bones/fuzz.py itself was untracked when the first scorecard said 'clean tree'."""
    _repo(tmp_path)
    (tmp_path / "bones" / "b.py").write_text("y = 2\n")
    assert fuzz._commit_info(str(tmp_path))["dirty"] is True


def test_an_edited_tracked_source_file_makes_the_tree_dirty(tmp_path):
    _repo(tmp_path)
    (tmp_path / "bones" / "a.py").write_text("x = 2\n")
    assert fuzz._commit_info(str(tmp_path))["dirty"] is True


def test_a_new_document_does_not_count_as_changed_source(tmp_path):
    _repo(tmp_path)
    (tmp_path / "docs" / "scorecard.json").write_text("{}")
    assert fuzz._commit_info(str(tmp_path))["dirty"] is False


def test_outside_a_git_repository_the_answer_is_unknown_not_clean(tmp_path):
    info = fuzz._commit_info(str(tmp_path))
    assert info == {"hash": "unknown", "dirty": None}
