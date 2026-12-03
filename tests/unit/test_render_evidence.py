"""T18: `scripts/render_evidence.py` writes the numbers in docs/CONTRACT.md from docs/scorecard.json and docs/mutants.json, so no number in the
contract is typed by hand. A test fails when the block in the contract is not exactly what the two JSON files render to (stale evidence)."""
import importlib.util
import json
import os
import subprocess
import sys
import pytest
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "scripts", "render_evidence.py")
def load():
    spec = importlib.util.spec_from_file_location("render_evidence", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["render_evidence"] = module
    spec.loader.exec_module(module)
    return module
@pytest.fixture(scope="module")
def mod():
    return load()
def card(**over):
    base = {"seed": 7, "trials_per_check": 10, "command": "python -m bones.fuzz --trials 10 --seed 7 --out docs/scorecard.json",
            "commit": {"hash": "a" * 40, "dirty": False}, "generated_at_utc": "2026-01-02T03:04:05Z", "ok": True, "failures_total": 0,
            "environment": {"python": "3.10.12", "platform": "linux", "machine": "x86_64", "scope_modes": ["fdwalk", "kernel"], "rename_mode": "atomic"},
            "checks": {"clean": {"fdwalk": {"passed": 10, "failed": 0, "skipped": 0}, "kernel": {"passed": 9, "failed": 1, "skipped": 0}},
                       "conflict": {"fdwalk": {"passed": 4, "failed": 0, "skipped": 6}},
                       "crash": {"fdwalk": {"passed": 10, "failed": 0, "skipped": 0}, "label": "against our disk model, not real hardware"},
                       "commit": {"passed": 10, "failed": 0, "skipped": 0}},
            "limits": ["limit one", "limit two"]}
    base.update(over)
    return base
def mutants(**over):
    base = {"command": "python tests/mutation/run_mutants.py", "commit": {"hash": "a" * 40, "dirty": False}, "generated_at_utc": "2026-01-02T03:00:00Z",
            "killed": 8, "total": 8, "survivors": [], "ok": True,
            "mutants": [{"id": "M1", "name": "undo forgets folder times", "status": "killed", "killed_by": "tests/unit/t.py::t", "fuzz_detects": True},
                        {"id": "M2", "name": "second", "status": "killed", "killed_by": "tests/unit/u.py::u", "fuzz_detects": False}],
            "other_planted": {"total": 222, "by_runner": {"run_a_mutants.py": 222}, "not_counted": []}}
    base.update(over)
    return base
def test_every_row_of_the_table_is_a_number_from_the_scorecard(mod):
    text = mod.render(card(), mutants())
    assert "| clean | fdwalk | 10 | 10 | 0 | 0 |" in text and "| clean | kernel | 10 | 9 | 1 | 0 |" in text
    assert "| conflict | fdwalk | 10 | 4 | 0 | 6 |" in text and "| commit | any | 10 | 10 | 0 | 0 |" in text
def test_the_totals_are_sums_of_the_rows(mod):
    text = mod.render(card(), mutants())
    assert "50 trials: 43 passed, 1 failed, 6 skipped" in text
def test_the_run_is_identified_by_command_seed_commit_and_python(mod):
    text = mod.render(card(), mutants())
    for piece in ("python -m bones.fuzz --trials 10 --seed 7 --out docs/scorecard.json", "seed 7", "a" * 12, "3.10.12", "2026-01-02T03:04:05Z", "clean tree"):
        assert piece in text, piece
def test_a_dirty_tree_is_said_plainly(mod):
    assert "UNCOMMITTED CHANGES" in mod.render(card(commit={"hash": "b" * 40, "dirty": True}), mutants())
def test_failures_are_not_hidden(mod):
    text = mod.render(card(ok=False, failures_total=3), mutants(ok=False, killed=7, survivors=[{"id": "M3", "name": "x", "status": "survived"}]))
    assert "3 failure(s)" in text and "M3" in text and "killed 7 of 8" in text
def test_the_mutant_lines_say_whether_the_fuzz_harness_also_sees_each_bug(mod):
    text = mod.render(card(), mutants())
    assert "| M1 | undo forgets folder times | killed | yes |" in text and "| M2 | second | killed | no |" in text
    assert "killed 8 of 8" in text
def test_the_other_planted_bug_count_comes_from_the_file_and_is_absent_when_the_file_has_none(mod):
    assert "222 more planted bugs" in mod.render(card(), mutants())
    assert "more planted bugs" not in mod.render(card(), mutants(other_planted=None))
def test_the_limits_come_from_the_scorecard_not_from_the_script(mod):
    text = mod.render(card(limits=["only this limit"]), mutants())
    assert "only this limit" in text and "limit one" not in text
def test_the_block_is_wrapped_in_markers_and_replaces_only_itself(mod):
    doc = "before\n" + mod.BEGIN + "\nold\n" + mod.END + "\nafter\n"
    new = mod.replace_block(doc, "NEW")
    assert new == "before\n" + mod.BEGIN + "\nNEW\n" + mod.END + "\nafter\n"
    assert mod.replace_block(new, "NEW") == new
def test_a_document_without_the_markers_is_an_error_not_a_silent_no_op(mod):
    with pytest.raises(ValueError):
        mod.replace_block("no markers here", "NEW")
    with pytest.raises(ValueError):
        mod.replace_block(mod.END + "\n" + mod.BEGIN, "NEW")
def test_check_mode_exits_1_when_the_contract_is_stale_and_0_when_it_is_current(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "scorecard.json").write_text(json.dumps(card()))
    (tmp_path / "docs" / "mutants.json").write_text(json.dumps(mutants()))
    m = load()
    (tmp_path / "docs" / "CONTRACT.md").write_text("x\n" + m.BEGIN + "\nstale\n" + m.END + "\n")
    stale = subprocess.run([sys.executable, SCRIPT, "--root", str(tmp_path), "--check"], capture_output=True, text=True, timeout=30)
    assert stale.returncode == 1 and "stale" in stale.stderr.lower()
    done = subprocess.run([sys.executable, SCRIPT, "--root", str(tmp_path), "--write"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0
    fresh = subprocess.run([sys.executable, SCRIPT, "--root", str(tmp_path), "--check"], capture_output=True, text=True, timeout=30)
    assert fresh.returncode == 0
def test_a_missing_scorecard_is_an_error_with_a_message(tmp_path):
    (tmp_path / "docs").mkdir()
    p = subprocess.run([sys.executable, SCRIPT, "--root", str(tmp_path), "--check"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 2 and "scorecard.json" in p.stderr and "Traceback" not in p.stderr
def test_the_contract_in_this_repository_shows_exactly_what_the_json_files_say():
    p = subprocess.run([sys.executable, SCRIPT, "--root", REPO, "--check"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
