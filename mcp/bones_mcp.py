"""MCP server that lets Kiro check BONES plans and journals. Five read-only tools. Nothing here can approve, apply or undo (R27).

Run by Kiro over stdio (see `.kiro/settings/mcp.json`):   python mcp/bones_mcp.py
Folders come from the environment, never from the tool caller:
  BONES_MCP_SCOPE  the folder a plan is simulated against (read only)
  BONES_MCP_STATE  the folder holding journals that verify_journal may read
  BONES_MCP_REPO   this repository, for contract_status
This file must stay free of anything that can approve or change a user's files. The logic is in `bones/verifier_tools.py`.
Do not add an `__init__.py` to this folder: a package named `mcp` here would hide the MCP SDK."""
from __future__ import annotations

import os
import sys
from typing import Any

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))      # `bones` lives one folder up; appended, so it can never hide the SDK

from mcp.server.mcpserver import MCPServer                       # noqa: E402
from mcp.types import ToolAnnotations                            # noqa: E402

from bones import verifier_tools as vt                           # noqa: E402

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _answer(call):
    """A wrong request (bad argument, missing folder) comes back as {ok: false, error, message}, so the caller can read why. The SDK hides the text of exceptions."""
    try:
        return call()
    except vt.ToolError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def build_server(config: vt.ToolConfig) -> MCPServer:
    server = MCPServer("bones-verifier", instructions="Read-only checks for BONES plans, journals and the contract. These tools cannot change files.")

    @server.tool(annotations=READ_ONLY)
    def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
        """Check a plan against the BONES action schema. Returns ok, the risk badge and the controls, or the rule that refused it. Touches no file."""
        return _answer(lambda: vt.validate_plan_tool(plan))

    @server.tool(annotations=READ_ONLY)
    def simulate_plan(plan: dict[str, Any]) -> dict[str, Any]:
        """Dry-run a plan against the configured folder and list what would be added, removed or changed. Nothing is changed: this is a simulation."""
        return _answer(lambda: vt.simulate_plan_tool(config, plan))

    @server.tool(annotations=READ_ONLY)
    def verify_journal(name: str | None = None) -> dict[str, Any]:
        """Verify the hash chain and anchor of a BONES journal folder inside the configured state root. `name` is a folder name below it; leave it out for the root itself. Read only."""
        return _answer(lambda: vt.verify_journal_tool(config, name))

    @server.tool(annotations=READ_ONLY)
    def run_fuzz(trials: int = 20, seed: int = 20261127, kinds: list[str] | None = None) -> dict[str, Any]:
        """Run the randomized proof harness on the real engine in temporary folders (1 to 200 worlds per check). Random testing is evidence, not proof. Takes seconds and writes no file."""
        return _answer(lambda: vt.run_fuzz_tool(trials, seed, kinds))

    @server.tool(annotations=READ_ONLY)
    def contract_status(ids: list[int] | None = None, run: bool = True) -> dict[str, Any]:
        """For each requirement R1 to R29, say whether tests that name it pass, fail or do not exist. With run=false, only list which test files name it. A requirement is 'covered' when its number is in a test file's docstring and that file passes; this does not show the tests are sufficient."""
        return _answer(lambda: vt.contract_status_tool(config, ids, run))

    return server


def main() -> int:
    try:
        config = vt.config_from_env(os.environ)
    except vt.ToolError as exc:
        print(f"bones-verifier: {exc.message or exc.code}. Check BONES_MCP_SCOPE, BONES_MCP_STATE and BONES_MCP_REPO.", file=sys.stderr)
        return 2
    build_server(config).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
