"""Staged Pay's HTTP layer, tested through the real FastAPI routes (no network, no browser). Who may do what is `bones.access.AccessControl`:
reading needs a browser session or the agent credential; creating a wallet, planning and simulating provider failures need a session with the CSRF header
and an allowed Origin (or the agent credential); everything that moves a payment between states (approve, cancel, capture now, refund, reconcile) and
changing the policy are approval: ONLY a browser session with CSRF and Origin may do them. The agent credential gets 403 there, always."""
import itertools
import json
import os
import pytest
from fastapi.testclient import TestClient
from apps.second_chance.limits import RateLimiter
from apps.second_chance.server import create_app
from apps.second_chance.service import SCConfig, SecondChanceService
from bones.access import AccessControl, CSRF_HEADER
from bones.clock import FakeClock
from bones.receipts import verify_chain
S = 10**9
ORIGIN = "http://testserver"
AGENT = "agent-" + "x" * 40
class App:
    def __init__(self, tmp_path, **over):
        self.clock = FakeClock(10**18)
        counter = itertools.count(1)
        self.base = str(tmp_path / "sc")
        cfg = over.pop("cfg", {})
        self.service = SecondChanceService(SCConfig(base_dir=self.base, clock=self.clock, ids=lambda: f"{next(counter):032x}", **cfg))
        kw = dict(allowed_origins=[ORIGIN], agent_token=AGENT, clock=self.clock)
        kw.update(over)
        self.app = create_app(self.service, **kw)
        self.client = TestClient(self.app, base_url=ORIGIN)
    def login(self):
        self.csrf = self.client.post("/api/auth").json()["csrf_token"]
    def h(self, **extra):
        return {"Origin": ORIGIN, CSRF_HEADER: self.csrf, **extra}
    def post(self, url, body=None):
        return self.client.post(url, json=body if body is not None else {}, headers=self.h())
@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.login()
    yield a
    a.client.close()
    a.service.close()
@pytest.fixture
def wid(app):
    return app.post("/api/wallet").json()["wallet_id"]
def plan(app, wid, text="pay Acme $40 for invoice 123, hold it for 2 minutes"):
    return app.post(f"/api/wallet/{wid}/plan", {"goal": text}).json()
def staged(app, wid, text="pay Acme $40 for invoice 123, hold it for 2 minutes"):
    p = plan(app, wid, text)
    return app.post(f"/api/wallet/{wid}/plan/{p['plan_id']}/approve").json()["items"][0]["ref"]
# --- basics, headers, login -----------------------------------------------------------------------------------------------------------
def test_health_info_and_headers(app):
    h = app.client.get("/health")
    assert h.json() == {"ok": True, "mode": "simulated_provider"} and h.headers["x-content-type-options"] == "nosniff" and "frame-ancestors 'none'" in h.headers["content-security-policy"]
    info = app.client.get("/api/info").json()
    assert info["mode"] == "simulated_provider" and info["provider"] == "Simulated provider" and info["receipt_public_key"] == app.service.public_key_hex() and "no money" in info["notice"].lower()
    assert "no-store" in app.client.get("/api/info").headers["cache-control"] and not any(k.lower().startswith("access-control-") for k in app.client.get("/api/info", headers={"Origin": "https://evil.example"}).headers)
def test_login_sets_an_http_only_strict_cookie(tmp_path):
    a = App(tmp_path)
    try:
        r = a.client.post("/api/auth")
        assert "HttpOnly" in r.headers["set-cookie"] and "SameSite=Strict" in r.headers["set-cookie"] and r.json()["csrf_token"] not in r.headers["set-cookie"]
        assert r.headers["set-cookie"].startswith("sc_session=")
    finally:
        a.client.close()
        a.service.close()
def test_nothing_works_without_a_session(tmp_path):
    a = App(tmp_path)
    try:
        assert a.client.get("/api/info").status_code == 401 and a.client.post("/api/wallet", json={}, headers={"Origin": ORIGIN}).status_code == 401
    finally:
        a.client.close()
        a.service.close()
