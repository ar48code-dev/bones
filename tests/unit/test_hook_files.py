"""T17: the Kiro hook files in `.kiro/hooks/` and the helper behind the on-save test hook.
What these tests can show: every hook file is valid in the format the IDE documents (version v1; command hooks have a command, agent hooks
have a prompt), its matcher is a regular expression that selects the tools or files it is meant to select, and every script it names exists.
What they cannot show: that the IDE loads and fires a hook. That is recorded in docs/BUILD_LOG.md from what was seen in the IDE, not from here."""
import glob
import json
import os
import re
import subprocess
import sys
import pytest
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOKS = sorted(glob.glob(os.path.join(REPO, ".kiro", "hooks", "*.json")))
TRIGGERS = {"PreToolUse", "PermissionRequest", "PostToolUse", "SessionStart", "Stop", "SubagentStop", "UserPromptSubmit", "PreTaskExec", "PostTaskExec",
            "PreCompact", "PostCompact", "PostFileCreate", "PostFileSave", "PostFileDelete"}
sys.path.insert(0, os.path.join(REPO, "scripts", "hooks"))
import pick_tests                                                       # noqa: E402
def entries():
    for path in HOOKS:
        for hook in json.load(open(path, encoding="utf-8"))["hooks"]:
            yield os.path.basename(path), hook
def timeout_of(hook):
    """The tool that creates hooks writes `timeout` inside `action`; older files in this repo kept it beside it. Both are read."""
    return hook["action"].get("timeout", hook.get("timeout"))
def by_name(name):
    return next(h for _, h in entries() if h["name"] == name)
def test_there_are_six_project_hooks_and_no_leftover_probe_hooks():
    names = sorted(os.path.basename(p) for p in HOOKS)
    assert names == ["bones-core-tests-on-save.json", "bones-make-test-after-task.json", "bones-property-count-guard.json", "bones-secret-scan.json",
                     "bones-shell-guard.json", "bones-stop-build-log.json"]
@pytest.mark.parametrize("path", HOOKS, ids=os.path.basename)
def test_a_hook_file_is_valid_v1(path):
    data = json.load(open(path, encoding="utf-8"))
    assert data["version"] == "v1" and isinstance(data["hooks"], list) and data["hooks"]
    for hook in data["hooks"]:
        assert isinstance(hook["name"], str) and hook["name"]
        assert hook["trigger"] in TRIGGERS, hook["trigger"]
        action = hook["action"]
        assert action["type"] in ("command", "agent"), action["type"]            # "askAgent" was a guess and is not a type
        if action["type"] == "command":
            assert isinstance(action["command"], str) and action["command"].strip()
        else:
            assert isinstance(action["prompt"], str) and len(action["prompt"]) > 20
        if "matcher" in hook:
            re.compile(hook["matcher"])
        timeout = timeout_of(hook)
        if timeout is not None:
            assert isinstance(timeout, int) and 0 < timeout <= 600
def test_every_script_a_hook_runs_exists():
    for fname, hook in entries():
        cmd = hook["action"].get("command", "")
        for token in re.findall(r"scripts/hooks/[A-Za-z0-9_./-]+", cmd):
            assert os.path.isfile(os.path.join(REPO, token)), (fname, token)
def test_the_pre_tool_hooks_select_every_tool_that_writes_a_file_or_runs_a_command():
    scan = re.compile(by_name("BONES secret scan")["matcher"])
    for tool in ("fs_write", "fs_append", "str_replace"):
        assert scan.search(tool), tool
    for tool in ("read_file", "list_directory", "grep_search", "execute_bash"):
        assert not scan.search(tool), tool                                           # reading and running are not scanned for secrets
    guard = re.compile(by_name("BONES shell guard")["matcher"])
    assert guard.search("execute_bash") and guard.search("control_bash_process") and not guard.search("fs_write")
def test_the_secret_scan_and_shell_guard_run_before_the_tool_and_the_others_after():
    assert by_name("BONES secret scan")["trigger"] == "PreToolUse" and by_name("BONES shell guard")["trigger"] == "PreToolUse"
    assert by_name("BONES core tests on save")["trigger"] == "PostFileSave"
    assert by_name("BONES property-count guard")["trigger"] == "PostFileSave"
    assert by_name("BONES make test after task")["trigger"] == "PostTaskExec"
    assert by_name("BONES build log on Stop")["trigger"] == "Stop"
