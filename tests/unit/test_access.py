"""T16 (R27): who may call which route.
The human listener accepts approval only from a browser session: a session cookie, a CSRF header equal to the session's token, and an
Origin header that is exactly one of the allowed origins. The agent credential (a bearer token in the MCP server's environment) may read
and propose, and gets 403 on the approve route even when it is correct. Nothing here reads a disk or a clock: the clock and the token
generator are injected."""
import itertools
import pytest
from hypothesis import given, settings, strategies as st
from bones.access import (
    AGENT_ENV, AccessControl, Decision, SESSION_COOKIE, CSRF_HEADER, agent_token_from_env,
)
ORIGIN = "https://bones.example"
AGENT = "a" * 40
def make(now=None, ttl=1000, max_sessions=4, origins=(ORIGIN,)):
    clock = {"t": 0}
    counter = itertools.count(1)
    ac = AccessControl(AGENT, origins, clock=lambda: clock["t"], session_ttl_ns=ttl, max_sessions=max_sessions,
                       token_factory=lambda: f"tok{next(counter):03d}" + "x" * 40)
    return ac, clock
def human(ac, **over):
    s = ac.open_session()
    headers = {"Origin": ORIGIN, CSRF_HEADER: s.csrf_token}
    headers.update(over.pop("headers", {}))
    cookies = {SESSION_COOKIE: s.session_id}
    cookies.update(over.pop("cookies", {}))
    return s, headers, cookies
# --- the approve route -------------------------------------------------------------------------------------------------
def test_a_browser_session_with_csrf_and_origin_may_approve():
    ac, _ = make()
    _, h, c = human(ac)
    d = ac.check("approve", "POST", h, c)
    assert (d.status, d.principal) == (200, "human")
def test_the_agent_credential_gets_403_on_the_approve_route():
    ac, _ = make()
    d = ac.check("approve", "POST", {"Authorization": f"Bearer {AGENT}", "Origin": ORIGIN}, {})
    assert (d.status, d.reason) == (403, "agent_credential_cannot_approve")
    assert d.principal == "agent"
def test_the_agent_credential_gets_403_even_with_a_valid_human_session_attached():
    """An agent that also carries a stolen cookie and CSRF token is still treated as the agent."""
    ac, _ = make()
    _, h, c = human(ac, headers={"Authorization": f"Bearer {AGENT}"})
    assert ac.check("approve", "POST", h, c).status == 403
def test_a_wrong_bearer_token_is_401_and_never_approves():
    ac, _ = make()
    _, h, c = human(ac, headers={"Authorization": "Bearer " + "b" * 40})
    d = ac.check("approve", "POST", h, c)
    assert (d.status, d.principal) == (401, "none")
@pytest.mark.parametrize("auth", ["Basic abc", "Bearer", "Bearer ", "bearer " + AGENT[:-1], AGENT, ""])
def test_a_wrong_or_malformed_authorization_header_is_401_not_the_agent_and_not_the_human(auth):
    ac, _ = make()
    _, h, c = human(ac, headers={"Authorization": auth})
    d = ac.check("approve", "POST", h, c)
    assert (d.status, d.principal, d.reason) == (401, "none", "bad_credential")
def test_no_session_cookie_is_401():
    ac, _ = make()
    s, h, _ = human(ac)
    assert ac.check("approve", "POST", h, {}).status == 401
def test_an_unknown_session_cookie_is_401():
    ac, _ = make()
    _, h, _ = human(ac)
    assert ac.check("approve", "POST", h, {SESSION_COOKIE: "nope"}).status == 401
def test_a_missing_csrf_header_is_403():
    ac, _ = make()
    _, h, c = human(ac)
    del h[CSRF_HEADER]
    assert (ac.check("approve", "POST", h, c).status, ac.check("approve", "POST", h, c).reason) == (403, "csrf")
def test_a_wrong_csrf_header_is_403():
    ac, _ = make()
    _, h, c = human(ac, headers={CSRF_HEADER: "wrong"})
    assert ac.check("approve", "POST", h, c).reason == "csrf"
def test_the_csrf_token_of_another_session_is_403():
    ac, _ = make()
    other = ac.open_session()
    _, h, c = human(ac, headers={CSRF_HEADER: other.csrf_token})
    assert ac.check("approve", "POST", h, c).status == 403
def test_a_missing_origin_is_403():
    ac, _ = make()
    _, h, c = human(ac)
    del h["Origin"]
    assert ac.check("approve", "POST", h, c).reason == "origin"
@pytest.mark.parametrize("origin", [
    "null", "", "https://evil.example", ORIGIN + ".evil.example", ORIGIN + "/", ORIGIN + ":8443", "http://bones.example",
    "https://BONES.example.", "https://bones.example\n", " " + ORIGIN, ORIGIN + " ", "https://evil.example, " + ORIGIN,
])
def test_an_origin_that_is_not_exactly_allowed_is_403(origin):
    ac, _ = make()
    _, h, c = human(ac, headers={"Origin": origin})
    d = ac.check("approve", "POST", h, c)
    assert (d.status, d.reason) == (403, "origin")