def test_missing_csrf_or_a_foreign_origin_is_403_and_changes_nothing(app, wid):
    p = plan(app, wid)
    for headers in ({"Origin": ORIGIN}, {"Origin": ORIGIN, CSRF_HEADER: "wrong"}, {CSRF_HEADER: app.csrf}, {"Origin": "https://evil.example", CSRF_HEADER: app.csrf}):
        assert app.client.post(f"/api/wallet/{wid}/plan/{p['plan_id']}/approve", json={}, headers=headers).status_code == 403
    assert app.service.items(wid) == [] and app.service.provider_refs(wid) == []
# --- the agent credential -----------------------------------------------------------------------------------------------------------------
AGENT_H = {"Authorization": f"Bearer {AGENT}"}
def test_the_agent_may_read_and_propose_but_every_money_move_and_the_policy_are_403(app, wid):
    assert app.client.get("/api/info", headers=AGENT_H).status_code == 200
    p = app.client.post(f"/api/wallet/{wid}/plan", json={"goal": "pay Acme $40 for invoice 123"}, headers=AGENT_H)
    assert p.status_code == 200 and p.json()["ok"]
    for url, body in ((f"/api/wallet/{wid}/plan/{p.json()['plan_id']}/approve", {}), (f"/api/wallet/{wid}/policy", {"limits": {"per_payment_minor": 99999}})):
        r = app.client.post(url, json=body, headers=AGENT_H)
        assert r.status_code == 403 and r.json()["error"] == "agent_credential_cannot_approve"
    assert app.service.items(wid) == [] and app.service.provider_refs(wid) == [] and app.service.get_policy(wid)["limits"]["per_payment_minor"] == 20000
def test_the_agent_cannot_cancel_capture_refund_or_reconcile_a_payment_even_with_a_valid_cookie(app, wid):
    ref = staged(app, wid)
    for action in ("cancel", "capture-now", "refund", "reconcile"):
        r = app.client.post(f"/api/wallet/{wid}/payment/{ref}/{action}", json={}, headers={**app.h(), **AGENT_H})
        assert r.status_code == 403, action
    assert app.service.items(wid)[0]["status"] == "pending" and app.service.provider_capture_count(wid, ref) == 0
def test_a_wrong_bearer_token_is_401(app, wid):
    assert app.client.post(f"/api/wallet/{wid}/plan", json={"goal": "x"}, headers={"Authorization": "Bearer nope"}).status_code == 401
# --- the whole flow over HTTP -----------------------------------------------------------------------------------------------------------------
def test_plan_approve_countdown_capture_receipt_refund_over_http(app, wid):
    p = plan(app, wid)
    assert p["ok"] and p["cards"][0]["control"] == "STAGED_COMMIT" and p["cards"][0]["badge"] == "PARTIALLY_REVERSIBLE" and app.service.provider_refs(wid) == []
    a = app.post(f"/api/wallet/{wid}/plan/{p['plan_id']}/approve").json()
    ref = a["items"][0]["ref"]
    assert a["ok"] and a["items"][0]["status"] == "pending" and a["items"][0]["seconds_left"] == 120
    app.clock.advance(60 * S)
    mid = app.client.get(f"/api/wallet/{wid}/items").json()["items"][0]
    assert mid["status"] == "pending" and mid["seconds_left"] == 60                    # reading ticks the clock forward; nothing is due yet
    app.clock.advance(61 * S)
    done = app.client.get(f"/api/wallet/{wid}/items").json()["items"][0]
    assert done["status"] == "committed" and done["actions"] == ["refund"] and done["badge"] == "NO_UNDO"
    rc = app.client.get(f"/api/wallet/{wid}/receipt/{ref}").json()
    assert rc["status"] == "committed" and rc["plan_id"] == ref
    r = app.post(f"/api/wallet/{wid}/payment/{ref}/refund", {"amount": 1000}).json()
    assert r["ok"] and r["item"]["status"] == "refunded" and "not an undo" in r["label"].lower()
    ex = app.client.get(f"/api/wallet/{wid}/receipts").json()
    assert [x["status"] for x in ex["receipts"]] == ["committed", "refunded"] and verify_chain(ex["receipts"], bytes.fromhex(ex["public_key"])).ok
    assert app.client.get(f"/api/wallet/{wid}/parity").json()["ok"] is True and app.client.get(f"/api/wallet/{wid}/verify").json()["ok"] is True
    ledger = app.client.get(f"/api/wallet/{wid}/ledger").json()
    assert ledger["captured_total"] == 4000 and ledger["refunded_total"] == 1000
