# bones-verifier: the MCP server

Lets Kiro check BONES plans and journals while it works. One file, `bones_mcp.py`, a thin shell around `bones/verifier_tools.py`.
It runs as its **own process** over stdio (see `.kiro/settings/mcp.json`).

| Tool | What it does | Changes files? |
|---|---|---|
| `validate_plan` | checks a plan against the action schema; returns the risk badge and controls, or the rule that refused it | no |
| `simulate_plan` | dry-runs a plan against the configured folder; lists what would be added, removed or changed | no (simulation only) |
| `verify_journal` | verifies the hash chain and anchor of a journal folder under the state root | no |
| `run_fuzz` | runs the randomized proof harness (1 to 200 worlds per check) in temporary folders | no |
| `contract_status` | for R1 to R29: do tests that name the requirement pass, fail, or not exist | no |

**There is no approval, apply or undo tool, on purpose (R27).** The server never holds the approver's secret. An agent cannot approve a plan
through it, and `bones/access.py` gives the agent credential a 403 on the approve route even when the credential is correct.

**Folders come from the environment, not from the caller:** `BONES_MCP_SCOPE` (simulated against), `BONES_MCP_STATE` (journals that may be
read), `BONES_MCP_REPO` (this repository). A bad value stops the server with exit code 2 and a one-line message. Journal names are resolved
with realpath and must stay inside the state root.

**What `contract_status` means.** A requirement counts as covered when its number is written in the module docstring of a test file and that
file's tests pass. That shows tests exist and pass. It does not show they are enough. It runs those files with the fast Hypothesis profile
and leaves out the exhaustive crash sweep; `run=false` only lists the files.

**Setup.** `pip install -r requirements.txt` (installs the `mcp` SDK). Do not add an `__init__.py` to this folder: a package named `mcp`
here would hide the SDK (a test checks this). In Kiro the server is enabled in `.kiro/settings/mcp.json`; `run_fuzz` is not in
`autoApprove` because it uses the CPU for seconds, so Kiro asks first.

**Try it by hand:** `BONES_MCP_REPO=. .venv/bin/python mcp/bones_mcp.py` waits for MCP messages on stdin; the tests in
`tests/unit/test_mcp_server.py` show a full client session.