def test_origin_matching_ignores_header_name_case_but_not_the_value():
    ac, _ = make()
    s = ac.open_session()
    d = ac.check("approve", "POST", {"origin": ORIGIN, CSRF_HEADER.lower(): s.csrf_token}, {SESSION_COOKIE: s.session_id})
    assert d.status == 200
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH", "post", "Post"])
def test_only_an_upper_case_post_may_approve(method):
    ac, _ = make()
    _, h, c = human(ac)
    assert ac.check("approve", method, h, c).status == 405
def test_the_check_order_is_session_then_origin_then_csrf_and_no_detail_leaks_which_session_ids_exist():
    ac, _ = make()
    s = ac.open_session()
    bad_origin = ac.check("approve", "POST", {"Origin": "https://evil.example", CSRF_HEADER: s.csrf_token}, {SESSION_COOKIE: s.session_id})
    assert bad_origin.reason == "origin"
    unknown = ac.check("approve", "POST", {"Origin": ORIGIN, CSRF_HEADER: "x"}, {SESSION_COOKIE: "zzz"})
    missing = ac.check("approve", "POST", {"Origin": ORIGIN, CSRF_HEADER: "x"}, {})
    assert unknown.reason == missing.reason == "no_session"
# --- sessions ------------------------------------------------------------------------------------------------------------
def test_a_session_expires_after_its_lifetime_on_the_injected_clock():
    ac, clock = make(ttl=1000)
    _, h, c = human(ac)
    clock["t"] = 999
    assert ac.check("approve", "POST", h, c).status == 200
    clock["t"] = 1000
    d = ac.check("approve", "POST", h, c)
    assert (d.status, d.reason) == (401, "no_session")
def test_the_oldest_session_is_dropped_when_the_cap_is_reached():
    ac, clock = make(max_sessions=2, ttl=10**9)
    sessions = []
    for i in range(3):
        clock["t"] = i
        sessions.append(ac.open_session())
    def ok(s):
        return ac.check("approve", "POST", {"Origin": ORIGIN, CSRF_HEADER: s.csrf_token}, {SESSION_COOKIE: s.session_id}).status
    assert [ok(s) for s in sessions] == [401, 200, 200]
def test_expired_sessions_do_not_count_against_the_cap():
    ac, clock = make(max_sessions=2, ttl=10)
    a = ac.open_session()
    b = ac.open_session()
    clock["t"] = 50
    c = ac.open_session()
    assert ac.check("approve", "POST", {"Origin": ORIGIN, CSRF_HEADER: c.csrf_token}, {SESSION_COOKIE: c.session_id}).status == 200
def test_close_session_ends_it():
    ac, _ = make()
    s, h, c = human(ac)
    ac.close_session(s.session_id)
    assert ac.check("approve", "POST", h, c).status == 401
    ac.close_session("never existed")      # no error
def test_the_session_id_and_the_csrf_token_are_different_secrets():
    ac, _ = make()
    s = ac.open_session()
    assert s.session_id != s.csrf_token and len(s.session_id) >= 32 and len(s.csrf_token) >= 32
def test_the_session_cookie_is_httponly_samesite_strict_and_has_a_lifetime():
    ac, _ = make(ttl=5_000_000_000)
    s = ac.open_session()
    cookie = ac.cookie_header(s)
    assert cookie.startswith(f"{SESSION_COOKIE}={s.session_id};")
    for part in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=5"):
        assert part in cookie
    assert "Secure" in AccessControl(AGENT, ["https://x.example"], secure_cookies=True).cookie_header(s)
    assert "Secure" not in cookie
# --- other routes --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("route", ["read", "propose"])
def test_the_agent_credential_may_read_and_propose(route):
    ac, _ = make()
    d = ac.check(route, "POST" if route == "propose" else "GET", {"Authorization": f"Bearer {AGENT}"}, {})
    assert (d.status, d.principal) == (200, "agent")
def test_a_wrong_agent_token_cannot_read_or_propose():
    ac, _ = make()
    assert ac.check("read", "GET", {"Authorization": "Bearer nope"}, {}).status == 401
    assert ac.check("propose", "POST", {"Authorization": "Bearer nope"}, {}).status == 401
def test_an_anonymous_request_cannot_propose_and_a_human_session_can_read():
    ac, _ = make()
    assert ac.check("propose", "POST", {}, {}).status == 401
    s = ac.open_session()
    assert ac.check("read", "GET", {}, {SESSION_COOKIE: s.session_id}).principal == "human"
