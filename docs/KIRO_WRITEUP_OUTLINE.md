# Kiro usage write-up: outline (fill each section ONLY with what really happened)
Rules ask how you used: Kiro IDE/CLI/Web/Crew, custom agents, hooks, specs vs vibe coding, steering, MCP, property-based testing, powers. Keep notes in `docs/BUILD_LOG.md` as you go, then copy the facts here.

1. **Tools used** (IDE / CLI / Web / Crew): [which, for what, how long]
2. **Specs vs vibe coding:** [which parts were built from specs (`bones-runtime`, `orbit-app`, `second-chance-app`, `proof-playground`), which were quick prompts, and what you learned about each]
3. **Steering:** [what the four steering files changed in Kiro's behavior; one concrete example where honesty.md or structure.md corrected Kiro]
4. **Hooks:** [each hook, what it caught, what it missed]
5. **MCP:** [what the verifier MCP server let Kiro do; example call and result; limits]
6. **Property-based testing:** [properties P1-P14, bugs found, how many trials, one example of a shrunk counterexample. use only numbers from runs in this repository: the folder-mtime measurement from `run_engine_mutants.py` (mutant E1, seed 20261127: see `docs/BUILD_LOG.md`), the no-op chmod recovery bug, the property-test bugs listed in the log (for example the P12 generator, `::a` as IPv6, the Luhn window false alarms)]
7. **Custom agents / Crew / Powers:** [what was tried, what helped, what did not; say "not used" if not used]
8. **What Kiro could not do / surprises:** [honest limits]
9. **Pre-existing work disclosure:** an earlier prototype and the first drafts of the specs, steering and hook scripts were written with an AI assistant (Claude, in a chat outside Kiro) after the date the rules give [confirm with your records]. The prototype code is not copied or shipped; Kiro built the runtime from scratch; list what Kiro changed in the specs and why.
