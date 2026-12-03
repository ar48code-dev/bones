"""T16 (R27): the MCP server `mcp/bones_mcp.py`, run as a separate process and spoken to over the real stdio protocol.
It offers five read-only tools. It has no approval tool, no apply tool and no undo tool, and it never receives the approver's secret.
`mcp/` must NOT contain `__init__.py`: a package named `mcp` in this repository would hide the MCP SDK's own `mcp` package."""
import asyncio
import json
import os
import sys
import pytest
import mcp                                  # the SDK is a test dependency (requirements.txt), not optional: no skip
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SERVER = os.path.join(REPO, "mcp", "bones_mcp.py")
TOOLS = {"validate_plan", "simulate_plan", "verify_journal", "run_fuzz", "contract_status"}
MOVE = {"actions": [{"op": "move", "src": "a.txt", "dst": "sub/a.txt"}]}
def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))
async def session_for(env_extra, fn):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/"), "TMPDIR": os.environ.get("TMPDIR", "/tmp"), **env_extra}
    params = StdioServerParameters(command=sys.executable, args=[SERVER], env=env, cwd=REPO)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(s)
def call(env, name, args):
    async def go(s):
        res = await s.call_tool(name, args)
        return res
    return run(session_for(env, go))
def payload(res):
    assert not res.is_error, res
    return json.loads(res.content[0].text) if res.content else res.structured_content
@pytest.fixture
def folders(tmp_path):
    scope, state = tmp_path / "scope", tmp_path / "state"
    scope.mkdir()
    state.mkdir()
    (scope / "a.txt").write_text("alpha")
    (scope / "sub").mkdir()
    return {"BONES_MCP_SCOPE": str(scope), "BONES_MCP_STATE": str(state), "BONES_MCP_REPO": REPO}, scope, state
def test_the_mcp_folder_has_no_init_file_that_would_hide_the_sdk():
    assert os.path.isfile(SERVER)
    assert not os.path.exists(os.path.join(REPO, "mcp", "__init__.py"))
    assert not [f for f in os.listdir(os.path.join(REPO, "mcp")) if f in ("mcp.py", "mcp")]
def test_the_sdk_imported_by_the_tests_is_the_real_one_not_this_repository_folder():
    assert os.path.realpath(mcp.__file__) != os.path.realpath(os.path.join(REPO, "mcp", "__init__.py"))
    assert hasattr(mcp, "ClientSession")
def test_the_tool_list_is_exactly_the_five_read_only_tools(folders):
    env, _, _ = folders
    async def go(s):
        return (await s.list_tools()).tools
    tools = run(session_for(env, go))
    assert {t.name for t in tools} == TOOLS
    for t in tools:
        assert t.annotations is not None and t.annotations.read_only_hint is True and t.annotations.destructive_hint is False, t.name
        assert t.description and len(t.description) > 20
def test_no_tool_name_or_description_offers_to_approve_apply_undo_or_commit(folders):
    env, _, _ = folders
    async def go(s):
        return (await s.list_tools()).tools
    for t in run(session_for(env, go)):
        assert not any(w in t.name.lower() for w in ("approve", "apply", "undo", "commit", "issue", "token", "run_plan", "execute"))
        schema = json.dumps(t.input_schema).lower()
        assert not any(w in schema for w in ("approval", "token", "nonce"))
def test_an_approval_tool_cannot_be_called_by_name(folders):
    env, _, _ = folders
    for name in ("approve_plan", "apply_plan", "undo_plan", "issue_token", "approve"):
        res = call(env, name, {})
        assert res.is_error is True
def test_validate_plan_over_the_protocol(folders):
    env, _, _ = folders
    assert payload(call(env, "validate_plan", {"plan": MOVE}))["ok"] is True
    bad = payload(call(env, "validate_plan", {"plan": {"actions": [{"op": "shell", "cmd": "rm -rf /"}]}}))
    assert bad["ok"] is False and bad["rule"].startswith("R")
def test_simulate_plan_over_the_protocol_changes_nothing(folders):
    env, scope, state = folders
    before = sorted(os.listdir(scope)), (scope / "a.txt").read_text()
    out = payload(call(env, "simulate_plan", {"plan": MOVE}))
    assert out["ok"] is True and out["removed"] == ["a.txt"] and out["added"] == ["sub/a.txt"]
    assert (sorted(os.listdir(scope)), (scope / "a.txt").read_text()) == before and os.listdir(state) == []
