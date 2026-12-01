---
inclusion: always
---
# Working agreement (owner rules; follow them in every task)

## Scope and planning
- No talk of deadlines, dates or schedules in reports, plans or docs. No scope cuts or reordering because of time. The one exception is the `Date` column of `docs/BUILD_LOG.md`, which records when something happened and never plans anything.
- If something cannot meet its gate, say so, give options, and wait for the owner. Do not cut, reorder or lower a gate on your own.
- Build order: the BONES core, then ORBIT, then Second Chance. Second Chance is done when the simulated provider works end to end, its property tests pass, and the app runs with one command. If it cannot meet that, tell the owner and propose options.
- The category is Skeleton Crew. The "third app" idea (externally registered executors) stays dropped.

## Honesty
- Never fabricate numbers or claims. Every number comes from a run, with its command and seed.
- Never weaken or skip a test to get green. Never hard-code outputs.
- Label every simulated part ("Simulated provider", "Sandbox"). Disclose pre-existing work (`_reference/`, the first drafts of specs, steering and hooks).
- A captured payment is a refund, never "undo".

## Each task
1. Failing test first.
2. Implementation.
3. `make test-all` (Python 3.10 and 3.11).
4. Mutation check where the spec asks for one.
5. A `docs/BUILD_LOG.md` row.
6. Commit.
Do the edit and the commit in separate steps, and verify with `ls` or `git status` that every write persisted before moving on.

## Report format
Commit hash; exact counts and exit codes; gates before and after; what failed or was cut; one question if blocked.

## Shell permissions
Do not "Always allow" broad shell patterns (for example `echo *` can write files through redirection). Allow once, or allow narrow read-only commands.
