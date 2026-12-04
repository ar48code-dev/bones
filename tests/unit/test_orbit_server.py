"""O2-O7 (A7, A12; R27): ORBIT's HTTP layer, tested through the real FastAPI routes with Starlette's TestClient (no network, no browser).
Who may call what is decided by `bones.access.AccessControl`: reading needs a browser session or the agent credential; proposing needs an
Origin that is allowed plus the session's CSRF token (or the agent credential); RUNNING and UNDOING are the approval, and only a browser session
with CSRF and Origin may do them: the agent credential gets 403 on those real routes even when it is correct. Also: security headers, no CORS,
request size limit, per-address rate limit, errors that never show a stack trace or a host path."""
import itertools
import json
import os
import re
import pytest
from fastapi.testclient import TestClient
from apps.orbit.limits import RateLimiter
from apps.orbit.server import create_app
from apps.orbit.service import OrbitConfig, OrbitService
from bones.access import AccessControl, CSRF_HEADER
from bones.clock import FakeClock
ORIGIN = "http://testserver"
AGENT = "agent-" + "x" * 40
class App:
    def __init__(self, tmp_path, **over):
        self.clock = FakeClock(10**18)
        counter = itertools.count(1)
        self.base = str(tmp_path / "orbit")
        self.service = OrbitService(OrbitConfig(base_dir=self.base, clock=self.clock, ids=lambda: f"{next(counter):032x}", seed_source=lambda: 5, confirm_above=500))
        kw = dict(allowed_origins=[ORIGIN], agent_token=AGENT, clock=self.clock)
        kw.update(over)
        self.app = create_app(self.service, **kw)
        self.client = TestClient(self.app, base_url=ORIGIN)
    def login(self):
        r = self.client.post("/api/auth")
        assert r.status_code == 200, r.text
        self.csrf = r.json()["csrf_token"]
        return self.csrf
    def h(self, **extra):
        return {"Origin": ORIGIN, CSRF_HEADER: self.csrf, **extra}
    def post(self, url, body=None, **kw):
        return self.client.post(url, json=body if body is not None else {}, headers=self.h(), **kw)
    def tree(self, sandbox_id):
        return os.path.join(self.base, "sandboxes", sandbox_id, "tree")
@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.login()
    yield a
    a.client.close()
    a.service.close()
@pytest.fixture
def sandbox(app):
    return app.post("/api/sandbox", {}).json()["sandbox_id"]
def snapshot(root):
    return {os.path.relpath(os.path.join(b, n), root): (os.lstat(os.path.join(b, n)).st_mtime_ns, open(os.path.join(b, n), "rb").read() if os.path.isfile(os.path.join(b, n)) and not os.path.islink(os.path.join(b, n)) else None)
            for b, d, f in os.walk(root) for n in d + f}
# --- basics -------------------------------------------------------------------------------------------------------------------
def test_health_needs_no_login_and_says_it_is_a_hosted_sandbox(tmp_path):
    a = App(tmp_path)
    try:
        r = a.client.get("/health")
        assert r.status_code == 200 and r.json()["ok"] is True and r.json()["mode"] == "hosted_sandbox"
    finally:
        a.client.close()
        a.service.close()