def test_simulate_plan_has_no_folder_argument_so_the_caller_cannot_aim_it_elsewhere(folders):
    env, _, _ = folders
    async def go(s):
        return {t.name: t for t in (await s.list_tools()).tools}
    tools = run(session_for(env, go))
    assert set(tools["simulate_plan"].input_schema["properties"]) == {"plan"}
    assert set(tools["validate_plan"].input_schema["properties"]) == {"plan"}
    assert set(tools["verify_journal"].input_schema["properties"]) <= {"name"}
def test_simulate_without_a_configured_folder_says_why(folders):
    env, _, _ = folders
    env = {k: v for k, v in env.items() if k != "BONES_MCP_SCOPE"}
    out = payload(call(env, "simulate_plan", {"plan": MOVE}))
    assert out["ok"] is False and out["error"] == "no_scope" and "BONES_MCP_SCOPE" in out["message"]
def test_verify_journal_over_the_protocol(folders):
    env, scope, state = folders
    from bones.engine import Engine
    from bones.scope import Scope
    ids = iter(f"{i:032x}" for i in range(1, 50))
    eng = Engine(Scope(str(scope), "fdwalk"), str(state / "j"), ids=lambda: next(ids))
    eng.apply(MOVE)
    eng.close()
    out = payload(call(env, "verify_journal", {"name": "j"}))
    assert out["ok"] is True and out["records"] >= 3
    out = payload(call(env, "verify_journal", {"name": "../scope"}))
    assert out["ok"] is False and out["error"] == "bad_argument"
def test_run_fuzz_over_the_protocol(folders):
    env, _, _ = folders
    out = payload(call(env, "run_fuzz", {"trials": 1, "seed": 3, "kinds": ["clean"]}))
    assert out["ok"] is True and out["seed"] == 3 and "clean/fdwalk" in out["checks"]
    out = payload(call(env, "run_fuzz", {"trials": 100000}))
    assert out["ok"] is False and out["error"] == "bad_argument"
def test_contract_status_over_the_protocol_without_running(folders):
    env, _, _ = folders
    out = payload(call(env, "contract_status", {"run": False}))
    assert out["ran"] is False and len(out["requirements"]) == 29 and out["requirements"]["R27"]["files"]
def test_the_server_does_not_pass_the_agent_or_approval_secrets_to_the_tools(folders):
    """Whatever the environment holds, results never contain it."""
    env, _, _ = folders
    secret = "S3CRET" + "z" * 40
    out = json.dumps(payload(call({**env, "BONES_AGENT_TOKEN": secret, "BONES_APPROVAL_SECRET": secret}, "contract_status", {"run": False})))
    assert secret not in out
def test_the_server_source_has_no_approval_surface():
    src = open(SERVER, encoding="utf-8").read()
    for word in ("approval", "Approver", "Engine(", "ReceiptWriter", "signing_key", "undo(", ".apply("):
        assert word not in src, word
def test_a_start_with_a_bad_folder_exits_with_a_message_not_a_traceback(tmp_path):
    import subprocess
    env = {"PATH": os.environ.get("PATH", ""), "BONES_MCP_SCOPE": str(tmp_path / "missing")}
    p = subprocess.run([sys.executable, SERVER], env=env, cwd=REPO, capture_output=True, text=True, timeout=30, input="")
    assert p.returncode == 2 and "BONES_MCP_SCOPE" in p.stderr and "Traceback" not in p.stderr
def test_kiro_config_enables_the_server_and_auto_approves_only_the_read_only_tools():
    cfg = json.load(open(os.path.join(REPO, ".kiro", "settings", "mcp.json"), encoding="utf-8"))
    entry = cfg["mcpServers"]["bones-verifier"]
    assert entry.get("disabled") is False
    assert set(entry["autoApprove"]) <= TOOLS
    assert "run_fuzz" not in entry["autoApprove"]            # it runs for seconds and uses the CPU: the person confirms it
    assert entry["args"] == ["mcp/bones_mcp.py"]
    assert all(not k.startswith("BONES_AGENT") and "SECRET" not in k for k in entry.get("env", {}))
