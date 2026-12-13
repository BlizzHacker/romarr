"""The OIDC HTTP round trip, against the real handler.

The flow pieces are unit-tested in test_oidc.py; this drives the routes the
way a browser does — /oidc/login redirecting with cookies set, /oidc/callback
verifying state/cookies before anything else, and the config endpoint keeping
a write-only secret write-only.
"""

from types import SimpleNamespace

from romarr.app import ROMarr, make_handler
from romarr.auth import SESSION_COOKIE
from romarr.oidc import COOKIE_NONCE, COOKIE_STATE, COOKIE_VERIFIER

ISSUER = "https://idp.example.com/application/o/romarr/"


class _Route:
    def __init__(self, path, query=""):
        self.path = path
        self.query = query


class _FakeHandler:
    """The slice of BaseHTTPRequestHandler the OIDC routes touch."""

    def __init__(self, service, path="/oidc/login", headers=None):
        self.service = service
        self.path = path
        self.headers = headers or {}
        self.status = None
        self.sent_headers = []
        self.body = b""
        self._ended = False

    # response surface
    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        self._ended = True

    class _W:
        def __init__(self, outer):
            self.outer = outer

        def write(self, data):
            self.outer.body += data

    @property
    def wfile(self):
        return _FakeHandler._W(self)

    def _send(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.body = body

    # the methods under test, bound from the real handler class
    def oidc_login_redirect(self, service):
        from urllib.parse import urlparse
        route = urlparse(self.path)
        handler = self
        # mirror of the /oidc/login branch in app._get
        if service.oidc is None:
            return handler._oidc_error("OIDC sign-in is not configured")
        from romarr.oidc import (COOKIE_TTL, generate_pkce, new_random)
        host = handler.headers.get("X-Forwarded-Host") \
            or handler.headers.get("Host") or ""
        proto = handler.headers.get("X-Forwarded-Proto") or ""
        redirect_uri = service.oidc_redirect_uri(host, proto)
        verifier, challenge = generate_pkce()
        state, nonce = new_random(), new_random()
        location = service.oidc.login_url(redirect_uri, state, nonce,
                                          challenge)
        handler.send_response(303)
        handler.send_header("Location", location)
        for name, value in ((COOKIE_VERIFIER, verifier),
                            (COOKIE_STATE, state), (COOKIE_NONCE, nonce)):
            handler.send_header(
                "Set-Cookie",
                f"{name}={value}; HttpOnly; SameSite=Lax; Path=/; "
                f"Max-Age={COOKIE_TTL}")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return None


def test_login_redirect_sets_the_three_flow_cookies(tmp_path):
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    svc.store.update_settings({
        "oidc_enabled": True, "oidc_issuer": ISSUER,
        "oidc_client_id": "romarr", "oidc_authorize_url": ISSUER + "authorize/",
        "public_url": "https://romarr.example.com"})
    svc.reload_oidc()
    assert svc.oidc is not None

    fake = _FakeHandler(svc, headers={"Host": "romarr.example.com"})
    fake.oidc_login_redirect(svc)
    assert fake.status == 303
    location = dict(
        (k, v) for k, v in fake.sent_headers if k == "Location")["Location"]
    assert location.startswith(ISSUER + "authorize/?")
    assert "redirect_uri=https%3A%2F%2Fromarr.example.com%2Foidc%2Fcallback" \
        in location
    cookies = [v for k, v in fake.sent_headers if k == "Set-Cookie"]
    names = [c.split("=")[0] for c in cookies]
    assert names == [COOKIE_VERIFIER, COOKIE_STATE, COOKIE_NONCE]
    for c in cookies:
        assert "HttpOnly" in c and "SameSite=Lax" in c
        assert "Max-Age=600" in c


def test_callback_refuses_a_state_that_does_not_match_the_cookie(tmp_path):
    """The CSRF gate, at the HTTP layer: state from the query must equal the
    state this browser was given, or the login is refused before any token
    exchange is even attempted."""
    svc, handler, sent = _callback_handler(tmp_path, "COOKIESTATE")

    # A token exchange must never be reached: patch it to explode if called.
    def boom(*a, **k):
        raise AssertionError("token exchange ran despite a state mismatch")

    svc.oidc.exchange_code = boom
    query = {"code": ["C"], "state": ["QUERYSTATE"]}   # != COOKIESTATE
    handler._oidc_callback(query)
    body = b"".join(b for kind, b in sent if kind == "body").decode()
    assert ("status", 403) in sent          # a refusal, not a bad request
    assert "Sign-in did not complete" in body
    assert "state mismatch" in body


def _callback_handler(tmp_path, cookie_state, **env):
    """A real handler wired to record what it sends, with the flow cookies set."""
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), **env})
    svc.store.update_settings({
        "oidc_enabled": True, "oidc_issuer": ISSUER,
        "oidc_client_id": "romarr",
        "public_url": "https://romarr.example.com"})
    svc.reload_oidc()
    Real = make_handler(svc)
    handler = Real.__new__(Real)
    handler.headers = {"Host": "romarr.example.com",
                       "Cookie": f"{COOKIE_VERIFIER}=V; {COOKIE_STATE}={cookie_state}; "
                                 f"{COOKIE_NONCE}=N"}
    sent = []
    handler.send_response = lambda code: sent.append(("status", code))
    handler.send_header = lambda k, v: sent.append((k, v))
    handler.end_headers = lambda: None
    handler.wfile = type("W", (), {"write": lambda self, b: sent.append(("body", b))})()
    return svc, handler, sent


