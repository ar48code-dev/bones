# Known issues in the seed code (found during the build; keep for the write-up)
1. **Scope check was a string-prefix test** (`realpath(path).startswith(realpath(root))`). A sibling folder whose name starts with the scope's name (`tree` vs `tree2`) passed. Reproduce: `python docs/repro_sibling_prefix.py` (prints BUG on the seed). Found by Kiro's review of the plan; confirmed by running it.
   - Why the seed tests missed it: the scope-escape test used `..`, absolute paths and symlinks, but never a sibling path sharing a prefix, and the simulator-parity test never generated `..` paths (the simulator rejected such paths by a different rule, so the two implementations disagreed unseen).
   - Fix direction (Kiro's plan): resolve with directory file descriptors / `openat2(RESOLVE_BENEATH)` where the kernel supports it, otherwise a component-wise comparison, never string prefixes. Add the sibling case as the first failing regression test.
2. **Journal is in memory only** in the seed; the on-disk, fsync'd, hash-chained journal is design only.
3. **Crash tests** in the seed crash at one random point per plan (before or after the change), not exhaustively.
4. **Tests share one implementation's assumptions** (generator and checker written together); mutation testing is planned to show the tests are not vacuous.
Corrected claim: the seed blocked 300/300 of the escape patterns it tested, which did not include the sibling-prefix pattern.