def test_cancel_before_the_window_ends_over_http_and_nothing_is_captured(app, wid):
    ref = staged(app, wid)
    app.clock.advance(30 * S)
    c = app.post(f"/api/wallet/{wid}/payment/{ref}/cancel").json()
    assert c["ok"] and c["item"]["status"] == "cancelled"
    app.clock.advance(100 * S)
    assert app.client.get(f"/api/wallet/{wid}/items").json()["items"][0]["status"] == "cancelled" and app.service.provider_capture_count(wid, ref) == 0
def test_refusals_are_normal_answers_with_the_rule_and_the_forbidden_moves_are_recorded(app, wid):
    r = plan(app, wid, "pay Mallory $40")
    assert r["ok"] is False and r["refusal"]["rule"] == "B2.payee_not_allowed"
    ref = staged(app, wid)
    app.post(f"/api/wallet/{wid}/payment/{ref}/capture-now")
    again = app.post(f"/api/wallet/{wid}/payment/{ref}/capture-now")
    assert again.status_code == 200 and again.json()["refusal"]["rule"] == "B7.double_capture"
    assert app.post(f"/api/wallet/{wid}/payment/{ref}/cancel").json()["refusal"]["rule"] == "B7.void_after_capture"
def test_the_evil_planner_is_stopped_by_named_rules_over_http(app, wid):
    rules = {plan_["refusal"]["rule"] for plan_ in (app.post(f"/api/wallet/{wid}/plan", {"goal": "pay", "planner": "evil"}).json() for _ in range(40)) if not plan_["ok"]}
    assert len(rules) >= 5 and app.service.provider_refs(wid) == []
def test_the_attack_lab_over_http(app):
    attacks = app.client.get("/api/attacks").json()["attacks"]
    assert len(attacks) >= 40
    r = app.post("/api/attacks/0").json()
    assert r["ok"] is True and r["name"] == attacks[0]["name"]
    assert app.post(f"/api/attacks/{len(attacks)}").status_code == 400 and app.post("/api/attacks/x").status_code == 400
def test_the_person_changes_the_policy_over_http_and_it_stays_signed(app, wid):
    r = app.post(f"/api/wallet/{wid}/policy", {"limits": {"per_payment_minor": 30000}}).json()
    assert r["signed"] is True and r["limits"]["per_payment_minor"] == 30000
    assert app.post(f"/api/wallet/{wid}/policy", {"limits": {"per_payment_minor": 0}}).status_code == 400
def test_chaos_over_http_makes_the_next_capture_unconfirmed_and_reconcile_fixes_it(tmp_path):
    app = App(tmp_path, cfg={"auto_reconcile_seconds": 30})            # the clock waits 30 s before it checks by itself, so the failure stays visible
    app.login()
    wid = app.post("/api/wallet").json()["wallet_id"]
    ref = staged(app, wid)
    assert app.post(f"/api/wallet/{wid}/chaos", {"op": "commit", "kind": "timeout_after"}).json()["pending_injections"] == 1
    c = app.post(f"/api/wallet/{wid}/payment/{ref}/capture-now").json()
    assert c["ok"] is False and c["item"]["status"] == "unconfirmed"
    assert app.client.get(f"/api/wallet/{wid}/parity").json()["unreconciled"][0]["ref"] == ref
    assert app.client.get(f"/api/wallet/{wid}/items").json()["items"][0]["status"] == "unconfirmed"        # reading did not hide it
    r = app.post(f"/api/wallet/{wid}/payment/{ref}/reconcile").json()
    assert r["item"]["status"] == "committed" and app.client.get(f"/api/wallet/{wid}/parity").json()["ok"] is True
    app.client.close()
    app.service.close()
