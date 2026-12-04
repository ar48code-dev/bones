"""Staged Pay's web layer (FastAPI). Thin on purpose: every decision about a payment is in `service.py`, `rules.py` and `bones/`; every decision about
WHO may call a route is `bones.access.AccessControl`.

  read      GET routes                                    a browser session, or the agent credential
  propose   create a wallet, plan, simulate failures      a browser session WITH the CSRF header and an allowed Origin, or the agent credential
  approve   approve, cancel, capture now, refund,
            reconcile, change the policy                   a browser session WITH the CSRF header and an allowed Origin. The agent credential gets 403, always.

Reading a wallet first lets time move forward for its payments (`service.tick`), and a background thread does the same every second, so a window that
ends is captured exactly once even when nobody is looking. The provider is a SIMULATION: no money moves. Run it: `make second-chance`."""
from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from bones.access import AccessControl
from bones.chaos import ChaosError, chaos_events, replay
from bones.clock import system_clock
from bones.scorecard import ScorecardError, load as load_scorecard
from bones.skeleton import SkeletonError, load as load_skeleton

from . import chaos as sc_chaos
from .limits import RateLimiter
from .providers.paypal_sandbox import PayPalSandboxProvider
from .service import MODE, NOTICE, SCConfig, SCError, SecondChanceService

LOG = logging.getLogger("second_chance")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DOCS = os.environ.get("SC_DOCS_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")
CHAOS_DEFAULTS = {"trials": 10, "time_cap_seconds": 25}
CHAOS_SLOTS = 2
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'; object-src 'none'")
PLANNER_NOTE = ("Rule-based keyword planner (not a language model). It reads one payment at a time: who, how much, why and how long to hold it. It cannot change "
                "limits, lists or windows. What is ALLOWED is decided by the signed policy, not by the planner.")
MESSAGES = {"no_session": "log in first (reload the page)", "bad_credential": "that credential is not accepted", "csrf": "missing or wrong CSRF token",
            "origin": "this request does not come from an allowed page", "method": "that method is not allowed here",
            "agent_credential_cannot_approve": "the agent credential may read and propose, never approve or move a payment"}


def _error(status: int, code: str, message: str = "") -> JSONResponse:
    return JSONResponse({"error": code, "message": message or MESSAGES.get(code, code)}, status_code=status)


