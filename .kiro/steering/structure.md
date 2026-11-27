---
inclusion: always
---
# Repository structure (Skeleton Crew rules)
```
bones/                reusable skeleton (no imports from apps/)
apps/orbit/           application 1 (own folder, own README, own server + static UI)
apps/second_chance/   application 2 (own folder, own README, own server + static UI; underscore so it is an importable Python package)
mcp/                  MCP server that exposes the verifier to Kiro itself
tests/{unit,properties,e2e}
scripts/hooks/        hook scripts used by Kiro agent hooks
docs/                 contract, write-up outline, real-vs-simulated table, demo script, checklist, build log
_reference/             earlier prototype, DESIGN REFERENCE ONLY. Not shipped (git-ignored), never copy code from it. Build everything from scratch in this workspace.
.kiro/                steering, specs, settings (never add to .gitignore)
```
Boundaries: `apps/*` depend on `bones`; `bones` never depends on `apps/*`; the two apps never import each other. Each app must run on its own with one command and a README.