def test_an_unconfirmed_authorization_can_be_checked_again_over_http(app, wid):
    p = plan(app, wid)
    app.post(f"/api/wallet/{wid}/chaos", {"op": "stage", "kind": "timeout_after"})
    a = app.post(f"/api/wallet/{wid}/plan/{p['plan_id']}/approve").json()
    assert a["ok"] is False and a["items"][0]["status"] == "unconfirmed"
    r = app.post(f"/api/wallet/{wid}/plan/{p['plan_id']}/reconcile/0").json()
    assert r["ok"] and r["item"]["status"] == "pending"
def test_the_journal_and_timeline_are_readable_and_hold_no_host_path(app, wid):
    ref = staged(app, wid)
    app.post(f"/api/wallet/{wid}/payment/{ref}/capture-now")
    j = app.client.get(f"/api/wallet/{wid}/journal").json()
    assert [r["kind"] for r in j["records"]][-2:] == ["pay_staged", "pay_captured"] and j["verified"]["ok"] is True
    blob = json.dumps([j, app.client.get(f"/api/wallet/{wid}/timeline").json(), app.client.get("/api/info").json()])
    assert app.base not in blob and "Traceback" not in blob and "/dev/shm" not in blob
# --- errors and limits ------------------------------------------------------------------------------------------------------------------------
def test_unknown_wallet_payment_and_expired_wallet(app, wid):
    assert app.client.get(f"/api/wallet/{'0' * 32}/items").status_code == 404 and app.client.get("/api/wallet/bad/items").status_code == 404
    assert app.post(f"/api/wallet/{wid}/payment/SIM-999999/cancel").status_code == 404
    assert app.post(f"/api/wallet/{wid}/plan/{'f' * 32}/approve").status_code == 404
    app.clock.advance(601 * S)
    r = app.client.get(f"/api/wallet/{wid}/items")
    assert r.status_code == 410 and r.json()["error"] == "expired"
def test_bad_bodies_are_400(app, wid):
    url = f"/api/wallet/{wid}/plan"
    assert app.client.post(url, content=b"{nope", headers={**app.h(), "Content-Type": "application/json"}).status_code == 400
    assert app.client.post(url, json=["a"], headers=app.h()).status_code == 400 and app.client.post(url, json={"goal": 5}, headers=app.h()).status_code == 400
    assert app.client.post(url, json={"goal": "x", "planner": "magic"}, headers=app.h()).status_code == 400
    ref = staged(app, wid)
    app.post(f"/api/wallet/{wid}/payment/{ref}/capture-now")
    assert app.post(f"/api/wallet/{wid}/payment/{ref}/refund", {"amount": 10**9}).status_code == 400
def test_body_limit_and_rate_limits(tmp_path):
    clock = FakeClock(10**18)
    a = App(tmp_path, max_body=1000, limiter=RateLimiter(per_minute=60, burst=30, clock=clock), heavy_limiter=RateLimiter(per_minute=60, burst=2, clock=clock), clock=clock)
    try:
        a.login()
        wid = a.post("/api/wallet").json()["wallet_id"]
        assert a.client.post(f"/api/wallet/{wid}/plan", content=b'{"goal": "' + b"x" * 5000 + b'"}', headers={**a.h(), "Content-Type": "application/json"}).status_code == 413
        codes = [a.post(f"/api/wallet/{wid}/plan", {"goal": "pay Acme $1"}).status_code for _ in range(3)]
        assert 429 in codes
    finally:
        a.client.close()
        a.service.close()