def test_no_hook_waits_longer_than_the_command_it_runs_needs():
    assert timeout_of(by_name("BONES core tests on save")) >= 120 and timeout_of(by_name("BONES property-count guard")) >= 30
    assert timeout_of(by_name("BONES secret scan")) <= 30 and timeout_of(by_name("BONES shell guard")) <= 30
def test_the_save_hooks_select_only_their_files():
    core = re.compile(by_name("BONES core tests on save")["matcher"])
    assert core.search("/repo/bones/engine.py") and core.search("bones/journal.py")
    assert not core.search("tests/unit/test_x.py") and not core.search("docs/BUILD_LOG.md") and not core.search("apps/orbit/server.py")
    props = re.compile(by_name("BONES property-count guard")["matcher"])
    assert props.search("tests/properties/test_p1.py") and not props.search("tests/unit/test_x.py")
def test_the_per_task_hook_runs_the_fast_gate_not_the_hours_long_disk_suite():
    cmd = by_name("BONES make test after task")["action"]["command"]
    assert "make test-fast" in cmd and "make test " not in cmd + " "
    assert timeout_of(by_name("BONES make test after task")) >= 300
def test_the_stop_hook_does_not_ask_for_an_entry_every_turn():
    prompt = by_name("BONES build log on Stop")["action"]["prompt"]
    assert "BUILD_LOG" in prompt and "only if" in prompt.lower() and "facts" in prompt.lower()
# --- pick_tests: which test files belong to a saved file -------------------------------------------------------------------
def tree(tmp_path, names):
    for n in names:
        p = tmp_path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    return str(tmp_path)
def test_a_saved_module_maps_to_its_own_unit_and_property_tests(tmp_path):
    root = tree(tmp_path, ["tests/unit/test_masking.py", "tests/unit/test_masking_extra.py", "tests/unit/test_other.py",
                           "tests/properties/test_p13_masking_leaves_no_card_or_email.py", "bones/masking.py"])
    got = pick_tests.pick(json.dumps({"file_path": str(tmp_path / "bones" / "masking.py")}), root)
    assert got == ["tests/properties/test_p13_masking_leaves_no_card_or_email.py", "tests/unit/test_masking.py", "tests/unit/test_masking_extra.py"]
@pytest.mark.parametrize("payload", [
    {"file_path": "bones/masking.py"}, {"filePath": "bones/masking.py"}, {"path": "bones/masking.py"}, {"file": "bones/masking.py"},
    {"tool_input": {"path": "bones/masking.py"}}, {"data": {"files": ["bones/masking.py"]}}, {"files": ["bones/masking.py"]},
])
def test_the_saved_path_is_found_wherever_the_payload_keeps_it(tmp_path, payload):
    root = tree(tmp_path, ["tests/unit/test_masking.py", "bones/masking.py"])
    assert pick_tests.pick(json.dumps(payload), root) == ["tests/unit/test_masking.py"]
def test_a_module_with_no_test_named_after_it_gets_nothing(tmp_path):
    root = tree(tmp_path, ["tests/unit/test_x.py", "bones/zzz.py"])
    assert pick_tests.pick(json.dumps({"file_path": "bones/zzz.py"}), root) == []
def test_a_payload_that_is_not_json_or_names_no_python_file_gives_nothing(tmp_path):
    root = tree(tmp_path, ["tests/unit/test_masking.py"])
    for text in ("", "not json", "[]", "null", json.dumps({"file_path": "docs/x.md"}), json.dumps({"file_path": "tests/unit/test_masking.py"})):
        assert pick_tests.pick(text, root) == [], text
def test_a_path_that_climbs_out_or_names_a_dunder_file_is_ignored(tmp_path):
    root = tree(tmp_path, ["tests/unit/test_init.py"])
    for p in ("bones/../../etc/x.py", "bones/__init__.py", "../bones/masking.py"):
        assert pick_tests.pick(json.dumps({"file_path": p}), root) == [], p