def test_a_human_session_changing_state_on_propose_also_needs_origin_and_csrf():
    ac, _ = make()
    s = ac.open_session()
    assert ac.check("propose", "POST", {}, {SESSION_COOKIE: s.session_id}).status == 403
    assert ac.check("propose", "POST", {"Origin": ORIGIN, CSRF_HEADER: s.csrf_token}, {SESSION_COOKIE: s.session_id}).status == 200
def test_an_unknown_route_class_or_method_is_an_error_not_an_allow():
    ac, _ = make()
    with pytest.raises(ValueError):
        ac.check("admin", "POST", {}, {})
    with pytest.raises(ValueError):
        ac.check("read", "", {}, {})
# --- construction and secrets -------------------------------------------------------------------------------------------
def test_a_short_agent_token_is_refused():
    with pytest.raises(ValueError):
        AccessControl("short", [ORIGIN])
@pytest.mark.parametrize("origin", ["*", "", "bones.example", "https://bones.example/path", "https://bones.example/", "ftp://x.example", "null"])
def test_malformed_or_wildcard_allowed_origins_are_refused(origin):
    with pytest.raises(ValueError):
        AccessControl(AGENT, [origin])
def test_at_least_one_origin_is_needed():
    with pytest.raises(ValueError):
        AccessControl(AGENT, [])
def test_the_agent_token_comes_from_the_environment_only():
    assert agent_token_from_env({AGENT_ENV: AGENT}) == AGENT
    with pytest.raises(ValueError):
        agent_token_from_env({})
    with pytest.raises(ValueError):
        agent_token_from_env({AGENT_ENV: "short"})
def test_secrets_do_not_appear_in_repr_or_in_decisions():
    ac, _ = make()
    s = ac.open_session()
    assert AGENT not in repr(ac) and s.session_id not in repr(ac) and s.csrf_token not in repr(ac)
    d = ac.check("approve", "POST", {"Authorization": f"Bearer {AGENT}"}, {})
    assert AGENT not in repr(d)
    assert isinstance(d, Decision)
def test_non_ascii_tokens_do_not_crash_the_comparison():
    ac, _ = make()
    assert ac.check("approve", "POST", {"Authorization": "Bearer é" * 3}, {}).status == 401
    assert ac.check("approve", "POST", {"Origin": ORIGIN, CSRF_HEADER: "é"}, {SESSION_COOKIE: "é"}).status == 401
def test_the_default_token_factory_gives_distinct_unguessable_values():
    ac = AccessControl(AGENT, [ORIGIN])
    seen = {ac.open_session().session_id for _ in range(50)}
    assert len(seen) == 50 and all(len(x) >= 32 for x in seen)
# --- property: nothing but the exact triple approves ------------------------------------------------------------------------
junk = st.one_of(st.none(), st.text(max_size=60))
@settings(max_examples=300, deadline=None)
@given(origin=junk, csrf=junk, cookie=junk, auth=junk, method=st.sampled_from(["POST", "GET", "PUT"]))
def test_p_approval_needs_the_exact_origin_session_and_csrf_triple(origin, csrf, cookie, auth, method):
    ac, _ = make()
    s = ac.open_session()
    headers = {k: v for k, v in (("Origin", origin), (CSRF_HEADER, csrf), ("Authorization", auth)) if v is not None}
    cookies = {SESSION_COOKIE: cookie} if cookie is not None else {}
    d = ac.check("approve", method, headers, cookies)
    exact = (method == "POST" and origin == ORIGIN and csrf == s.csrf_token and cookie == s.session_id and auth is None)
    assert (d.status == 200) == exact
    if d.status == 200:
        assert d.principal == "human"


def test_two_apps_on_one_host_do_not_share_a_session_cookie_name():
    """Found by hand in a browser: both apps used `bones_session`, and browsers keep cookies per host, not per port, so on 127.0.0.1 each app's login
    replaced the other's and the first app answered 401 to every click."""
    a = AccessControl("a" * 32, [ORIGIN], cookie_name="orbit_session")
    b = AccessControl("b" * 32, [ORIGIN], cookie_name="sc_session")
    sa, sb = a.open_session(), b.open_session()
    assert a.cookie_header(sa).startswith("orbit_session=") and b.cookie_header(sb).startswith("sc_session=")
    jar = {"orbit_session": sa.session_id, "sc_session": sb.session_id}            # one browser, both logins at once
    assert a.check("read", "GET", {}, jar).principal == "human" and b.check("read", "GET", {}, jar).principal == "human"
    assert a.check("read", "GET", {}, {"sc_session": sb.session_id}).status == 401


def test_the_cookie_name_defaults_to_the_old_one_and_must_be_a_plain_token():
    assert AccessControl("a" * 32, [ORIGIN]).cookie_header(AccessControl("a" * 32, [ORIGIN]).open_session()).startswith("bones_session=")
    for bad in ("", "a b", "a;b", "a=b", "é", 5):
        with pytest.raises(ValueError):
            AccessControl("a" * 32, [ORIGIN], cookie_name=bad)
