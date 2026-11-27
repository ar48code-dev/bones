# Kiro hooks to create (and the scripts behind them)
Kiro's hook file format differs between versions (IDE and CLI). Create each hook with Kiro's Hooks UI using the intent below, then check it in the hook Test panel. The scripts are format-independent. Verified in Kiro's documentation: command hooks on PreToolUse receive the tool call as JSON on stdin and **exit code 2 blocks the tool**; matchers can target the write, shell, web, spec and MCP tool categories; other triggers include PostFileSave, PostTaskExec and Stop. Not verified: the exact payload field names (the scripts read `tool_input` and fail open if the format differs) and whether post-tool payloads include tool output.

| # | Trigger | Matches | Action | Purpose |
|---|---|---|---|---|
| 1 | PostFileSave | `bones/**/*.py` | run `scripts/hooks/run_core_tests.sh` | fast unit and property feedback after every runtime edit |
| 2 | PostFileSave | `tests/properties/**` | run `python scripts/hooks/check_properties.py` | property tests may grow, never shrink (honesty rule 4) |
| 3 | PreToolUse | shell | run `python scripts/hooks/pretool_shell_guard.py` | block destructive commands during the build |
| 4 | PreToolUse | write | run `python scripts/hooks/secret_scan.py` | no credentials in the public repo |
| 5 | PostTaskExec | any spec task | run `make test` | each finished task leaves the suite green |
| 6 | Stop (agent hook) | - | prompt: "Append a dated entry to docs/BUILD_LOG.md: tasks completed, tests run and results, bugs found by property tests, Kiro features used. Facts only." | evidence for the write-up |
**Priority P0, creation order:** hooks 3 and 4 (shell guard, secret scan) first, before any code; hook 6 (Stop, build-log entry) from day one; hooks 1, 2 and 5 (test-running) as soon as tests exist.
Record in `docs/BUILD_LOG.md` what each hook caught or failed to catch. If a hook did nothing useful, say so.
Also try (optional, report honestly): a custom agent "Auditor" (read-only) that reviews diffs against `docs/CONTRACT.md` and `honesty.md`; an MCP server (`mcp/bones_mcp.py`, config in `.kiro/settings/mcp.json`) exposing `validate_plan`, `simulate_plan`, `verify_journal`, `run_fuzz`, `contract_status`; any relevant Powers you find in Kiro.
