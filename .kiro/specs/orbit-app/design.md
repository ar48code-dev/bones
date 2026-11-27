# Design: ORBIT

## Layout
`apps/orbit/server.py` (FastAPI), `apps/orbit/static/` (index.html, app.js, style.css), `apps/orbit/seedgen.py` (messy folder generator), `apps/orbit/README.md` (own run instructions).

## API (JSON)
- `POST /api/session` -> `{session_id, mode}` (hosted mode creates a sandbox folder with a generated messy Downloads: mixed types, duplicates, odd names, nested folders, symlinks).
- `POST /api/plan` `{session_id, intent, planner: "rules"|"evil"}` -> `{plan, summary, class, rejected_steps[]}`.
- `POST /api/plan/{id}/edit` `{remove[], reorder[]}` -> updated plan and summary.
- `POST /api/plan/{id}/run` -> `{receipt, timeline}` (streams progress via server-sent events).
- `POST /api/undo/{plan_id}` -> `{results[], e3_verified, conflicts[]}`.
- `GET /api/timeline?session_id=` ; `GET /api/receipt/{plan_id}` ; `GET /api/diagnose` (local mode) ; `GET /health`.

## UI screens
1. Welcome/trust model (60-second teach: plan -> diff -> approve -> receipt -> undo).
2. Workspace: left = goal box + examples; center = plan diff (before -> after tree, grouped); right = risk badges, policy, timeline.
3. Result: "What just happened", Undo button, receipt download.
4. Diagnose view. 5. Evil planner panel (toggle, shows rejections).
Theme: dark, restrained spooky accents (ghost icon for undo, vault drawer), high contrast, reduced-motion respected.

## Planner (RuleBasedOrganizer)
Groups by file type (images, documents, archives, installers, other) and by month for old items; proposes `mkdir` + `move`; never proposes `trash` unless the user's goal says "clean up/delete" and then only to the vault with explicit confirmation. Deterministic; unit-tested.

## Hosted safety
Per-session temp root, caps (e.g., 500 files, 20 MB, 10 min), rate limit per IP, cleanup job, no credentials needed, CORS locked, request size limits.

## Testing
Unit: planner outputs, summary grouping. Properties: reuse P1-P7 through the API with generated trees. E2E: create session -> plan -> run -> undo -> verify E3 via the proof endpoint. Accessibility smoke check.