def create_app(service: SecondChanceService, *, allowed_origins: list[str], agent_token: str, clock: Callable[[], int] = system_clock,
               access: AccessControl | None = None, limiter: RateLimiter | None = None, heavy_limiter: RateLimiter | None = None,
               max_body: int = 64 * 1024, trust_proxy: bool = False, secure_cookies: bool = False, tick_interval: float = 0.0,
               static_dir: str | None = STATIC, docs_dir: str | None = None) -> FastAPI:
    access = access or AccessControl(agent_token, allowed_origins, clock=clock, secure_cookies=secure_cookies, cookie_name="sc_session")
    limiter = limiter or RateLimiter(per_minute=1800, burst=300, clock=clock)            # a page polls a few times a second; room for that and a full attack-lab run
    heavy_limiter = heavy_limiter or RateLimiter(per_minute=600, burst=200, clock=clock)
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if tick_interval > 0:
            def loop() -> None:
                while not stop.wait(tick_interval):
                    try:
                        service.tick()
                        service.cleanup()
                    except Exception:
                        LOG.exception("background tick failed")
            threading.Thread(target=loop, name="sc-tick", daemon=True).start()
        yield
        stop.set()

    app = FastAPI(title="Staged Pay (simulated provider)", docs_url=None, redoc_url=None, openapi_url=None, telemetry={"tracing": False}, lifespan=lifespan)
    app.state.access = access
    app.state.service = service
    app.state.chaos_slots = threading.BoundedSemaphore(CHAOS_SLOTS)
    docs = docs_dir or DOCS

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.client.host if request.client else "unknown"
        if trust_proxy and request.headers.get("x-forwarded-for"):
            host = request.headers["x-forwarded-for"].split(",")[-1].strip() or host
        heavy = request.method == "POST" and request.url.path.startswith(("/api/wallet", "/api/attacks", "/api/chaos"))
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

    @app.exception_handler(SCError)
    async def sc_error(_: Request, exc: SCError):
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        LOG.error("unexpected error in a request: %s", type(exc).__name__, exc_info=exc)
        return _error(500, "internal", "something went wrong on the server")

    def authorize(request: Request, route: str) -> JSONResponse | None:
        decision = access.check(route, request.method, dict(request.headers), dict(request.cookies))
        return None if decision.status == 200 else _error(decision.status, decision.reason)

    async def body_of(request: Request) -> dict[str, Any]:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > max_body:
                raise SCError("too_large", f"the request body is larger than {max_body} bytes", 413)
        if not raw:
            return {}
        try:
            value = json.loads(bytes(raw))
        except (ValueError, UnicodeDecodeError):
            raise SCError("bad_request", "the body is not valid JSON") from None
        if not isinstance(value, dict):
            raise SCError("bad_request", "the body must be a JSON object")
        return value

    def read_route(path: str, method: str, key: str | None = None, settle: bool = True):
        @app.get(path)
        async def handler(request: Request, wallet_id: str):
            denied = authorize(request, "read")
            if denied:
                return denied

            def work() -> Any:
                if settle:
                    service.tick(wallet_id)
                return getattr(service, method)(wallet_id)                     # looked up at call time, so a replaced method is the one that runs
            out = await run_in_threadpool(work)
            return {key: out} if key else out
        handler.__name__ = "read_" + path.strip("/").replace("/", "_").replace("{", "").replace("}", "")
        return handler

    # --- public and read -------------------------------------------------------------------------------------------------------------------
    @app.get("/health")
    async def health():
        return {"ok": True, "mode": MODE}

    @app.post("/api/auth")
    async def auth():
        session = access.open_session()
        response = JSONResponse({"csrf_token": session.csrf_token, "mode": MODE})
        response.headers["Set-Cookie"] = access.cookie_header(session)
        return response

    @app.get("/api/info")
    async def info(request: Request):
        denied = authorize(request, "read")
        if denied:
            return denied
        return {"mode": MODE, **service.provider_info(), "limits": service.limits(), "receipt_public_key": service.public_key_hex(),
                "planner": PLANNER_NOTE, "host": service.host_probe()}

    read_route("/api/wallet/{wallet_id}", "wallet_info")
    read_route("/api/wallet/{wallet_id}/items", "items", "items")
    read_route("/api/wallet/{wallet_id}/timeline", "timeline")
    read_route("/api/wallet/{wallet_id}/ledger", "ledger")
    read_route("/api/wallet/{wallet_id}/parity", "parity")
    read_route("/api/wallet/{wallet_id}/receipts", "export_receipts")
    read_route("/api/wallet/{wallet_id}/verify", "verify", settle=False)
    read_route("/api/wallet/{wallet_id}/policy", "get_policy", settle=False)

    @app.get("/api/wallet/{wallet_id}/provider")
    async def provider_view(request: Request, wallet_id: str):
        denied = authorize(request, "read")
        if denied:
            return denied
        return await run_in_threadpool(lambda: {"provider": "Simulated provider", "authorizations": service.provider_view(wallet_id)})

    @app.get("/api/wallet/{wallet_id}/journal")
    async def journal(request: Request, wallet_id: str):
        denied = authorize(request, "read")
        if denied:
            return denied
        return await run_in_threadpool(lambda: {"records": service.journal_records(wallet_id), "verified": service.verify(wallet_id)})

    @app.get("/api/wallet/{wallet_id}/receipt/{ref}")
    async def receipt(request: Request, wallet_id: str, ref: str):
        return authorize(request, "read") or await run_in_threadpool(service.receipt, wallet_id, ref)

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

    # --- propose ------------------------------------------------------------------------------------------------------------------------------
    @app.post("/api/wallet")
    async def create(request: Request):
        denied = authorize(request, "propose")
        return denied or await run_in_threadpool(service.create_wallet)

    @app.post("/api/wallet/{wallet_id}/plan")
    async def plan(request: Request, wallet_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        if not isinstance(body.get("goal"), str):
            raise SCError("bad_request", "goal must be text")
        return await run_in_threadpool(service.propose, wallet_id, body["goal"], body.get("planner", "rules"))

    @app.post("/api/wallet/{wallet_id}/plan-json")
    async def plan_json(request: Request, wallet_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        if not isinstance(body.get("plan"), dict):
            raise SCError("bad_request", "plan must be a JSON object")
        goal = body.get("goal") if isinstance(body.get("goal"), str) and body.get("goal") else "my own plan"
        return await run_in_threadpool(service.propose_plan, wallet_id, body["plan"], goal)

    @app.post("/api/chaos")
    async def chaos(request: Request):
        """A bounded randomized proof (the runtime's commit check and random payment lives on the simulated provider), streamed as server-sent events."""
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        slots = app.state.chaos_slots
        if not slots.acquire(blocking=False):
            return _error(429, "busy", "other proof runs are going on; try again in a moment")
        try:
            events = chaos_events(trials=body.get("trials", CHAOS_DEFAULTS["trials"]), seed=body.get("seed", secrets.randbelow(2**31)),
                                  kinds=body.get("kinds", list(sc_chaos.KINDS)), modes_for=lambda kind: ("any",),
                                  time_cap_seconds=body.get("time_cap_seconds", CHAOS_DEFAULTS["time_cap_seconds"]), run=sc_chaos.run, allowed_kinds=sc_chaos.KINDS)
            first = next(events)
        except ChaosError as exc:
            slots.release()
            raise SCError("bad_request", str(exc)) from None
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
            return await run_in_threadpool(lambda: replay(body.get("key"), run=sc_chaos.run, allowed_kinds=sc_chaos.KINDS, modes=("any",)))
        except ChaosError as exc:
            raise SCError("bad_request", str(exc)) from None

    @app.post("/api/wallet/{wallet_id}/chaos")
    async def chaos(request: Request, wallet_id: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        body = await body_of(request)
        return await run_in_threadpool(service.chaos, wallet_id, body.get("op"), body.get("kind"), body.get("count", 1))

    @app.post("/api/attacks/{index}")
    async def attack(request: Request, index: str):
        denied = authorize(request, "propose")
        if denied:
            return denied
        if not index.isdigit():
            raise SCError("bad_request", "the attack number must be a whole number")
        return await run_in_threadpool(service.run_attack, int(index))

    # --- approve (the person only) ------------------------------------------------------------------------------------------------------------
    def person_route(path: str, fn: Callable[..., Any], uses_body: bool = False):
        @app.post(path)
        async def handler(request: Request, wallet_id: str, ref: str = "", plan_id: str = "", index: str = ""):
            denied = authorize(request, "approve")
            if denied:
                return denied
            body = await body_of(request) if uses_body else {}
            return await run_in_threadpool(fn, wallet_id, ref, plan_id, index, body)
        handler.__name__ = "person_" + path.strip("/").replace("/", "_").replace("{", "").replace("}", "")
        return handler

    person_route("/api/wallet/{wallet_id}/plan/{plan_id}/approve", lambda w, r, p, i, b: service.approve(w, p))
    person_route("/api/wallet/{wallet_id}/plan/{plan_id}/reconcile/{index}", lambda w, r, p, i, b: service.reconcile_stage(w, p, int(i) if i.isdigit() else -1))
    person_route("/api/wallet/{wallet_id}/payment/{ref}/cancel", lambda w, r, p, i, b: service.cancel(w, r))
    person_route("/api/wallet/{wallet_id}/payment/{ref}/capture-now", lambda w, r, p, i, b: service.capture_now(w, r))
    person_route("/api/wallet/{wallet_id}/payment/{ref}/reconcile", lambda w, r, p, i, b: service.reconcile(w, r))
    person_route("/api/wallet/{wallet_id}/payment/{ref}/refund", lambda w, r, p, i, b: service.refund(w, r, b.get("amount")), uses_body=True)
    person_route("/api/wallet/{wallet_id}/policy", lambda w, r, p, i, b: service.set_policy(w, b.get("limits"), b.get("payees"), b.get("currencies")), uses_body=True)

    if static_dir and os.path.isdir(static_dir):
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


def provider_factory_from_env(env: Any, origins: list[str]) -> Callable[[Callable[[], int], int], Any] | None:
    """The payment provider the settings ask for. Default (nothing set, or `simulated`): None, meaning the in-memory simulation.
    `SC_PROVIDER=paypal_sandbox` needs `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET` from the environment and talks to PayPal's SANDBOX only (the provider refuses
    any other host). Anything else, or a missing credential, refuses to start; the message names the missing variables and never a value."""
    name = env.get("SC_PROVIDER", "simulated")
    if name == "simulated":
        return None
    if name != "paypal_sandbox":
        raise RuntimeError("SC_PROVIDER must be 'simulated' or 'paypal_sandbox'")
    missing = [v for v in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET") if not str(env.get(v, "")).strip()]
    if missing:
        raise RuntimeError("SC_PROVIDER=paypal_sandbox needs these environment variables, missing: " + ", ".join(missing))
    client_id, secret, back = env["PAYPAL_CLIENT_ID"].strip(), env["PAYPAL_CLIENT_SECRET"].strip(), origins[0].rstrip("/") + "/"

    def build(clock: Callable[[], int], grace_ns: int) -> Any:
        return PayPalSandboxProvider(clock, client_id, secret, grace_ns=grace_ns, return_url=back, cancel_url=back)
    return build


def make_app() -> FastAPI:
    """The app for `uvicorn --factory`. No credentials are needed or read.
      SC_BASE_DIR            where wallets live (default: a private folder under the system temp folder)
      SC_ALLOWED_ORIGINS     comma-separated page origins that may change things (default: the local ones). Set it to the public URL when hosting.
      BONES_AGENT_TOKEN      optional secret for the agent credential (read and propose only; default: random, so unusable)
      SC_PROVIDER            `simulated` (default) or `paypal_sandbox` (needs PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET in the environment; PayPal's SANDBOX only)
      SC_SECURE_COOKIES=1    mark the cookie Secure (use behind https)    SC_TRUST_PROXY=1   take the client address from the last X-Forwarded-For hop"""
    if not LOG.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    base = os.environ.get("SC_BASE_DIR") or os.path.join(tempfile.gettempdir(), f"second-chance-{os.getuid()}")
    origins = [o.strip() for o in os.environ.get("SC_ALLOWED_ORIGINS", "http://127.0.0.1:8001,http://localhost:8001").split(",") if o.strip()]
    token = os.environ.get("BONES_AGENT_TOKEN") or secrets.token_urlsafe(32)
    factory = provider_factory_from_env(os.environ, origins)
    service = SecondChanceService(SCConfig(base_dir=base, auto_reconcile_seconds=6, provider_factory=factory))
    host = service.host_probe()
    LOG.info("staged pay host probe: platform=%s machine=%s scope_mode=%s rename_mode=%s (provider: %s)", host["platform"], host["machine"], host["scope_mode"], host["rename_mode"],
             "PayPal Sandbox" if factory else "Simulated provider")
    return create_app(service, allowed_origins=origins, agent_token=token, secure_cookies=os.environ.get("SC_SECURE_COOKIES") == "1",
                      trust_proxy=os.environ.get("SC_TRUST_PROXY") == "1", tick_interval=1.0)
