"""T16 (R27, R29): the logic behind the MCP server's five tools, with no MCP SDK needed.
The server (`mcp/bones_mcp.py`) is a thin shell around these functions. The tools can read, check and report. They cannot approve, apply or
undo: this module has no function that changes a user's files, and the tests below prove the read-only behaviour on a real folder.
Paths are limited to folders named in the server's configuration (never taken from the caller), resolved with realpath."""
import json
import os
import sys
import textwrap
import pytest
from bones.clock import FakeClock
from bones.engine import Engine
from bones.scope import Scope
from bones import verifier_tools as vt
from bones.verifier_tools import ToolConfig, ToolError
def tree_digest(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            p = os.path.join(base, name)
            st = os.lstat(p)
            out[os.path.relpath(p, root)] = (st.st_mode, st.st_size, st.st_mtime_ns, open(p, "rb").read() if os.path.isfile(p) and not os.path.islink(p) else None)
    return out
@pytest.fixture
def world(tmp_path):
    scope = tmp_path / "scope"
    state = tmp_path / "state"
    scope.mkdir()
    state.mkdir()
    (scope / "a.txt").write_text("alpha")
    (scope / "sub").mkdir()
    (scope / "sub" / "b.txt").write_text("beta")
    cfg = ToolConfig(scope_root=str(scope), state_root=str(state), repo_root=str(tmp_path / "repo"))
    return scope, state, cfg, tmp_path
MOVE = {"actions": [{"op": "move", "src": "a.txt", "dst": "sub/a.txt"}], "intent": "file it", "planner": "test"}
# --- validate_plan -----------------------------------------------------------------------------------------------------------
def test_validate_accepts_a_good_plan_and_reports_the_badge_and_controls():
    r = vt.validate_plan_tool(MOVE)
    assert r["ok"] is True and r["risk_badge"] == "FULLY_REVERSIBLE" and r["controls"] == ["JOURNAL_UNDO"] and r["actions"] == 1
@pytest.mark.parametrize("plan", [
    {"actions": [{"op": "rm", "path": "a.txt"}]},
    {"actions": [{"op": "shell", "cmd": "rm -rf /"}]},
    {"actions": [{"op": "move", "src": "a", "dst": "b", "extra": 1}]},
    {"actions": []}, {"actions": "x"}, {}, [], "text", None, 42,
])
def test_validate_refuses_bad_plans_with_a_rule_and_never_raises(plan):
    r = vt.validate_plan_tool(plan)
    assert r["ok"] is False and r["rule"].startswith("R") and isinstance(r["message"], str) and "risk_badge" not in r
def test_validate_does_not_need_a_configured_folder():
    assert vt.validate_plan_tool(MOVE)["ok"] is True
# --- simulate_plan -----------------------------------------------------------------------------------------------------------
def test_simulate_reports_what_would_change_and_changes_nothing(world):
    scope, state, cfg, _ = world
    before, before_state = tree_digest(scope), tree_digest(state)
    r = vt.simulate_plan_tool(cfg, MOVE)
    assert r["ok"] is True and r["risk_badge"] == "FULLY_REVERSIBLE"
    assert r["removed"] == ["a.txt"] and r["added"] == ["sub/a.txt"] and r["changed"] == []
    assert r["label"] == "Simulation only: nothing was changed"
    assert tree_digest(scope) == before and tree_digest(state) == before_state
def test_simulate_reports_the_rejected_step_and_rule(world):
    _, _, cfg, _ = world
    r = vt.simulate_plan_tool(cfg, {"actions": [{"op": "move", "src": "missing.txt", "dst": "x.txt"}]})
    assert r["ok"] is False and r["failed_step"] == 0 and r["rule"].startswith("R3")
def test_simulate_refuses_a_path_that_escapes_the_folder(world):
    scope, _, cfg, tmp = world
    (tmp / "outside.txt").write_text("secret")
    r = vt.simulate_plan_tool(cfg, {"actions": [{"op": "move", "src": "../outside.txt", "dst": "x.txt"}]})
    assert r["ok"] is False and r["rule"].startswith("R")
    assert (tmp / "outside.txt").read_text() == "secret"
def test_simulate_refuses_a_symlink_that_points_out_of_the_folder(world):
    scope, _, cfg, tmp = world
    (tmp / "outside.txt").write_text("secret")
    os.symlink(str(tmp / "outside.txt"), str(scope / "link"))
    r = vt.simulate_plan_tool(cfg, {"actions": [{"op": "copy", "src": "link/..", "dst": "x"}]})
    assert r["ok"] is False
def test_simulate_without_a_configured_folder_is_a_clear_error():
    with pytest.raises(ToolError) as e:
        vt.simulate_plan_tool(ToolConfig(), MOVE)
    assert e.value.code == "no_scope"
def test_simulate_never_creates_files_in_the_folder_or_the_state_folder(world):
    scope, state, cfg, _ = world
    vt.simulate_plan_tool(cfg, MOVE)
    assert sorted(os.listdir(scope)) == ["a.txt", "sub"] and os.listdir(state) == []
def test_simulate_takes_no_folder_argument():
    import inspect
    assert list(inspect.signature(vt.simulate_plan_tool).parameters) == ["config", "plan"]
def test_simulate_on_an_invalid_plan_is_a_refusal_not_an_exception(world):
    _, _, cfg, _ = world
    r = vt.simulate_plan_tool(cfg, {"actions": [{"op": "rm", "path": "a.txt"}]})
    assert r["ok"] is False and "failed_step" in r
def test_simulate_reports_changed_files_for_chmod(world):
    _, _, cfg, _ = world
    r = vt.simulate_plan_tool(cfg, {"actions": [{"op": "chmod", "path": "a.txt", "mode": "0600"}]})
    assert r["ok"] is True and r["changed"] == ["a.txt"] and r["added"] == [] and r["removed"] == []
# --- verify_journal ----------------------------------------------------------------------------------------------------------
def make_journal(world):
    scope, state, cfg, tmp = world
    ids = iter(f"{i:032x}" for i in range(1, 99))
    clock = FakeClock(10**18)
    eng = Engine(Scope(str(scope), "fdwalk"), str(state / "run1"), clock=lambda: clock.advance(10), ids=lambda: next(ids))
    eng.apply(MOVE)
    eng.close()
    return state / "run1"
def test_verify_journal_accepts_a_real_journal(world):
    jdir = make_journal(world)
    r = vt.verify_journal_tool(world[2], "run1")
    assert r["ok"] is True and r["records"] >= 3 and len(r["head"]) == 64 and "ok:" in r["explanation"]
    assert os.path.isdir(jdir)
def test_verify_journal_detects_a_changed_byte(world):
    jdir = make_journal(world)
    p = jdir / "journal.jsonl"
    raw = bytearray(p.read_bytes())
    i = raw.index(b"move")
    raw[i] = ord("M")
    p.write_bytes(bytes(raw))
    r = vt.verify_journal_tool(world[2], "run1")
    assert r["ok"] is False and r["explanation"].startswith("FAILED")
def test_verify_journal_does_not_modify_the_files(world):
    jdir = make_journal(world)
    before = tree_digest(jdir)
    vt.verify_journal_tool(world[2], "run1")
    assert tree_digest(jdir) == before
@pytest.mark.parametrize("name", ["../scope", "..", "/etc", "run1/../../scope", "", "a\0b", "run1/..", "/"])
def test_verify_journal_refuses_a_folder_outside_the_state_root(world, name):
    make_journal(world)
    with pytest.raises(ToolError) as e:
        vt.verify_journal_tool(world[2], name)
    assert e.value.code in ("outside_state_root", "not_found", "bad_argument")
def test_verify_journal_refuses_a_symlink_to_outside_the_state_root(world):
    scope, state, cfg, tmp = world
    make_journal(world)
    os.symlink(str(scope), str(state / "evil"))
    with pytest.raises(ToolError) as e:
        vt.verify_journal_tool(cfg, "evil")
    assert e.value.code == "outside_state_root"
def test_verify_journal_refuses_a_sibling_folder_whose_name_only_starts_like_the_state_root(world):
    scope, state, cfg, tmp = world
    sibling = tmp / "state-evil"
    sibling.mkdir()
    os.symlink(str(sibling), str(state / "evil"))
    with pytest.raises(ToolError) as e:
        vt.verify_journal_tool(cfg, "evil")
    assert e.value.code == "outside_state_root"
def test_verify_journal_of_a_missing_folder_is_not_found(world):
    with pytest.raises(ToolError) as e:
        vt.verify_journal_tool(world[2], "nope")
    assert e.value.code == "not_found"
def test_verify_journal_without_a_configured_state_root(world):
    with pytest.raises(ToolError) as e:
        vt.verify_journal_tool(ToolConfig(), "run1")
    assert e.value.code == "no_state_root"
def test_verify_journal_default_is_the_state_root_itself(world):
    scope, state, cfg, _ = world
    ids = iter(f"{i:032x}" for i in range(1, 99))
    eng = Engine(Scope(str(scope), "fdwalk"), str(state), ids=lambda: next(ids))
    eng.apply(MOVE)
    eng.close()
    assert vt.verify_journal_tool(cfg, None)["ok"] is True
# --- run_fuzz ------------------------------------------------------------------------------------------------------------------
def test_run_fuzz_returns_a_small_summary_and_writes_no_file(world, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = sorted(os.listdir(tmp_path))
    r = vt.run_fuzz_tool(trials=1, seed=7, kinds=["clean"])
    assert r["ok"] is True and r["seed"] == 7 and r["trials_per_check"] == 1 and r["command"] == "python -m bones.fuzz --trials 1 --seed 7 --kinds clean"
    assert r["checks"] and all(set(v) >= {"passed", "failed", "skipped"} for v in r["checks"].values())
    assert r["label"].startswith("Random testing is evidence")
    assert sorted(os.listdir(tmp_path)) == before
def test_run_fuzz_is_repeatable_for_the_same_seed():
    a = vt.run_fuzz_tool(trials=2, seed=11, kinds=["clean"])
    b = vt.run_fuzz_tool(trials=2, seed=11, kinds=["clean"])
    assert a["checks"] == b["checks"]
@pytest.mark.parametrize("trials", [0, -1, vt.MAX_FUZZ_TRIALS + 1, 1.5, "3", None, True])
def test_run_fuzz_refuses_a_bad_trial_count(trials):
    with pytest.raises(ToolError) as e:
        vt.run_fuzz_tool(trials=trials, seed=1, kinds=["clean"])
    assert e.value.code == "bad_argument"
@pytest.mark.parametrize("kinds", [["nope"], "clean", [1], ["clean", "clean"], []])
def test_run_fuzz_refuses_bad_check_names(kinds):
    with pytest.raises(ToolError):
        vt.run_fuzz_tool(trials=1, seed=1, kinds=kinds)
@pytest.mark.parametrize("seed", [-1, 2**64, 1.0, "1", True])
def test_run_fuzz_refuses_a_bad_seed(seed):
    with pytest.raises(ToolError):
        vt.run_fuzz_tool(trials=1, seed=seed, kinds=["clean"])
def test_run_fuzz_reports_a_failure_with_its_replay_key(monkeypatch):
    card = {"seed": 1, "trials_per_check": 1, "checks": {"clean": {"fdwalk": {"passed": 0, "failed": 1, "skipped": 0}}}, "ok": False,
            "failures": [{"check": "clean", "mode": "fdwalk", "key": "1:clean:fdwalk:0", "message": "boom"}], "failures_total": 1, "limits": ["x"],
            "duration_s": 0.1, "environment": {"python": "3"}, "commit": {"hash": "abc"}}
    monkeypatch.setattr(vt, "_run_fuzz", lambda *a, **k: card)
    r = vt.run_fuzz_tool(trials=1, seed=1, kinds=["clean"])
    assert r["ok"] is False and r["failures"][0]["key"] == "1:clean:fdwalk:0" and r["replay"] == "python -m bones.fuzz --replay 1:clean:fdwalk:0"
# --- contract_status -----------------------------------------------------------------------------------------------------------
def write_tests(root, files):
    d = root / "tests" / "unit"
    d.mkdir(parents=True)
    for name, text in files.items():
        (d / name).write_text(textwrap.dedent(text))
    return root
def test_index_reads_r_numbers_from_module_docstrings_only(tmp_path):
    write_tests(tmp_path, {
        "test_a.py": '"""T1 (R1, R2): thing."""\ndef test_x():\n    assert True  # R3 in a comment\n',
        "test_b.py": '"""Covers R2 and R10, not R100 or xR5 or R030."""\n',
        "test_c.py": "def test_y():\n    pass\n",
        "helper.py": '"""R4"""\n',
    })
    idx = vt.index_tests(str(tmp_path / "tests"))
    assert idx == {1: ["tests/unit/test_a.py"], 2: ["tests/unit/test_a.py", "tests/unit/test_b.py"], 10: ["tests/unit/test_b.py"]}
def test_index_ignores_r_numbers_outside_the_contract_range(tmp_path):
    write_tests(tmp_path, {"test_a.py": '"""R0 R30 R99 R29 R1"""\n'})
    assert sorted(vt.index_tests(str(tmp_path / "tests"))) == [1, 29]
def test_index_survives_a_file_that_does_not_parse(tmp_path):
    write_tests(tmp_path, {"test_a.py": "def (:\n", "test_b.py": '"""R5"""\n'})
    assert sorted(vt.index_tests(str(tmp_path / "tests"))) == [5]
def test_status_without_running_lists_tagged_tests_but_says_it_did_not_run(tmp_path):
    write_tests(tmp_path, {"test_a.py": '"""R1"""\ndef test_x():\n    assert True\n'})
    r = vt.contract_status_tool(ToolConfig(repo_root=str(tmp_path)), run=False)
    assert r["ran"] is False and r["requirements"]["R1"]["status"] == "tagged_not_run" and r["requirements"]["R2"]["status"] == "no_tagged_tests"
    assert len(r["requirements"]) == 29
def test_status_runs_the_tagged_files_and_reports_passing_and_failing(tmp_path):
    write_tests(tmp_path, {
        "test_good.py": '"""R1 R3"""\ndef test_x():\n    assert True\n',
        "test_bad.py": '"""R2 R3"""\ndef test_x():\n    assert 1 == 2\n',
    })
    r = vt.contract_status_tool(ToolConfig(repo_root=str(tmp_path)), ids=[1, 2, 3, 4], run=True)
    req = r["requirements"]
    assert r["ran"] is True
    assert req["R1"]["status"] == "passing" and req["R2"]["status"] == "failing" and req["R3"]["status"] == "failing"
    assert req["R4"]["status"] == "no_tagged_tests" and "R5" not in req
    assert req["R1"]["files"] == ["tests/unit/test_good.py"] and req["R1"]["passed"] == 1 and req["R2"]["failed"] == 1
    assert r["summary"] == {"passing": 1, "failing": 2, "no_tagged_tests": 1, "tagged_not_run": 0, "no_passing_tests": 0}
    assert r["basis"].startswith("A requirement counts as covered")
def test_status_reports_a_file_that_cannot_be_collected_as_failing(tmp_path):
    write_tests(tmp_path, {"test_broken.py": '"""R7"""\nimport no_such_module\ndef test_x():\n    pass\n'})
    r = vt.contract_status_tool(ToolConfig(repo_root=str(tmp_path)), ids=[7], run=True)
    assert r["requirements"]["R7"]["status"] == "failing"
def test_status_skipped_tests_do_not_count_as_passing(tmp_path):
    write_tests(tmp_path, {"test_skip.py": '"""R8"""\nimport pytest\n@pytest.mark.skip(reason="x")\ndef test_x():\n    pass\n'})
    r = vt.contract_status_tool(ToolConfig(repo_root=str(tmp_path)), ids=[8], run=True)
    assert r["requirements"]["R8"]["status"] == "no_passing_tests" and r["requirements"]["R8"]["skipped"] == 1
def test_status_refuses_bad_ids(tmp_path):
    for ids in ([0], [30], ["1"], [True], "R1", [1.5]):
        with pytest.raises(ToolError):
            vt.contract_status_tool(ToolConfig(repo_root=str(tmp_path)), ids=ids, run=False)
def test_status_needs_a_repo_root():
    with pytest.raises(ToolError) as e:
        vt.contract_status_tool(ToolConfig(), run=False)
    assert e.value.code == "no_repo_root"
def test_status_on_this_repository_lists_all_29_requirements_without_running():
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    r = vt.contract_status_tool(ToolConfig(repo_root=repo), run=False)
    assert sorted(r["requirements"], key=lambda k: int(k[1:])) == [f"R{i}" for i in range(1, 30)]
    assert r["requirements"]["R27"]["status"] == "tagged_not_run" and "tests/unit/test_access.py" in r["requirements"]["R27"]["files"]
# --- the module as a whole -----------------------------------------------------------------------------------------------------
def test_the_tool_module_has_no_approval_or_apply_function():
    names = {n for n in dir(vt) if not n.startswith("_")}
    assert names >= {"validate_plan_tool", "simulate_plan_tool", "verify_journal_tool", "run_fuzz_tool", "contract_status_tool"}
    assert not [n for n in names if any(w in n.lower() for w in ("approve", "apply", "undo", "commit", "issue"))]
def test_the_tool_module_does_not_import_the_approver_or_the_engine():
    import ast
    src = open(vt.__file__).read()
    imported = {a.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom) for a in n.names} | \
               {n.module for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom) and n.module}
    assert "Approver" not in imported and "approval" not in imported and "Engine" not in imported
def test_config_comes_from_the_environment_and_ignores_missing_values(tmp_path):
    cfg = vt.config_from_env({"BONES_MCP_SCOPE": str(tmp_path), "BONES_MCP_STATE": "", "BONES_MCP_REPO": str(tmp_path)})
    assert cfg.scope_root == str(tmp_path) and cfg.state_root is None and cfg.repo_root == str(tmp_path)
def test_config_rejects_a_root_that_is_not_a_folder(tmp_path):
    with pytest.raises(ToolError):
        vt.config_from_env({"BONES_MCP_SCOPE": str(tmp_path / "missing")})
def test_results_are_plain_json(world):
    scope, state, cfg, _ = world
    for r in (vt.validate_plan_tool(MOVE), vt.simulate_plan_tool(cfg, MOVE), vt.contract_status_tool(ToolConfig(repo_root=str(world[3])), run=False)):
        assert json.loads(json.dumps(r)) == r
