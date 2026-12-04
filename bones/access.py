"""T16 (R27): who may call which route. Pure standard library, no web framework, no disk.

Two kinds of caller:
  human  a browser with a session cookie. May read. May approve and propose only with the session's CSRF token in a header AND an Origin
         header that is exactly one of the allowed origins.
  agent  a process holding the agent credential (a bearer token it reads from its environment). May read and propose. On the approve route
         it always gets 403, even with the right token, even if it also carries a stolen human cookie.

`AccessControl.check(route, method, headers, cookies)` returns a `Decision(status, principal, reason)`. A web layer turns that into an HTTP
response. Time and token generation are injected so tests are exact. Limit (R27): a local process running as the same OS user as the server
could read the server's memory; this module does not claim to prevent that."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

AGENT_ENV = "BONES_AGENT_TOKEN"
SESSION_COOKIE = "bones_session"
CSRF_HEADER = "X-CSRF-Token"
MIN_TOKEN_CHARS = 32
ROUTES = ("read", "propose", "approve")
DEFAULT_SESSION_TTL_NS = 3600 * 10**9
DEFAULT_MAX_SESSIONS = 64
_ORIGIN = re.compile(r"\Ahttps?://[A-Za-z0-9.-]+(:[0-9]{1,5})?\Z")


@dataclass(frozen=True)
class Decision:
    status: int            # 200 allowed; 401 who are you; 403 you may not; 405 wrong method
    principal: str         # "human", "agent" or "none"
    reason: str            # short machine word; never contains a secret


@dataclass(frozen=True)
class Session:
    session_id: str = field(repr=False)
    csrf_token: str = field(repr=False)
    expires_ns: int


def agent_token_from_env(env: Mapping[str, str]) -> str:
    token = env.get(AGENT_ENV)
    if not isinstance(token, str) or len(token) < MIN_TOKEN_CHARS:
        raise ValueError(f"{AGENT_ENV} must be set to a secret of at least {MIN_TOKEN_CHARS} characters")
    return token


def _bytes(value: str) -> bytes:
    return value.encode("utf-8", "surrogatepass")


def _same(a: object, b: str) -> bool:
    return isinstance(a, str) and hmac.compare_digest(_bytes(a), _bytes(b))


def _key(session_id: str) -> str:
    return hashlib.sha256(_bytes(session_id)).hexdigest()


class AccessControl:
    def __init__(self, agent_token: str, allowed_origins: Iterable[str], *, clock: Callable[[], int] = time.time_ns,
                 session_ttl_ns: int = DEFAULT_SESSION_TTL_NS, max_sessions: int = DEFAULT_MAX_SESSIONS,
                 token_factory: Callable[[], str] | None = None, secure_cookies: bool = False, cookie_name: str = SESSION_COOKIE) -> None:
        if not isinstance(agent_token, str) or len(agent_token) < MIN_TOKEN_CHARS:
            raise ValueError(f"the agent token must be at least {MIN_TOKEN_CHARS} characters")
        origins = tuple(allowed_origins)
        if not origins or any(not isinstance(o, str) or not _ORIGIN.match(o) for o in origins):
            raise ValueError("allowed origins must be a non-empty list of scheme://host[:port] with no path, no wildcard")
        if session_ttl_ns < 1 or max_sessions < 1:
            raise ValueError("session lifetime and session cap must be positive")
        if not isinstance(cookie_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cookie_name):
            raise ValueError("the cookie name must be 1 to 64 letters, digits, underscores or hyphens")
        self._cookie = cookie_name          # two apps on one host (any port) must not share a name: browsers keep cookies per host, not per port
        self._agent = agent_token
        self._origins = frozenset(origins)
        self._clock = clock
        self._ttl = session_ttl_ns
        self._max = max_sessions
        self._new_token = token_factory or (lambda: secrets.token_urlsafe(32))
        self._secure = secure_cookies
        self._sessions: dict[str, Session] = {}        # sha256(session id) -> session; insertion order = age

    def __repr__(self) -> str:
        return f"AccessControl(origins={sorted(self._origins)}, sessions={len(self._sessions)})"

    # --- sessions ------------------------------------------------------------------------------------------------
    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, s in self._sessions.items() if now >= s.expires_ns]:
            del self._sessions[key]

    def open_session(self) -> Session:
        self._prune()
        while len(self._sessions) >= self._max:
            del self._sessions[next(iter(self._sessions))]
        session = Session(self._new_token(), self._new_token(), self._clock() + self._ttl)
        self._sessions[_key(session.session_id)] = session
        return session

    def close_session(self, session_id: str) -> None:
        self._sessions.pop(_key(session_id), None)

    def cookie_header(self, session: Session) -> str:
        parts = [f"{self._cookie}={session.session_id}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max(1, self._ttl // 10**9)}"]
        if self._secure:
            parts.append("Secure")
        return "; ".join(parts)

    def _session(self, cookies: Mapping[str, str]) -> Session | None:
        self._prune()
        value = cookies.get(self._cookie)
        return self._sessions.get(_key(value)) if isinstance(value, str) else None

    # --- the decision ----------------------------------------------------------------------------------------------
    def check(self, route: str, method: str, headers: Mapping[str, str], cookies: Mapping[str, str]) -> Decision:
        if route not in ROUTES:
            raise ValueError(f"route must be one of {ROUTES}")
        if not isinstance(method, str) or not method:
            raise ValueError("method must be a non-empty string")
        h = {str(k).lower(): v for k, v in headers.items()}
        if "authorization" in h:                                     # any Authorization header means "I am the agent"
            return self._agent_decision(route, method, h["authorization"])
        if route == "approve" or route == "propose":
            if method != "POST":
                return Decision(405, "none", "method")
        elif method not in ("GET", "HEAD"):
            return Decision(405, "none", "method")
        session = self._session(cookies)
        if session is None:
            return Decision(401, "none", "no_session")
        origin = h.get("origin")
        if route in ("approve", "propose") and (not isinstance(origin, str) or origin not in self._origins):
            return Decision(403, "human", "origin")
        if route in ("approve", "propose") and not _same(h.get(CSRF_HEADER.lower()), session.csrf_token):
            return Decision(403, "human", "csrf")
        return Decision(200, "human", "ok")

    def _agent_decision(self, route: str, method: str, auth: object) -> Decision:
        scheme, _, token = auth.partition(" ") if isinstance(auth, str) else ("", "", "")
        if scheme.lower() != "bearer" or not token or not _same(token, self._agent):
            return Decision(401, "none", "bad_credential")
        if route == "approve":
            return Decision(403, "agent", "agent_credential_cannot_approve")
        if route == "propose" and method != "POST":
            return Decision(405, "agent", "method")
        if route == "read" and method not in ("GET", "HEAD"):
            return Decision(405, "agent", "method")
        return Decision(200, "agent", "ok")
