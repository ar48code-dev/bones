"""ORBIT's web layer (FastAPI). Thin on purpose: every decision about files is in `service.py` and `bones/`; every decision about WHO may call a
route is `bones.access.AccessControl`.

  read      GET routes            a browser session, or the agent credential
  propose   create, plan, edit    a browser session WITH the CSRF header and an allowed Origin, or the agent credential
  approve   run, undo             a browser session WITH the CSRF header and an allowed Origin. The agent credential gets 403, always.

Also: no CORS, security headers (strict Content-Security-Policy, no inline script), `no-store` on the API, a body size limit, a per-address rate
limit (a tighter one for the routes that do work), errors without stack traces or host paths. Run it: `make orbit`
(`python -m uvicorn apps.orbit.server:make_app --factory`)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import tempfile
import threading
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from bones.access import AccessControl
from bones.chaos import ChaosError, chaos_events, replay
from bones.clock import system_clock
from bones.fuzz import run_trial
from bones.scope import kernel_mode_available
from bones.scorecard import ScorecardError, load as load_scorecard
from bones.skeleton import SkeletonError, load as load_skeleton

from .limits import RateLimiter
from .service import MODE, OrbitConfig, OrbitError, OrbitService

LOG = logging.getLogger("orbit")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DOCS = os.environ.get("ORBIT_DOCS_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")
CHAOS_KINDS = ("clean", "crash", "conflict", "escape", "tamper")
CHAOS_DEFAULTS = {"trials": 10, "time_cap_seconds": 25}
CHAOS_SLOTS = 2
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'; object-src 'none'")
PLANNER_NOTE = ("Rule-based keyword planner (not a language model). It organizes the top level of a folder by file type or by month and refuses "
                "everything else. The rules that keep your files safe sit in the engine, so they hold for any planner.")
MESSAGES = {"no_session": "log in first (reload the page)", "bad_credential": "that credential is not accepted", "csrf": "missing or wrong CSRF token",
            "origin": "this request does not come from an allowed page", "method": "that method is not allowed here",
            "agent_credential_cannot_approve": "the agent credential may read and propose, never approve"}


def _error(status: int, code: str, message: str = "") -> JSONResponse:
    return JSONResponse({"error": code, "message": message or MESSAGES.get(code, code)}, status_code=status)


def create_app(service: OrbitService, *, allowed_origins: list[str], agent_token: str, clock: Callable[[], int] = system_clock,
               access: AccessControl | None = None, limiter: RateLimiter | None = None, heavy_limiter: RateLimiter | None = None,
               max_body: int = 64 * 1024, trust_proxy: bool = False, secure_cookies: bool = False, cleanup_interval: float = 0.0,
               static_dir: str | None = STATIC, docs_dir: str | None = None) -> FastAPI:
    access = access or AccessControl(agent_token, allowed_origins, clock=clock, secure_cookies=secure_cookies, cookie_name="orbit_session")
    limiter = limiter or RateLimiter(per_minute=600, burst=120, clock=clock)
    heavy_limiter = heavy_limiter or RateLimiter(per_minute=180, burst=100, clock=clock)         # room for one 'run all attacks' (66 calls) at once
    stop = threading.Event()

    def lifespan_factory():
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def lifespan(_: FastAPI):
            worker = None
            if cleanup_interval > 0:
                def loop() -> None:
                    while not stop.wait(cleanup_interval):
                        try:
                            service.cleanup()
                        except Exception:
                            LOG.exception("cleanup failed")
                worker = threading.Thread(target=loop, name="orbit-cleanup", daemon=True)
                worker.start()
            yield
            stop.set()
        return lifespan

    app = FastAPI(title="ORBIT (hosted sandbox)", docs_url=None, redoc_url=None, openapi_url=None, telemetry={"tracing": False}, lifespan=lifespan_factory())
    app.state.access = access
    app.state.service = service
    app.state.chaos_slots = threading.BoundedSemaphore(CHAOS_SLOTS)
    docs = docs_dir or DOCS

    # --- middleware: the one registered LAST is the outermost, so the headers are added to every answer, including 429 and 413 -----------
    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.client.host if request.client else "unknown"
        if trust_proxy and request.headers.get("x-forwarded-for"):
            host = request.headers["x-forwarded-for"].split(",")[-1].strip() or host      # the LAST hop is the one our own proxy added
        heavy = request.method == "POST" and request.url.path.startswith(("/api/sandbox", "/api/attacks", "/api/chaos"))
        for lim in ((limiter, heavy_limiter) if heavy else (limiter,)):
            ok, wait = lim.allow(host)
            if not ok:
                r = _error(429, "rate_limited", "too many requests; slow down")
                r.headers["Retry-After"] = str(wait)
                return r
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > max_body):
            return _error(413, "too_large", f"the request body is larger than {max_body} bytes")
        return await call_next(request)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        if request.url.path.startswith(("/api", "/health")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(OrbitError)
    async def orbit_error(_: Request, exc: OrbitError):
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        LOG.error("unexpected error in a request: %s", type(exc).__name__, exc_info=exc)
        return _error(500, "internal", "something went wrong on the server")

    # --- helpers -------------------------------------------------------------------------------------------------------------------
    def authorize(request: Request, route: str) -> JSONResponse | None:
        decision = access.check(route, request.method, dict(request.headers), dict(request.cookies))
        if decision.status == 200:
            return None
        return _error(decision.status, decision.reason)

    async def body_of(request: Request) -> dict[str, Any]:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > max_body:
                raise OrbitError("too_large", f"the request body is larger than {max_body} bytes", 413)
        if not raw:
            return {}
        try:
            value = json.loads(bytes(raw))
        except (ValueError, UnicodeDecodeError):
            raise OrbitError("bad_request", "the body is not valid JSON") from None
        if not isinstance(value, dict):
            raise OrbitError("bad_request", "the body must be a JSON object")
        return value

    # --- public ----------------------------------------------------------------------------------------------------------------------
    @app.get("/health")
    async def health():
        return {"ok": True, "mode": MODE}

    @app.post("/api/auth")
    async def auth():
        session = access.open_session()
        response = JSONResponse({"csrf_token": session.csrf_token, "mode": MODE})
        response.headers["Set-Cookie"] = access.cookie_header(session)
        return response

    # --- read --------------------------------------------------------------------------------------------------------------------------
    @app.get("/api/info")
    async def info(request: Request):
        denied = authorize(request, "read")
        if denied:
            return denied
        return {"mode": MODE, "limits": service.limits(), "receipt_public_key": service.public_key_hex(), "planner": PLANNER_NOTE,
                "host": service.host_probe()}

    @app.get("/api/sandbox/{sandbox_id}/tree")
    async def tree(request: Request, sandbox_id: str):
        return authorize(request, "read") or await run_in_threadpool(service.list_tree, sandbox_id)

    @app.get("/api/sandbox/{sandbox_id}/timeline")
    async def timeline(request: Request, sandbox_id: str):
        return authorize(request, "read") or await run_in_threadpool(service.timeline, sandbox_id)

    @app.get("/api/sandbox/{sandbox_id}/receipt/{plan_id}")
    async def receipt(request: Request, sandbox_id: str, plan_id: str):
        return authorize(request, "read") or await run_in_threadpool(service.receipt, sandbox_id, plan_id)

    @app.get("/api/sandbox/{sandbox_id}")
    async def sandbox_info(request: Request, sandbox_id: str):
        return authorize(request, "read") or await run_in_threadpool(service.sandbox_info, sandbox_id)

    @app.get("/api/sandbox/{sandbox_id}/events/{plan_id}")
    async def events(request: Request, sandbox_id: str, plan_id: str):
        denied = authorize(request, "read")
        if denied:
            return denied
        found = await run_in_threadpool(service.events, sandbox_id, plan_id)

        async def stream():
            for event in found:
                yield f"data: {json.dumps(event)}\n\n"
                await asyncio.sleep(0)
            yield "event: end\ndata: {}\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/skeleton")
    async def skeleton(request: Request):
        denied = authorize(request, "read")
        if denied:
            return denied
        try:
            return await run_in_threadpool(load_skeleton, docs)
        except SkeletonError as exc:
            return _error(404, "no_skeleton", str(exc))

    @app.get("/api/scorecard")
    async def scorecard(request: Request):
        denied = authorize(request, "read")
        if denied:
            return denied
        try:
            return await run_in_threadpool(load_scorecard, docs)
        except ScorecardError as exc:
            return _error(404, "no_scorecard", str(exc))

    @app.get("/api/attacks")
    async def attacks(request: Request):
        return authorize(request, "read") or {"attacks": service.attack_list()}

    # --- propose -------------------------------------------------------------------------------------------------------------------------
    @app.post("/api/sandbox")
    async def create(request: Request):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        return await run_in_threadpool(service.create_sandbox, body.get("seed"))

    @app.post("/api/sandbox/{sandbox_id}/plan")
    async def plan(request: Request, sandbox_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        goal = body.get("goal")
        if not isinstance(goal, str):
            raise OrbitError("bad_request", "goal must be text")
        return await run_in_threadpool(service.propose, sandbox_id, goal, body.get("planner", "rules"))

    @app.post("/api/sandbox/{sandbox_id}/plan/{plan_id}/edit")
    async def edit(request: Request, sandbox_id: str, plan_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        return await run_in_threadpool(service.edit, sandbox_id, plan_id, body.get("remove"), body.get("order"))

    @app.post("/api/sandbox/{sandbox_id}/plan-json")
    async def plan_json(request: Request, sandbox_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        if not isinstance(body.get("plan"), dict):
            raise OrbitError("bad_request", "plan must be a JSON object")
        goal = body.get("goal") if isinstance(body.get("goal"), str) and body.get("goal") else "my own plan"
        return await run_in_threadpool(service.propose_plan, sandbox_id, body["plan"], goal)

    def modes_for(kind: str) -> list[str]:
        return ["fdwalk", "kernel"] if kernel_mode_available() else ["fdwalk"]

    @app.post("/api/chaos")
    async def chaos(request: Request):
        """A bounded randomized proof on the real engine in temporary folders, streamed as server-sent events. Failures are listed with their key and never hidden."""
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        slots = app.state.chaos_slots
        if not slots.acquire(blocking=False):
            return _error(429, "busy", "other proof runs are going on; try again in a moment")
        try:
            events = chaos_events(trials=body.get("trials", CHAOS_DEFAULTS["trials"]), seed=body.get("seed", secrets.randbelow(2**31)),
                                  kinds=body.get("kinds", list(CHAOS_KINDS)), modes_for=modes_for,
                                  time_cap_seconds=body.get("time_cap_seconds", CHAOS_DEFAULTS["time_cap_seconds"]), run=run_trial, allowed_kinds=CHAOS_KINDS)
            first = next(events)
        except ChaosError as exc:
            slots.release()
            raise OrbitError("bad_request", str(exc)) from None
        except BaseException:
            slots.release()
            raise

        def stream():
            try:
                yield f"data: {json.dumps(first)}\n\n"
                for event in events:
                    yield f"data: {json.dumps(event)}\n\n"
            finally:
                slots.release()
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/chaos/replay")
    async def chaos_replay(request: Request):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        try:
            return await run_in_threadpool(lambda: replay(body.get("key"), run=run_trial, allowed_kinds=CHAOS_KINDS, modes=("fdwalk", "kernel")))
        except ChaosError as exc:
            raise OrbitError("bad_request", str(exc)) from None

    @app.post("/api/attacks/{index}")
    async def attack(request: Request, index: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        if not index.isdigit():
            raise OrbitError("bad_request", "the attack number must be a whole number")
        return await run_in_threadpool(service.run_attack, int(index))

    # --- approve (the person only) ----------------------------------------------------------------------------------------------------------
    @app.post("/api/sandbox/{sandbox_id}/plan/{plan_id}/run")
    async def run(request: Request, sandbox_id: str, plan_id: str):
        denied = authorize(request, "approve")
        if denied:
            return denied
        body = await body_of(request)
        return await run_in_threadpool(service.run, sandbox_id, plan_id, body.get("confirmed") is True)

    @app.post("/api/sandbox/{sandbox_id}/undo")
    async def undo(request: Request, sandbox_id: str):
        denied = authorize(request, "approve")
        if denied:
            return denied
        body = await body_of(request)
        return await run_in_threadpool(service.undo, sandbox_id, body.get("plan_id"))

    if static_dir and os.path.isdir(static_dir):
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


def make_app() -> FastAPI:
    """The app for `uvicorn --factory`. Settings come from environment variables only; no credentials are needed to run.
      ORBIT_BASE_DIR         where sandboxes live (default: a private folder under the system temp folder)
      ORBIT_ALLOWED_ORIGINS  comma-separated page origins that may change things (default: the local ones)
      BONES_AGENT_TOKEN      optional secret for the agent credential (default: random, so no agent can use it)
      ORBIT_SECURE_COOKIES=1 mark the cookie Secure (use behind https)   ORBIT_TRUST_PROXY=1  read the client address from X-Forwarded-For"""
    if not LOG.handlers:                                      # uvicorn configures only its own loggers; without this the probe line below would be lost
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    base = os.environ.get("ORBIT_BASE_DIR") or os.path.join(tempfile.gettempdir(), f"orbit-{os.getuid()}")
    origins = [o.strip() for o in os.environ.get("ORBIT_ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",") if o.strip()]
    token = os.environ.get("BONES_AGENT_TOKEN") or secrets.token_urlsafe(32)
    service = OrbitService(OrbitConfig(base_dir=base))
    host = service.host_probe()
    LOG.info("orbit host probe: platform=%s machine=%s scope_mode=%s openat2=%s rename_mode=%s renameat2=%s python=%s", host["platform"], host["machine"],
             host["scope_mode"], host["openat2"], host["rename_mode"], host["renameat2"], host["python"])
    return create_app(service, allowed_origins=origins, agent_token=token, secure_cookies=os.environ.get("ORBIT_SECURE_COOKIES") == "1",
                      trust_proxy=os.environ.get("ORBIT_TRUST_PROXY") == "1", cleanup_interval=30.0)