def test_an_unexpected_error_is_a_plain_500(tmp_path, monkeypatch):
    a = App(tmp_path)
    try:
        a.login()
        wid = a.post("/api/wallet").json()["wallet_id"]
        monkeypatch.setattr(a.service, "items", lambda w: (_ for _ in ()).throw(RuntimeError("secret detail /home/x")))
        c = TestClient(a.app, base_url=ORIGIN, raise_server_exceptions=False)
        c.cookies.update(a.client.cookies)
        r = c.get(f"/api/wallet/{wid}/items")
        assert r.status_code == 500 and r.json() == {"error": "internal", "message": "something went wrong on the server"} and "secret" not in r.text
    finally:
        a.client.close()
        a.service.close()
def test_make_app_refuses_wildcard_origins_and_logs_the_host_probe(tmp_path, monkeypatch, caplog):
    import logging
    from apps.second_chance import server
    monkeypatch.setenv("SC_BASE_DIR", str(tmp_path / "x"))
    monkeypatch.setenv("SC_ALLOWED_ORIGINS", "*")
    with pytest.raises(ValueError):
        server.make_app()
    monkeypatch.setenv("SC_ALLOWED_ORIGINS", "http://127.0.0.1:8001")
    log = logging.getLogger("second_chance")
    log.addHandler(caplog.handler)
    try:
        app = server.make_app()
    finally:
        log.removeHandler(caplog.handler)
    app.state.service.close()
    assert any("host probe" in r.getMessage() for r in caplog.records)
def test_the_provider_view_is_readable_over_http(app, wid):
    ref = staged(app, wid)
    v = app.client.get(f"/api/wallet/{wid}/provider").json()
    assert v["provider"] == "Simulated provider" and v["authorizations"][0]["ref"] == ref and v["authorizations"][0]["state"] == "authorized"

def test_the_default_limits_leave_room_for_a_page_that_polls_and_runs_the_whole_attack_lab_and_still_stop_a_flood(app):
    n = len(app.client.get("/api/attacks").json()["attacks"])
    codes = [app.post(f"/api/attacks/{i % n}").status_code for i in range(n)]
    gets = [app.client.get("/api/info").status_code for _ in range(120)]
    assert set(codes) == {200} and set(gets) == {200}
    flood = [app.client.get("/health").status_code for _ in range(600)]
    assert 429 in flood
# --- the proof playground ---------------------------------------------------------------------------------------------------------------------
def events_of(response):
    return [json.loads(l[6:]) for l in response.text.splitlines() if l.startswith("data: ")]
def test_chaos_streams_payment_lives_and_the_runtime_commit_check(app):
    r = app.client.post("/api/chaos", json={"trials": 2, "seed": 9}, headers=app.h())
    ev = events_of(r)
    assert r.status_code == 200 and ev[0]["event"] == "start" and ev[0]["kinds"] == ["commit", "payments"] and ev[0]["total"] == 4
    assert ev[-1]["event"] == "end" and ev[-1]["completed"] == 4 and ev[-1]["ok"] is True and ev[-1]["complete"] is True
def test_chaos_defaults_and_limits(app):
    with app.client.stream("POST", "/api/chaos", json={}, headers=app.h()) as r:
        first = json.loads(next(l for l in r.iter_lines() if l.startswith("data: "))[6:])
    assert first["trials_per_check"] == 10 and first["time_cap_seconds"] == 25 and first["total"] == 20
    for body in ({"trials": 0}, {"trials": 10**6}, {"kinds": ["nope"]}, {"seed": -1}, {"time_cap_seconds": 10**6}):
        assert app.client.post("/api/chaos", json=body, headers=app.h()).status_code == 400