def test_the_helper_prints_one_path_per_line_and_exits_zero_whatever_it_is_given():
    p = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "hooks", "pick_tests.py")], input=json.dumps({"file_path": "bones/masking.py"}),
                       capture_output=True, text=True, cwd=REPO, timeout=30)
    assert p.returncode == 0 and p.stdout.split() == ["tests/properties/test_p13_masking_leaves_no_card_or_email.py", "tests/unit/test_masking.py"]
    q = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "hooks", "pick_tests.py")], input="\x00\xff garbage", capture_output=True, text=True, cwd=REPO, timeout=30)
    assert q.returncode == 0 and q.stdout == ""
def test_the_on_save_script_runs_only_the_tests_of_the_saved_module_in_ram_with_the_fast_profile():
    p = subprocess.run(["sh", os.path.join(REPO, "scripts", "hooks", "run_core_tests.sh")], input=json.dumps({"file_path": "bones/masking.py"}),
                       capture_output=True, text=True, cwd=REPO, timeout=300)
    assert p.returncode == 0 and re.search(r"\d+ passed", p.stdout) and "failed" not in p.stdout
    assert not re.search(r"\b1[0-9]{3} passed", p.stdout)        # the whole suite was not run
def test_the_on_save_script_says_so_when_it_cannot_tell_which_tests_to_run_and_does_not_fail():
    p = subprocess.run(["sh", os.path.join(REPO, "scripts", "hooks", "run_core_tests.sh")], input="not json", capture_output=True, text=True, cwd=REPO, timeout=60)
    assert p.returncode == 0 and "no test file named after" in p.stdout
def test_the_on_save_script_passes_pytests_failure_through_as_its_exit_code():
    text = open(os.path.join(REPO, "scripts", "hooks", "run_core_tests.sh"), encoding="utf-8").read()
    assert 'exit "$status"' in text and "tail" in text and "--hypothesis-profile=fast" in text and "/dev/shm" in text
# --- the property-count guard --------------------------------------------------------------------------------------------------
GUARD = os.path.join(REPO, "scripts", "hooks", "check_properties.py")
def guard_in(tmp_path, files, baseline=None):
    d = tmp_path / "tests" / "properties"
    d.mkdir(parents=True)
    for name, text in files.items():
        (d / name).write_text(text)
    if baseline is not None:
        (d / ".baseline.json").write_text(json.dumps(baseline))
    return subprocess.run([sys.executable, GUARD], cwd=str(tmp_path), capture_output=True, text=True, timeout=30), d / ".baseline.json"
TWO = "from hypothesis import given\n@given(1)\ndef test_a(x):\n    pass\n@given(2)\ndef test_b(x):\n    pass\n"
def test_the_guard_raises_the_baseline_when_properties_are_added(tmp_path):
    p, base = guard_in(tmp_path, {"test_p1.py": TWO}, {"tests": 1, "given": 1})
    assert p.returncode == 0 and json.loads(base.read_text()) == {"tests": 2, "given": 2}
def test_the_guard_fails_with_exit_1_when_a_property_test_is_removed(tmp_path):
    p, base = guard_in(tmp_path, {"test_p1.py": TWO.split("@given(2)")[0]}, {"tests": 2, "given": 2})
    assert p.returncode == 1 and "DROPPED" in p.stderr and json.loads(base.read_text()) == {"tests": 2, "given": 2}
def test_the_guard_fails_when_given_is_removed_but_the_test_function_stays(tmp_path):
    p, _ = guard_in(tmp_path, {"test_p1.py": TWO.replace("@given(1)\n", "").replace("@given(2)\n", "")}, {"tests": 2, "given": 2})
    assert p.returncode == 1 and "DROPPED" in p.stderr
def test_the_guard_fails_when_a_whole_property_file_is_deleted(tmp_path):
    p, _ = guard_in(tmp_path, {}, {"tests": 2, "given": 2})
    assert p.returncode == 1
def test_the_repository_baseline_is_not_above_the_property_tests_that_exist_and_is_not_stale(monkeypatch):
    import check_properties
    monkeypatch.chdir(REPO)
    now = check_properties.count()
    base = json.load(open(os.path.join(REPO, "tests", "properties", ".baseline.json")))
    assert base["tests"] <= now["tests"] and base["given"] <= now["given"]          # the guard would pass
    assert base == now, "baseline is stale: run python3 scripts/hooks/check_properties.py and commit it"