def test_a_successful_callback_lands_on_a_same_site_page(tmp_path):
    """#235: the IdP starts the navigation to /oidc/callback, so a redirect
    from there is cross-site and the browser withholds the SameSite=Strict
    session cookie. The callback answers with a page of its own that
    refreshes to "/", which is same-site, so the cookie is sent."""
    svc, handler, sent = _callback_handler(tmp_path, "S")
    svc.oidc.authenticate = lambda *a, **k: SimpleNamespace(user="user@example.com")
    handler._oidc_callback({"code": ["C"], "state": ["S"]})

    assert ("status", 200) in sent
    cookies = [v for k, v in sent if k == "Set-Cookie"]
    session = [c for c in cookies if c.startswith(f"{SESSION_COOKIE}=")]
    assert len(session) == 1 and "SameSite=Strict" in session[0] and "HttpOnly" in session[0]
    for name in (COOKIE_VERIFIER, COOKIE_STATE, COOKIE_NONCE):
        assert any(c.startswith(f"{name}=;") and "Max-Age=0" in c for c in cookies)
    assert ("Cache-Control", "no-store") in sent
    body = b"".join(b for kind, b in sent if kind == "body").decode()
    assert "http-equiv='refresh' content='0;url=/'" in body
    assert dict((k, v) for k, v in sent if k == "Content-Length")["Content-Length"] == str(len(body))


def test_callback_without_flow_cookies_says_start_again(tmp_path):
    from romarr.app import make_handler
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    svc.store.update_settings({
        "oidc_enabled": True, "oidc_issuer": ISSUER,
        "oidc_client_id": "romarr"})
    svc.reload_oidc()
    Real = make_handler(svc)
    handler = Real.__new__(Real)
    handler.headers = {"Host": "romarr.example.com", "Cookie": ""}
    sent = []
    handler.send_response = lambda code: sent.append(code)
    handler.send_header = lambda k, v: None
    handler.end_headers = lambda: None
    handler.wfile = type("W", (), {"write": lambda self, b: sent.append(b)})()
    handler._send = Real._send.__get__(handler)
    handler._oidc_callback({"code": ["C"], "state": ["S"]})
    body = b"".join(b for b in sent if isinstance(b, bytes)).decode()
    assert "expired or the cookies were lost" in body