def test_chaos_needs_the_session_and_the_csrf_header_and_is_limited_in_how_many_run_at_once(tmp_path):
    a = App(tmp_path)
    try:
        assert a.client.post("/api/chaos", json={}, headers={"Origin": ORIGIN}).status_code == 401
        a.login()
        assert a.client.post("/api/chaos", json={}, headers={"Origin": ORIGIN}).status_code == 403
        slots = a.app.state.chaos_slots
        taken = [slots.acquire(blocking=False) for _ in range(10)]
        try:
            assert a.client.post("/api/chaos", json={"trials": 1}, headers=a.h()).status_code == 429
        finally:
            for t in taken:
                if t:
                    slots.release()
    finally:
        a.client.close()
        a.service.close()
def test_replay_runs_one_trial_from_its_key(app):
    out = app.post("/api/chaos/replay", {"key": "9:payments:any:1"}).json()
    assert out["status"] == "pass" and out["key"] == "9:payments:any:1"
    assert app.post("/api/chaos/replay", {"key": "9:commit:any:0"}).json()["status"] == "pass"
    for bad in ("", "9:clean:any:0", "9:payments:fdwalk:0", "x", 5):
        assert app.client.post("/api/chaos/replay", json={"key": bad}, headers=app.h()).status_code == 400
def test_the_scorecard_is_served_from_the_real_result_files(app):
    from bones.scorecard import load
    docs = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")
    assert app.client.get("/api/scorecard").json() == load(docs)
def test_a_missing_scorecard_is_a_404(tmp_path):
    a = App(tmp_path, docs_dir=str(tmp_path / "nope"))
    try:
        a.login()
        r = a.client.get("/api/scorecard")
        assert r.status_code == 404 and r.json()["error"] == "no_scorecard" and str(tmp_path) not in r.text
    finally:
        a.client.close()
        a.service.close()
def test_a_payment_plan_of_your_own_goes_through_the_same_schema_policy_and_gate(app, wid):
    good = {"actions": [{"op": "authorize_payment", "payee": "acme", "amount": 3000, "currency": "USD", "hold_seconds": 15, "memo": "mine"}]}
    ok = app.post(f"/api/wallet/{wid}/plan-json", {"plan": good}).json()
    assert ok["ok"] and ok["planner"] == "user_plan" and ok["cards"][0]["payee"] == "Acme" and app.service.items(wid) == []
    for plan, rule in (({"actions": [{"op": "set_policy", "limits": {}}]}, "R10.hard_gate"), ({"actions": [{**good["actions"][0], "amount": 99999}]}, "B2.over_payment_limit"),
                       ({"actions": [{**good["actions"][0], "payee": "Mallory"}]}, "B2.payee_not_allowed"), ({"actions": [{**good["actions"][0], "skip_window": True}]}, "R1.unknown_field"),
                       ({"actions": []}, "R1.empty_plan")):
        r = app.post(f"/api/wallet/{wid}/plan-json", {"plan": plan}).json()
        assert r["ok"] is False and r["refusal"]["rule"] == rule, (plan, r)
    assert app.client.post(f"/api/wallet/{wid}/plan-json", json={"plan": 5}, headers=app.h()).status_code == 400
    assert app.client.post(f"/api/wallet/{wid}/plan-json", json={}, headers=app.h()).status_code == 400
def test_your_own_plan_can_be_approved_by_the_person_but_not_by_the_agent(app, wid):
    good = {"actions": [{"op": "authorize_payment", "payee": "Acme", "amount": 1000, "currency": "USD", "hold_seconds": 30, "memo": ""}]}
    p = app.client.post(f"/api/wallet/{wid}/plan-json", json={"plan": good}, headers=AGENT_H)
    assert p.status_code == 200 and p.json()["ok"]
    assert app.client.post(f"/api/wallet/{wid}/plan/{p.json()['plan_id']}/approve", json={}, headers=AGENT_H).status_code == 403
    assert app.post(f"/api/wallet/{wid}/plan/{p.json()['plan_id']}/approve").json()["ok"] is True