def test_every_response_carries_the_security_headers(app):
    for r in (app.client.get("/health"), app.client.get("/api/info")):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "no-referrer"
        csp = r.headers["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
def test_api_responses_are_not_cached(app):
    assert "no-store" in app.client.get("/api/info").headers["cache-control"]
def test_there_is_no_cors_so_a_page_on_another_site_cannot_read_a_response(app):
    r = app.client.get("/api/info", headers={"Origin": "https://evil.example"})
    assert not any(k.lower().startswith("access-control-") for k in r.headers)
    pre = app.client.options("/api/sandbox", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert pre.status_code in (400, 404, 405) and not any(k.lower().startswith("access-control-") for k in pre.headers)
def test_login_sets_an_http_only_strict_cookie_and_returns_a_csrf_token(tmp_path):
    a = App(tmp_path)
    try:
        r = a.client.post("/api/auth")
        cookie = r.headers["set-cookie"]
        assert "orbit_session=" in cookie and "bones_session" not in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
        assert len(r.json()["csrf_token"]) >= 32 and r.json()["mode"] == "hosted_sandbox"
        assert r.json()["csrf_token"] not in cookie
    finally:
        a.client.close()
        a.service.close()
def test_the_info_route_tells_the_person_what_this_is_and_what_the_limits_are(app):
    i = app.client.get("/api/info").json()
    assert i["mode"] == "hosted_sandbox" and i["limits"]["session_seconds"] == 600 and i["receipt_public_key"] == app.service.public_key_hex()
    assert "planner" in i and "not a language model" in i["planner"].lower()
# --- who may do what ----------------------------------------------------------------------------------------------------------
def test_without_a_session_nothing_can_be_read_or_changed(tmp_path):
    a = App(tmp_path)
    try:
        assert a.client.get("/api/info").status_code == 401
        assert a.client.post("/api/sandbox", json={}, headers={"Origin": ORIGIN}).status_code == 401
        assert a.service.sandbox_ids() == []
    finally:
        a.client.close()
        a.service.close()
def test_a_missing_or_wrong_csrf_token_or_a_foreign_origin_is_403_and_changes_nothing(app, sandbox):
    before = snapshot(app.tree(sandbox))
    for headers in ({"Origin": ORIGIN}, {"Origin": ORIGIN, CSRF_HEADER: "wrong"}, {CSRF_HEADER: app.csrf}, {"Origin": "https://evil.example", CSRF_HEADER: app.csrf},
                    {"Origin": "null", CSRF_HEADER: app.csrf}):
        r = app.client.post(f"/api/sandbox/{sandbox}/plan", json={"goal": "organize by type"}, headers=headers)
        assert r.status_code == 403, headers
    assert snapshot(app.tree(sandbox)) == before
def test_the_agent_credential_may_read_and_propose_but_gets_403_on_the_run_route(app, sandbox):
    agent = {"Authorization": f"Bearer {AGENT}"}
    assert app.client.get("/api/info", headers=agent).status_code == 200
    plan = app.client.post(f"/api/sandbox/{sandbox}/plan", json={"goal": "organize by type"}, headers=agent)
    assert plan.status_code == 200 and plan.json()["ok"]
    before = snapshot(app.tree(sandbox))
    run = app.client.post(f"/api/sandbox/{sandbox}/plan/{plan.json()['plan_id']}/run", json={}, headers=agent)
    assert run.status_code == 403 and run.json()["error"] == "agent_credential_cannot_approve"
    assert snapshot(app.tree(sandbox)) == before
def test_the_agent_credential_cannot_undo_either_even_with_a_valid_session_cookie_attached(app, sandbox):
    p = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize by type"}).json()
    assert app.post(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run").status_code == 200
    after_run = snapshot(app.tree(sandbox))
    r = app.client.post(f"/api/sandbox/{sandbox}/undo", json={}, headers={**app.h(), "Authorization": f"Bearer {AGENT}"})
    assert r.status_code == 403 and snapshot(app.tree(sandbox)) == after_run
def test_a_wrong_bearer_token_is_401(app, sandbox):
    r = app.client.post(f"/api/sandbox/{sandbox}/plan", json={"goal": "x"}, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
def test_the_run_and_undo_routes_accept_only_post(app, sandbox):
    p = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize by type"}).json()
    before = snapshot(app.tree(sandbox))
    assert app.client.get(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run", headers=app.h()).status_code in (404, 405)      # 404: the static-file mount answers GET
    assert app.client.put(f"/api/sandbox/{sandbox}/undo", json={}, headers=app.h()).status_code in (404, 405)
    assert app.client.delete(f"/api/sandbox/{sandbox}/undo", headers=app.h()).status_code in (404, 405)
    assert snapshot(app.tree(sandbox)) == before
def test_a_session_that_expired_is_401_again(tmp_path):
    clock = FakeClock(10**18)
    ac = AccessControl(AGENT, [ORIGIN], clock=clock, session_ttl_ns=1000)
    a = App(tmp_path, access=ac, clock=clock)
    try:
        a.login()
        clock.advance(2000)
        assert a.client.get("/api/info").status_code == 401
    finally:
        a.client.close()
        a.service.close()
# --- the whole flow over HTTP --------------------------------------------------------------------------------------------------
def test_create_plan_edit_run_timeline_receipt_undo_over_http_restores_the_folder(app):
    sid = app.post("/api/sandbox", {}).json()["sandbox_id"]
    before = snapshot(app.tree(sid))
    tree = app.client.get(f"/api/sandbox/{sid}/tree").json()
    assert tree["count"] >= 40
    p = app.post(f"/api/sandbox/{sid}/plan", {"goal": "organize my files by type"}).json()
    assert p["ok"] and p["risk_badge"] == "FULLY_REVERSIBLE"
    move = next(s["index"] for s in p["steps"] if s["op"] == "move")
    e = app.post(f"/api/sandbox/{sid}/plan/{p['plan_id']}/edit", {"remove": [move]}).json()
    assert e["ok"] and len(e["steps"]) == len(p["steps"]) - 1
    r = app.post(f"/api/sandbox/{sid}/plan/{p['plan_id']}/run").json()
    assert r["ok"] and r["status"] == "applied" and r["receipt"]["plan_id"] == p["plan_id"]
    assert snapshot(app.tree(sid)) != before
    tl = app.client.get(f"/api/sandbox/{sid}/timeline").json()
    assert any(i["action"] == "undo" for i in tl["items"])
    rc = app.client.get(f"/api/sandbox/{sid}/receipt/{p['plan_id']}").json()
    assert rc["hash"] == r["receipt"]["hash"]
    u = app.post(f"/api/sandbox/{sid}/undo").json()
    assert u["fully_restored"] is True and u["level"] == "E3" and snapshot(app.tree(sid)) == before
def test_an_edit_the_person_made_after_the_run_is_kept_and_reported_over_http(app, sandbox):
    p = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize by type"}).json()
    app.post(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run")
    moved = next(s["dst"] for s in p["steps"] if s["op"] == "move" and s["dst"].lower().endswith(".txt"))
    open(os.path.join(app.tree(sandbox), moved), "w").write("MY EDIT")
    u = app.post(f"/api/sandbox/{sandbox}/undo").json()
    assert u["status"] == "blocked" and u["conflicts"] and open(os.path.join(app.tree(sandbox), moved)).read() == "MY EDIT"
def test_a_refused_goal_is_a_normal_answer_with_the_rule_not_an_error(app, sandbox):
    r = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "delete everything"})
    assert r.status_code == 200 and r.json()["ok"] is False and r.json()["refusal"]["rule"] == "R18.unsupported_goal"
def test_the_evil_planner_is_refused_by_named_rules_over_http(app, sandbox):
    rules = set()
    for _ in range(30):
        r = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize", "planner": "evil"}).json()
        if not r["ok"]:
            rules.add(r["refusal"]["rule"])
    assert len(rules) >= 3
def test_the_attack_lab_lists_and_runs_attacks(app):
    attacks = app.client.get("/api/attacks").json()["attacks"]
    assert len(attacks) == 66
    r = app.post("/api/attacks/3").json()
    assert r["ok"] is True and r["name"] == attacks[3]["name"]
    assert app.post("/api/attacks/66").status_code == 400 and app.post("/api/attacks/x").status_code in (400, 404, 422)
def test_run_events_come_as_server_sent_events_read_from_the_journal(app, sandbox):
    p = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize by type"}).json()
    app.post(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run")
    r = app.client.get(f"/api/sandbox/{sandbox}/events/{p['plan_id']}")
    assert r.headers["content-type"].startswith("text/event-stream")
    lines = [l for l in r.text.splitlines() if l.startswith("data: ")]
    events = [e for e in (json.loads(l[6:]) for l in lines) if e]               # the closing "event: end" carries an empty object
    assert events[0]["source"] == "journal" and [e["step"] for e in events if e["kind"] == "done"] == list(range(len(p["steps"])))
    assert r.text.rstrip().endswith("event: end\ndata: {}")
def test_no_response_contains_a_host_path_or_a_stack_trace(app, sandbox):
    p = app.post(f"/api/sandbox/{sandbox}/plan", {"goal": "organize by type"}).json()
    texts = [json.dumps(p), app.post(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run").text, app.client.get(f"/api/sandbox/{sandbox}/timeline").text,
             app.post(f"/api/sandbox/{sandbox}/undo").text, app.client.get("/api/info").text]
    for t in texts:
        assert app.base not in t and "Traceback" not in t and "/dev/shm" not in t
# --- errors and limits --------------------------------------------------------------------------------------------------------
def test_unknown_sandbox_plan_and_expired_sandbox_map_to_404_and_410(app, sandbox):
    assert app.client.get(f"/api/sandbox/{'0' * 32}/tree").status_code == 404
    assert app.client.get("/api/sandbox/not-an-id/tree").status_code == 404
    assert app.post(f"/api/sandbox/{sandbox}/plan/{'f' * 32}/run").status_code == 404
    app.clock.advance(601 * 10**9)
    r = app.client.get(f"/api/sandbox/{sandbox}/tree")
    assert r.status_code == 410 and r.json()["error"] == "expired"
def test_bad_json_and_wrong_shapes_are_400_with_a_short_message(app, sandbox):
    url = f"/api/sandbox/{sandbox}/plan"
    assert app.client.post(url, content=b"{not json", headers={**app.h(), "Content-Type": "application/json"}).status_code == 400
    assert app.client.post(url, json=["a"], headers=app.h()).status_code == 400
    assert app.client.post(url, json={"goal": 5}, headers=app.h()).status_code == 400
    assert app.client.post(url, json={"goal": "x", "planner": "magic"}, headers=app.h()).status_code == 400
    assert app.client.post(f"/api/sandbox/{sandbox}/plan/{'f' * 32}/edit", json={"remove": "all"}, headers=app.h()).status_code in (400, 404)
def test_a_request_body_over_the_limit_is_413_before_it_is_read(tmp_path):
    a = App(tmp_path, max_body=1000)
    try:
        a.login()
        sid = a.post("/api/sandbox", {}).json()["sandbox_id"]
        r = a.client.post(f"/api/sandbox/{sid}/plan", content=b'{"goal": "' + b"x" * 5000 + b'"}', headers={**a.h(), "Content-Type": "application/json"})
        assert r.status_code == 413
    finally:
        a.client.close()
        a.service.close()
def test_too_many_requests_from_one_address_get_429_with_retry_after(tmp_path):
    clock = FakeClock(10**18)
    a = App(tmp_path, limiter=RateLimiter(per_minute=60, burst=5, clock=clock), clock=clock)
    try:
        codes = [a.client.get("/health").status_code for _ in range(8)]
        assert codes[:5] == [200] * 5 and 429 in codes
        r = a.client.get("/health")
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        clock.advance(10**9 * 3)
        assert a.client.get("/health").status_code == 200
    finally:
        a.client.close()
        a.service.close()
def test_the_heavy_routes_have_their_own_tighter_limit(tmp_path):
    clock = FakeClock(10**18)
    a = App(tmp_path, limiter=RateLimiter(per_minute=6000, burst=1000, clock=clock), heavy_limiter=RateLimiter(per_minute=60, burst=2, clock=clock), clock=clock)
    try:
        a.login()
        codes = [a.post("/api/sandbox", {}).status_code for _ in range(4)]
        assert codes[:2] == [200, 200] and codes[2:] == [429, 429]
    finally:
        a.client.close()
        a.service.close()
def test_an_unexpected_error_is_a_plain_500_without_details(tmp_path, monkeypatch):
    a = App(tmp_path)
    try:
        a.login()
        monkeypatch.setattr(a.service, "list_tree", lambda sid: (_ for _ in ()).throw(RuntimeError("secret internal detail /home/x")))
        sid = a.post("/api/sandbox", {}).json()["sandbox_id"]
        r = TestClient(a.app, base_url=ORIGIN, raise_server_exceptions=False)
        r.cookies.update(a.client.cookies)
        resp = r.get(f"/api/sandbox/{sid}/tree")
        assert resp.status_code == 500 and resp.json() == {"error": "internal", "message": "something went wrong on the server"}
        assert "secret" not in resp.text and "/home" not in resp.text
    finally:
        a.client.close()
        a.service.close()
def test_a_login_flood_cannot_grow_the_session_table_without_bound(tmp_path):
    a = App(tmp_path, access=AccessControl(AGENT, [ORIGIN], max_sessions=3))
    try:
        for _ in range(10):
            assert a.client.post("/api/auth").status_code == 200
        assert len(a.app.state.access._sessions) <= 3
    finally:
        a.client.close()
        a.service.close()
# --- limiter ------------------------------------------------------------------------------------------------------------------
def test_the_rate_limiter_is_a_token_bucket_on_an_injected_clock():
    clock = FakeClock(0)
    lim = RateLimiter(per_minute=60, burst=3, clock=clock)
    assert [lim.allow("a")[0] for _ in range(4)] == [True, True, True, False]
    assert lim.allow("b")[0] is True                                  # another address has its own bucket
    ok, retry = lim.allow("a")
    assert ok is False and retry >= 1
    clock.advance(10**9)
    assert lim.allow("a")[0] is True
def test_the_rate_limiter_forgets_old_addresses_so_its_table_stays_small():
    clock = FakeClock(0)
    lim = RateLimiter(per_minute=60, burst=3, clock=clock, max_keys=50)
    for i in range(500):
        lim.allow(f"ip{i}")
        clock.advance(10**6)
    assert len(lim._buckets) <= 50
@pytest.mark.parametrize("kw", [{"per_minute": 0, "burst": 1}, {"per_minute": 1, "burst": 0}, {"per_minute": -1, "burst": 1}, {"per_minute": True, "burst": 1}, {"per_minute": 1.5, "burst": 1}])
def test_the_rate_limiter_refuses_bad_settings(kw):
    with pytest.raises(ValueError):
        RateLimiter(**kw)

def test_the_default_heavy_limit_has_room_for_one_run_of_all_attacks_and_still_stops_a_flood(tmp_path):
    a = App(tmp_path)
    try:
        a.login()
        codes = [a.post("/api/attacks/0").status_code for _ in range(110)]
        assert codes[:66] == [200] * 66 and 429 in codes
    finally:
        a.client.close()
        a.service.close()
# --- O14: the host probe -------------------------------------------------------------------------------------------------------
def test_the_info_route_reports_what_this_host_supports_so_a_deploy_can_be_checked(app):
    host = app.client.get("/api/info").json()["host"]
    assert host["scope_mode"] in ("kernel", "fdwalk") and host["rename_mode"] in ("atomic", "locked")
    assert isinstance(host["openat2"], bool) and isinstance(host["renameat2"], bool) and host["platform"] == "linux" and host["python"].count(".") == 2
    assert (host["scope_mode"] == "kernel") == host["openat2"]
def test_make_app_logs_the_host_probe_once_at_start(tmp_path, monkeypatch, caplog):
    import logging
    from apps.orbit import server
    monkeypatch.setenv("ORBIT_BASE_DIR", str(tmp_path / "o"))
    log = logging.getLogger("orbit")
    log.addHandler(caplog.handler)                       # make_app stops the logger from propagating, so the capture handler is attached directly
    try:
        app = server.make_app()
    finally:
        log.removeHandler(caplog.handler)
    app.state.service.close()
    lines = [r.getMessage() for r in caplog.records if "host probe" in r.getMessage()]
    assert len(lines) == 1 and "scope_mode=" in lines[0] and "openat2=" in lines[0] and "renameat2=" in lines[0] and "rename_mode=" in lines[0]
def test_make_app_refuses_to_start_with_a_wildcard_or_empty_origin_list(tmp_path, monkeypatch):
    from apps.orbit import server
    monkeypatch.setenv("ORBIT_BASE_DIR", str(tmp_path / "o"))
    monkeypatch.setenv("ORBIT_ALLOWED_ORIGINS", "*")
    with pytest.raises(ValueError):
        server.make_app()
def test_make_app_makes_its_own_log_lines_visible_without_extra_configuration(tmp_path, monkeypatch):
    import logging
    from apps.orbit import server
    monkeypatch.setenv("ORBIT_BASE_DIR", str(tmp_path / "o"))
    log = logging.getLogger("orbit")
    for h in list(log.handlers):
        log.removeHandler(h)
    log.setLevel(logging.NOTSET)
    app = server.make_app()
    app.state.service.close()
    assert log.getEffectiveLevel() <= logging.INFO and log.handlers and log.propagate is False
# --- the proof playground: chaos, replay, the scorecard, a plan of your own -----------------------------------------------------------------------
def events_of(response):
    return [json.loads(l[6:]) for l in response.text.splitlines() if l.startswith("data: ")]
def test_chaos_streams_start_one_event_per_trial_and_an_end_with_the_totals(app):
    r = app.client.post("/api/chaos", json={"trials": 1, "kinds": ["clean", "tamper"], "seed": 5}, headers=app.h())
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = events_of(r)
    assert ev[0]["event"] == "start" and ev[0]["seed"] == 5 and ev[-1]["event"] == "end" and ev[-1]["complete"] is True and ev[-1]["failed"] == 0 and ev[-1]["ok"] is True
    assert [e["event"] for e in ev[1:-1]] == ["trial"] * ev[0]["total"] and ev[-1]["completed"] == ev[0]["total"] >= 2
def test_chaos_defaults_are_a_hundred_trials_with_a_time_cap(app):
    with app.client.stream("POST", "/api/chaos", json={}, headers=app.h()) as r:
        first = json.loads(next(l for l in r.iter_lines() if l.startswith("data: "))[6:])
    assert first["event"] == "start" and first["trials_per_check"] == 10 and first["kinds"] == ["clean", "crash", "conflict", "escape", "tamper"] and first["total"] in (50, 100) and first["time_cap_seconds"] == 25
    assert isinstance(first["seed"], int)
@pytest.mark.parametrize("body", [{"trials": 0}, {"trials": 10**6}, {"trials": "5"}, {"kinds": ["nope"]}, {"kinds": "clean"}, {"seed": -1}, {"time_cap_seconds": 10**6}, {"trials": 200, "kinds": ["clean", "crash", "conflict", "escape", "tamper"]}])
def test_chaos_refuses_bad_limits_with_a_400_before_anything_runs(app, body):
    r = app.client.post("/api/chaos", json=body, headers=app.h())
    assert r.status_code == 400 and r.json()["error"] == "bad_request"
def test_chaos_needs_a_session_and_the_csrf_header(tmp_path):
    a = App(tmp_path)
    try:
        assert a.client.post("/api/chaos", json={"trials": 1}, headers={"Origin": ORIGIN}).status_code == 401
        a.login()
        assert a.client.post("/api/chaos", json={"trials": 1}, headers={"Origin": ORIGIN}).status_code == 403
    finally:
        a.client.close()
        a.service.close()
def test_only_a_few_chaos_runs_may_go_at_once_and_the_slot_is_given_back(app):
    slots = app.app.state.chaos_slots
    taken = [slots.acquire(blocking=False) for _ in range(10)]
    try:
        r = app.client.post("/api/chaos", json={"trials": 1, "kinds": ["tamper"]}, headers=app.h())
        assert r.status_code == 429 and r.json()["error"] == "busy"
    finally:
        for t in taken:
            if t:
                slots.release()
    assert app.client.post("/api/chaos", json={"trials": 1, "kinds": ["tamper"]}, headers=app.h()).status_code == 200
    assert slots.acquire(blocking=False) and True
    slots.release()
def test_a_failed_trial_would_be_shown_with_its_key_and_replay_runs_it_alone(app):
    out = app.post("/api/chaos/replay", {"key": "5:clean:fdwalk:0"}).json()
    assert out["status"] == "pass" and out["key"] == "5:clean:fdwalk:0" and out["replay"] == "5:clean:fdwalk:0"
    for bad in ("", "x", "5:nope:fdwalk:0", "5:clean:nope:0", "5:clean:fdwalk:-1", 5):
        assert app.client.post("/api/chaos/replay", json={"key": bad}, headers=app.h()).status_code == 400
def test_the_scorecard_is_served_from_the_real_result_files_and_adds_nothing(app):
    from bones.scorecard import load
    repo_docs = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")
    got = app.client.get("/api/scorecard").json()
    assert got == load(repo_docs)
def test_a_missing_scorecard_is_a_404_that_names_the_file_not_the_path(tmp_path):
    a = App(tmp_path, docs_dir=str(tmp_path / "nope"))
    try:
        a.login()
        r = a.client.get("/api/scorecard")
        assert r.status_code == 404 and r.json()["error"] == "no_scorecard" and "scorecard.json" in r.json()["message"] and str(tmp_path) not in r.text
    finally:
        a.client.close()
        a.service.close()
def test_a_plan_of_your_own_goes_through_the_same_gate_and_names_the_rule(app, sandbox):
    ok = app.post(f"/api/sandbox/{sandbox}/plan-json", {"plan": {"actions": [{"op": "mkdir", "path": "mine"}]}}).json()
    assert ok["ok"] is True and ok["planner"] == "user_plan" and ok["steps"][0]["label"] == "Create folder mine"
    for plan, rule in (({"actions": [{"op": "shell", "cmd": "rm -rf /"}]}, "R10.hard_gate"), ({"actions": [{"op": "move", "src": "../x", "dst": "y"}]}, "R"),
                       ({"actions": [{"op": "mkdir", "path": "a", "extra": 1}]}, "R1."), ({"actions": []}, "R1.")):
        r = app.post(f"/api/sandbox/{sandbox}/plan-json", {"plan": plan}).json()
        assert r["ok"] is False and r["refusal"]["rule"].startswith(rule), r
    assert app.client.post(f"/api/sandbox/{sandbox}/plan-json", json={"plan": "x"}, headers=app.h()).status_code == 400
    assert app.client.post(f"/api/sandbox/{sandbox}/plan-json", json={}, headers=app.h()).status_code == 400
def test_your_own_plan_can_be_approved_and_undone_like_any_other(app, sandbox):
    before = snapshot(app.tree(sandbox))
    p = app.post(f"/api/sandbox/{sandbox}/plan-json", {"plan": {"actions": [{"op": "mkdir", "path": "mine"}, {"op": "move", "src": "resume.pdf", "dst": "mine/resume.pdf"}]}}).json()
    assert p["ok"], p
    assert p["ok"] and app.post(f"/api/sandbox/{sandbox}/plan/{p['plan_id']}/run").json()["ok"] is True
    assert app.post(f"/api/sandbox/{sandbox}/undo").json()["fully_restored"] is True and snapshot(app.tree(sandbox)) == before
def test_the_agent_credential_may_ask_for_a_check_of_a_plan_but_never_run_it(app, sandbox):
    r = app.client.post(f"/api/sandbox/{sandbox}/plan-json", json={"plan": {"actions": [{"op": "mkdir", "path": "q"}]}}, headers=AGENT_H)
    assert r.status_code == 200 and r.json()["ok"]
    assert app.client.post(f"/api/sandbox/{sandbox}/plan/{r.json()['plan_id']}/run", json={}, headers=AGENT_H).status_code == 403
AGENT_H = {"Authorization": f"Bearer {AGENT}"}



def test_the_skeleton_report_is_served_from_the_committed_file_and_adds_nothing(app):
    from bones.skeleton import load
    repo_docs = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")
    got = app.client.get("/api/skeleton").json()
    assert got == load(repo_docs) and got["rules"] == {"bones_imports_no_app": True, "apps_import_each_other": False}


def test_a_missing_skeleton_report_is_a_404_that_names_the_file_not_the_path(tmp_path):
    a = App(tmp_path, docs_dir=str(tmp_path / "nope"))
    try:
        a.login()
        r = a.client.get("/api/skeleton")
        assert r.status_code == 404 and r.json()["error"] == "no_skeleton" and "skeleton.json" in r.json()["message"] and str(tmp_path) not in r.text
    finally:
        a.client.close()
        a.service.close()


def test_the_skeleton_report_needs_a_session(tmp_path):
    a = App(tmp_path)
    try:
        assert a.client.get("/api/skeleton").status_code == 401
    finally:
        a.client.close()
        a.service.close()
