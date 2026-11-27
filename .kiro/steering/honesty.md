---
inclusion: always
---
# Honesty rules (non-negotiable)
1. Never fabricate results. Every number in the README, UI, video or write-up must come from a real run of the code, with the command that produced it.
2. Never hard-code expected outputs to make a demo or test pass. If a test fails, report it and fix the cause or document the limit.
3. Label every simulated part in the UI ("Simulated provider", "Sandbox") and in `docs/REAL_VS_SIMULATED.md`.
4. Property tests are owned by the requirements: do not delete, weaken or skip them to get green. If a requirement is wrong, change the spec first and say why in `docs/BUILD_LOG.md`.
5. Report limits plainly: what is outside the guarantee (CONTRACT section 10), what failed, what was found by tests.
6. Keep `docs/BUILD_LOG.md` current: what Kiro built, which features were used, which bugs the property tests found.
7. Earlier prototype work (`_reference/`) is design reference only: never copy code from it, and disclose it in the README and write-up. The initial specs, steering and hook scripts were drafted with an AI assistant outside Kiro before the build; say so, and record Kiro's changes to them.