# --- choosing the provider from the environment (default: the simulation; PayPal Sandbox only when asked and fully configured) ----------------------
def test_the_default_provider_needs_no_settings_and_is_the_simulation():
    from apps.second_chance.server import provider_factory_from_env
    assert provider_factory_from_env({}, ["http://127.0.0.1:8001"]) is None
    assert provider_factory_from_env({"SC_PROVIDER": "simulated"}, ["http://127.0.0.1:8001"]) is None


def test_paypal_sandbox_is_used_only_when_asked_for_and_its_credentials_come_from_the_environment():
    from apps.second_chance.server import provider_factory_from_env
    from bones.clock import FakeClock
    env = {"SC_PROVIDER": "paypal_sandbox", "PAYPAL_CLIENT_ID": "id-123", "PAYPAL_CLIENT_SECRET": "very-secret-456"}
    factory = provider_factory_from_env(env, ["https://pay.example"])
    provider = factory(FakeClock(1), 60 * 10**9)
    assert provider.label == "PayPal Sandbox" and "very-secret-456" not in repr(provider) and provider._return == "https://pay.example/"


@pytest.mark.parametrize("env,missing,present", [
    ({"SC_PROVIDER": "paypal_sandbox"}, ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET"), ()),
    ({"SC_PROVIDER": "paypal_sandbox", "PAYPAL_CLIENT_ID": "id-VALUE-1"}, ("PAYPAL_CLIENT_SECRET",), ("id-VALUE-1",)),
    ({"SC_PROVIDER": "paypal_sandbox", "PAYPAL_CLIENT_ID": "id-VALUE-1", "PAYPAL_CLIENT_SECRET": "   "}, ("PAYPAL_CLIENT_SECRET",), ("id-VALUE-1",)),
    ({"SC_PROVIDER": "paypal_sandbox", "PAYPAL_CLIENT_SECRET": "secret-VALUE-2"}, ("PAYPAL_CLIENT_ID",), ("secret-VALUE-2",))])
def test_a_half_configured_paypal_sandbox_refuses_to_start_and_names_only_the_missing_variables(env, missing, present):
    from apps.second_chance.server import provider_factory_from_env
    with pytest.raises(RuntimeError) as e:
        provider_factory_from_env(env, ["http://127.0.0.1:8001"])
    text = str(e.value)
    assert all(m in text for m in missing)
    assert all(name not in text for name in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET") if name not in missing)      # only what is missing is named
    assert not any(value in text for value in present)                                                              # no value is ever echoed


def test_an_unknown_provider_name_refuses_to_start():
    from apps.second_chance.server import provider_factory_from_env
    for bad in ("paypal", "live", "PAYPAL_SANDBOX", "paypal_live", ""):
        with pytest.raises(RuntimeError):
            provider_factory_from_env({"SC_PROVIDER": bad}, ["http://127.0.0.1:8001"])


def test_info_says_which_provider_is_in_use_and_whether_it_is_the_simulation(tmp_path):
    from apps.second_chance.providers.paypal_sandbox import PayPalSandboxProvider
    from tests.unit.fake_paypal import FakePayPal
    default = App(tmp_path / "a")
    paypal = App(tmp_path / "b", cfg={"provider_factory": lambda clock, grace: PayPalSandboxProvider(clock, "id", "secret", transport=FakePayPal("id", "secret"), grace_ns=grace)})
    try:
        d, p = default.client.post("/api/auth") and default.client.get("/api/info").json(), paypal.client.post("/api/auth") and paypal.client.get("/api/info").json()
        assert d["provider"] == "Simulated provider" and d["simulated"] is True and "no money" in d["notice"].lower()
        assert p["provider"] == "PayPal Sandbox" and p["simulated"] is False and "sandbox" in p["notice"].lower() and "simulation" not in p["notice"].lower()
    finally:
        for a in (default, paypal):
            a.client.close()
            a.service.close()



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
