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
**Priority P0, creation order:** hooks 3 and 4 (shell guard, secret scan) first, before any code; hook 6 (Stop, build-log entry) from the start; hooks 1, 2 and 5 (test-running) as soon as tests exist.
**Limits (read before relying on hooks 3 and 4).** Both scripts are convenience filters that catch common accidents. They are not a security boundary.
- The shell guard tokenizes the command text (shlex) and blocks `rm` of the filesystem root, the home directory, top-level system directories or a bare glob, `find ... -delete` on those, and a short list of patterns (sudo, mkfs, dd if=, curl/wget piped to a shell, chmod -R 777, git force push). It cannot see commands built at run time (variables, command substitution), scripts written to disk and then run, or other interpreters. It also blocks harmless text that merely contains a blocked word (for example `sudo` inside a heredoc).
- The secret scan matches a few credential shapes (PayPal secret assignment, private key header, AWS key id, `api_key`/`token`/`password` assignments with a long quoted value). It misses secrets in other shapes, encoded secrets and anything split across several writes.
- Hooks 1, 2 and 5 are stored in `.kiro/hooks/bones-core-tests-on-save.json`, `bones-property-count-guard.json` and `bones-make-test-after-task.json`. The `PostFileSave` and `PostTaskExec` trigger names and the `matcher` field for file globs are taken from this document, not observed in the IDE; if a hook does not load, re-create it in the Hooks panel and compare. `check_properties.py` writes `tests/properties/.baseline.json` the first time it runs and exits 1 (not 2) when the count drops.
- Both fail open: if the payload is not JSON they print a notice on stderr, `{}` on stdout, and exit 0.
- Protocol used by the scripts (from the Hooks form): allow = print `{}` on stdout and exit 0; block = reason on stderr and exit 2. Tests: `tests/unit/test_hook_scripts.py`.
- Stored format in this IDE (observed in `.kiro/hooks/bones-shell-guard.json`): `{"version": "v1", "hooks": [{"name", "trigger", "action": {"type": "command", "command"}, "description", "matcher", "timeout", "enabled"}]}`. The `askAgent` action type used in `.kiro/hooks/bones-stop-build-log.json` was NOT observed in this IDE; it is a guess. Re-create that hook in the Hooks panel and compare if it does not load.

Record in `docs/BUILD_LOG.md` what each hook caught or failed to catch. If a hook did nothing useful, say so.
Also try (optional, report honestly): a custom agent "Auditor" (read-only) that reviews diffs against `docs/CONTRACT.md` and `honesty.md`; an MCP server (`mcp/bones_mcp.py`, config in `.kiro/settings/mcp.json`) exposing `validate_plan`, `simulate_plan`, `verify_journal`, `run_fuzz`, `contract_status`; any relevant Powers you find in Kiro.
