# ORBIT: organize files, with a verified undo

ORBIT turns a plain sentence ("organize my files by type") into a short list of steps from a closed set, shows what would move where, runs it only after the person approves, and can undo it with proof. It is the first of two apps built on `bones/`, the runtime that gives every action the control that fits how undoable it is.

**This is the hosted sandbox.** Every visitor gets a generated messy folder on the server (about 60 files, with duplicates, odd names, nested folders, links). Nothing on a visitor's computer is touched, and nothing on the host outside the sandbox folder.

## Run it
```
make orbit                      # http://127.0.0.1:8000
```
or `python -m uvicorn apps.orbit.server:make_app --factory --port 8000`. No credentials are needed or read. Docker: `docker build -t orbit .` then `docker run -p 8000:8000 -e ORBIT_ALLOWED_ORIGINS=http://127.0.0.1:8000 -v orbit-data:/data orbit` (Python 3.11, runs as a non-root user, state in `/data`).

| Environment variable | Meaning |
|---|---|
| `ORBIT_BASE_DIR` | where sandboxes live (default: a private folder under the system temp folder) |
| `ORBIT_ALLOWED_ORIGINS` | comma-separated page origins that may change things, for example `https://orbit.example.org`. **Set it to the public URL when hosting**, or every Approve is refused with 403. A wildcard is refused at start |
| `BONES_AGENT_TOKEN` | optional secret for the agent credential (read and propose only; default: random, so unusable) |
| `ORBIT_SECURE_COOKIES=1` | mark the session cookie `Secure` (use behind https) |
| `ORBIT_TRUST_PROXY=1` | take the client address from the last `X-Forwarded-For` hop (use behind your own proxy, for the rate limit) |
| `PORT` | listening port in the container (default 8000) |

## What a person does
1. **Start** a sandbox (add `?seed=714087926` to the address to get the same folder again). 2. **Say** what to do, or pick an example. 3. **Read the plan**: every step as before and after, grouped, with a badge for how reversible it is. Remove or reorder steps (the plan is checked again after each change). 4. **Approve and run.** A plan of more than 50 steps asks for an extra confirmation. 5. **See** what happened, the signed receipt and the journal events. 6. **Undo**: ORBIT reverses the steps and compares the whole folder with how it was; it says "restored and verified" only when it matches (level E3: files, contents, permissions, modification times). If the person changed a file in between, the change is kept and ORBIT says which step it stopped at.

The page also has **the evil planner**: a planner built to cheat. "Run all attacks" sends all 66 attacks of the corpus (escape the folder, symlink tricks, hostile names, commands, permanent delete, overwrite protected files) through the same gate and engine and shows, per attack, the named rule that stopped it, or that it was applied and then undone to the exact original.

**Break it yourself.** Besides the attack lab: **Write your own plan** (JSON, through the same gate and checks as any planner's plan, with the rule that refuses it named), **Chaos** (a bounded run of the real randomized proof on the real engine in temporary folders: plans applied and undone, a crash in the middle of a plan, an edit after a plan, escape attempts, tampered journals; default 10 trials per check and scope mode, a time cap, live counters, every failure listed with a key that **Replay** runs alone), and `/scorecard.html`, the results of the real proof run and the planted-bug run with their command, seed and commit, the crash model label, the surviving planted bugs (if any) and the list of what is outside the guarantee. The numbers on that page come only from `docs/scorecard.json` and `docs/mutants.json`.

## What is real, and what is not
- **Real:** the BONES engine (schema, simulator, journal, vault, undo, E3 check), approval tokens, signed receipts, the attack lab, the sandbox folders and the restart recovery. Tested through real HTTP routes and in a real headless Chrome.
- **Not AI:** the planner is `RuleBasedOrganizer`, keyword rules. It understands "by type" and "by date" and refuses everything else, including anything about deleting or sending. No language model is connected. The safety rules sit in the engine, so they hold for any planner.
- **Progress events** are the journal's records for the run, read back after it finished, not streamed while it ran.
- **Local mode** (choose your own folders, signed scope policy) is not built. Masking and consent for file contents exist in `bones/` (R19) but ORBIT's planner reads no contents, so there is nothing for them to guard here.
- **Limits:** Linux only; one sandbox lasts 10 minutes; at most 600 items and 20 MB per sandbox, 40 sandboxes at once, 20 runs per sandbox; receipts are tamper-evident, not tamper-proof; the approval secret lives in the server's memory.

## How it is built
- `seedgen.py`: the seeded messy-folder generator (same seed, same folder).
- `service.py`: all the logic, no web framework: sandboxes and caps, propose, edit, run, undo, timeline, receipts, the attack lab, recovery on start.
- `server.py`: FastAPI. Who may call what is `bones.access.AccessControl`: reading needs a browser session or the agent credential; creating and planning need a session, the CSRF header and an allowed Origin; **running and undoing are approval, and the agent credential gets 403 there**. No CORS, strict Content-Security-Policy (no inline script or style), `no-store` on the API, body size limit, per-address rate limits, no stack traces or host paths in answers.
- `limits.py`: the token-bucket rate limiter. `static/`: plain HTML, CSS and JavaScript, no build step, no external request, text only (never markup).
- `POST /api/chaos` (server-sent events; at most 2 runs at once; trials, checks and time are capped), `POST /api/chaos/replay`, `GET /api/scorecard`, `POST /api/sandbox/{id}/plan-json`. `GET /api/info` reports what the host's kernel gives the engine (`openat2` and `renameat2` probed for real) and the same line is logged at start.

## Tests
`tests/unit/test_orbit_*.py` (seed generator, service, HTTP layer, static files, deploy files), `tests/properties/test_orbit_roundtrip_through_the_app.py` (random seeds, goals and edits: run, undo, E3, second undo is a no-op, receipt chain verifies), and `tests/e2e/test_orbit_browser.py` (real headless Chrome through the whole flow, all 66 attacks, no console errors; needs `node` and Chrome). Numbers for each run are in `docs/BUILD_LOG.md`.