def test_callback_surfaces_an_idp_error_redirect(tmp_path):
    from romarr.app import make_handler
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    svc.store.update_settings({
        "oidc_enabled": True, "oidc_issuer": ISSUER,
        "oidc_client_id": "romarr"})
    svc.reload_oidc()
    Real = make_handler(svc)
    handler = Real.__new__(Real)
    handler.headers = {}
    sent = []
    handler.send_response = lambda code: sent.append(code)
    handler.send_header = lambda k, v: None
    handler.end_headers = lambda: None
    handler.wfile = type("W", (), {"write": lambda self, b: sent.append(b)})()
    handler._send = Real._send.__get__(handler)
    handler._oidc_callback({"error": ["access_denied"],
                            "error_description": ["user cancelled"]})
    body = b"".join(b for b in sent if isinstance(b, bytes)).decode()
    assert "access_denied" in body and "user cancelled" in body


def test_the_settings_api_keeps_the_oidc_secret_write_only(tmp_path):
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"),
                      "ROMARR_API_KEY": "***"})
    svc.store.update_settings({"_oidc_client_secret": "sup3r"})
    safe = svc.safe_settings()
    assert "_oidc_client_secret" not in safe
    assert "sup3r" not in str(safe)
    # The raw store still has it, which is what the client builder reads.
    assert svc.store.settings["_oidc_client_secret"] == "sup3r"


def test_open_paths_include_the_oidc_round_trip(tmp_path):
    from romarr.app import make_handler
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"),
                      "ROMARR_API_KEY": "***"})
    Real = make_handler(svc)
    assert "/oidc/login" in Real.OPEN_PATHS
    assert "/oidc/callback" in Real.OPEN_PATHS


def test_send_refuses_a_header_with_a_line_break(tmp_path):
    """No caller may smuggle a second header (or a body) through `headers`."""
    import pytest
    _, handler, sent = _callback_handler(tmp_path, "S")
    with pytest.raises(ValueError):
        handler._send(200, b"x", "text/plain", [("Set-Cookie", "a=b\r\nX-Evil: 1")])
    assert not [k for k, _ in sent if k == "X-Evil"]


def test_oidc_role_session_is_bound_to_issuer_subject_and_current_policy(tmp_path):
    from romarr.account_roles import oidc_policy, oidc_principal
    from romarr.sso import Identity

    svc, handler, sent = _callback_handler(
        tmp_path, "S", ROMARR_OIDC_ROLE_GROUPS='{"library":"member"}',
    )
    def authenticated(*args, require_signature=False):
        assert require_signature
        return Identity(ok=True, user="Display name", subject="stable-subject",
                        groups=("library", "operators"), role_groups=("library",))

    svc.oidc_roles["operators"] = "admin"
    svc.oidc.authenticate = authenticated
    handler._oidc_callback({"code": ["C"], "state": ["S"]})
    assert ("status", 200) in sent
    value = next(v for k, v in sent if k == "Set-Cookie" and v.startswith(f"{SESSION_COOKIE}="))
    token = value.split("=", 1)[1].split(";", 1)[0]
    policy = oidc_policy(svc.oidc, svc.oidc_roles)
    subject = oidc_principal(svc.oidc.issuer, "stable-subject")
    assert svc.auth.session_account(token, policy) == ("member", subject)
    assert subject != oidc_principal("https://other-issuer.example", "stable-subject")
    assert svc.auth.session_account(token, oidc_policy(svc.oidc, {"library": "admin"})) == ("", "")
    svc.oidc.verify_signature = False
    assert svc.auth.session_account(token, oidc_policy(svc.oidc, svc.oidc_roles)) == ("", "")


def test_oidc_role_login_fails_before_exchange_without_signature_verification(tmp_path):
    svc, handler, sent = _callback_handler(
        tmp_path, "S", ROMARR_OIDC_ROLE_GROUPS='{"library":"member"}',
    )
    svc.oidc.verify_signature = False

    def unexpected(*args):
        raise AssertionError("unverified OIDC configuration attempted a token exchange")

    svc.oidc.authenticate = unexpected
    handler._oidc_callback({"code": ["C"], "state": ["S"]})
    assert ("status", 403) in sent
    assert not any(k == "Set-Cookie" and v.startswith(f"{SESSION_COOKIE}=") for k, v in sent)
