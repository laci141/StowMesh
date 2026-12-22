"""Web for the office (/web/): PIN login and single sign-on with a pass (docs/web-sso.md)."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import set_email, set_pin
from stowmesh.core import S
from stowmesh.domain import _insert
from stowmesh.web.sso import PassError, verify_pass

SECRET = "x" * 40
SK = {"Accept-Language": "sk"}            # the browser of a Slovak office (the pages are in its language)


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_pass(secret=SECRET, alg="HS256", **over):
    now = int(time.time())
    claims = dict(iss="intranet", aud="stowmesh", sub="kancel@example.com", name="Kancelária", iat=now, exp=now + 60,
                  jti=secrets.token_hex(16)) | over
    head = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    body = b64(json.dumps(claims).encode())
    sig = b64(hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


class Web:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            self.office = _insert(c, "app_user", dict(login="web_kancel", display_name="Kancelária Webová",
                                                      email="kancel@example.com"))
            self.picker = _insert(c, "app_user", dict(login="web_picker", display_name="Skladník Web",
                                                      email="picker@example.com"))
            _insert(c, "user_role", dict(user_id=self.office, role="office"), returning=False)
            _insert(c, "user_role", dict(user_id=self.picker, role="picker"), returning=False)
        set_pin(w.db, "web_kancel", "246810")
        set_pin(w.db, "web_picker", "135790")
        self.app = create_app(w.db, web_cookie_secure=False)
        self.app.state.web = replace(self.app.state.web, sso_secret=SECRET, sso_issuer="intranet",
                                     sso_button="Prihlásiť cez Intranet", sso_login_url="https://intranet.example/sklad")

    def client(self):
        return TestClient(self.app, follow_redirects=False, headers=SK)

    def login(self, client, login, pin, next=None):
        client.get("/web/login")
        form = {"csrf": client.cookies.get("sm_csrf"), "login": login, "pin": pin}
        if next is not None:
            form["next"] = next
        return client.post("/web/login", data=form)

    def events(self, kind):
        with self.w.db.connect() as c:
            return c.all(f"SELECT user_id, payload FROM {S}.event_log WHERE event_type = %(t)s ORDER BY id", {"t": kind})


@pytest.fixture(scope="module")
def web(world):
    return Web(world)


@pytest.fixture(autouse=True)
def _fresh_sign_in_limit(world):
    """Each test starts with the sign-in limit of the test client's address unused."""
    yield
    with world.db.begin() as conn:
        conn.execute(f"DELETE FROM {S}.pin_throttle WHERE subject IN ('sso:testclient', 'ip:testclient')")


def test_login_page_and_redirect(web):
    c = web.client()
    r = c.get("/web/")
    assert (r.status_code, r.headers["location"]) == (303, "/web/login?next=/web/")
    r = c.get("/web/login")
    assert r.status_code == 200 and c.cookies.get("sm_csrf") in r.text
    assert "Prihlásiť cez Intranet" in r.text and "https://intranet.example/sklad" in r.text
    assert c.get("/web/static/app.css").status_code == 200


def test_pin_login_logout(web):
    c = web.client()
    c.get("/web/login")
    r = c.post("/web/login", data={"login": "web_kancel", "pin": "246810"})          # bez CSRF
    assert r.status_code == 400 and "sm_web" not in c.cookies
    r = web.login(c, "web_kancel", "000000")
    assert r.status_code == 401 and "Nesprávne meno alebo PIN" in r.text
    r = web.login(c, "web_kancel", "246810", next="//zle.example/x")
    assert (r.status_code, r.headers["location"]) == (303, "/web/")
    r = c.get("/web/")
    assert r.status_code == 200 and "Kancelária Webová" in r.text and "Artikle so zásobou" in r.text
    ev = web.events("web_login")[-1]
    assert ev.user_id == web.office and json.loads(ev.payload)["via"] == "pin"
    with web.w.db.connect() as conn:                              # a correct PIN cleared the previous login error
        assert not conn.scalar(f"SELECT failures FROM {S}.pin_throttle WHERE subject = 'web:web_kancel'")
    r = c.post("/web/logout", data={"csrf": c.cookies.get("sm_csrf")})
    assert r.status_code == 303 and "sm_web" not in c.cookies
    assert c.get("/web/").status_code == 303


def test_wrong_pins_on_the_web_do_not_lock_the_scanner(web):
    """The web counts wrong PINs of a login apart from the scanner; the IP address has its limit."""
    from stowmesh.api.auth import PIN_MAX_FAILURES, issue_token, register_device
    c = web.client()
    try:
        for _ in range(PIN_MAX_FAILURES):
            assert web.login(c, "web_kancel", "000000").status_code == 401
        assert "Priveľa chybných PIN" in web.login(c, "web_kancel", "246810").text   # the web sign-in is locked
        register_device(web.w.db, "RF-WEB-PIN")
        api = TestClient(web.app)
        r = api.post("/v1/auth/login", json={"login": "web_kancel", "pin": "246810"},
                     headers={"Authorization": f"Bearer {issue_token(web.w.db, 'RF-WEB-PIN')}"})
        assert r.status_code == 200, r.text                                         # the scanner is not
    finally:
        with web.w.db.begin() as conn:
            conn.execute(f"DELETE FROM {S}.pin_throttle WHERE subject IN ('web:web_kancel', 'ip:testclient')")


def test_behind_proxy_prefix(web):
    """Pilot: nginx /stowmesh/ → API without a subpath; links, forms, redirects and cookies carry /stowmesh."""
    app = create_app(web.w.db, web_cookie_secure=False)
    app.state.web = replace(app.state.web, prefix="/stowmesh")
    c = TestClient(app, follow_redirects=False, headers=SK)                    # browser behind a proxy: we send the cookie manually
    r = c.get("/web/")
    assert r.headers["location"] == "/stowmesh/web/login?next=/web/"
    r = c.get("/web", headers={"host": "server.example"})          # redirect_slashes returns an absolute URL
    assert r.headers["location"] == "http://server.example/stowmesh/web/"
    r = c.get("/web/login")
    assert "Path=/stowmesh/web" in r.headers["set-cookie"]
    assert 'action="/stowmesh/web/login"' in r.text and 'href="/stowmesh/web/static/app.css"' in r.text
    assert 'value="/stowmesh/web/"' in r.text and '"/web/' not in r.text
    csrf = r.cookies.get("sm_csrf")
    c.cookies.clear()
    r = c.post("/web/login", headers={"cookie": f"sm_csrf={csrf}"},
               data={"csrf": csrf, "login": "web_kancel", "pin": "246810", "next": "/stowmesh/web/orders"})
    assert (r.status_code, r.headers["location"]) == (303, "/stowmesh/web/orders")
    assert "Path=/stowmesh/web" in r.headers["set-cookie"]
    token = r.cookies.get("sm_web")
    c.cookies.clear()
    r = c.get("/web/", headers={"cookie": f"sm_web={token}; sm_csrf={csrf}"})
    assert r.status_code == 200 and 'href="/stowmesh/web/orders"' in r.text and '"/web/' not in r.text
    assert int(r.headers["content-length"]) == len(r.content)


def test_logout_ends_session(web):
    c = web.client()
    web.login(c, "web_kancel", "246810", next="/web/")
    token = c.cookies.get("sm_web")
    c.post("/web/logout", data={"csrf": c.cookies.get("sm_csrf")})
    stale = web.client()
    stale.cookies.set("sm_web", token, path="/web")
    assert stale.get("/web/").status_code == 303                   # a logged-out session's token is no longer valid


def test_picker_has_no_web_access(web):
    c = web.client()
    r = web.login(c, "web_picker", "135790")
    assert r.status_code == 401 and "kancelária a vedúci skladu" in r.text and "sm_web" not in c.cookies
    assert json.loads(web.events("web_login_refused")[-1].payload)["reason"] == "no_role"
    with web.w.db.connect() as conn:                              # a correct PIN does not count towards the limit
        assert not conn.scalar(f"SELECT failures FROM {S}.pin_throttle WHERE subject = 'web:web_picker'")


def test_sso_pass_logs_in_once(web):
    c = web.client()
    token = make_pass()
    r = c.get("/web/sso", params={"token": token, "next": "/web/"})
    assert (r.status_code, r.headers["location"]) == (303, "/web/") and c.cookies.get("sm_web")
    assert c.get("/web/").status_code == 200
    ev = json.loads(web.events("web_login")[-1].payload)
    assert ev["via"] == "sso" and ev["issuer"] == "intranet"
    r = web.client().get("/web/sso", params={"token": token})        # the same pass a second time
    assert r.status_code == 401 and "už bol použitý" in r.text
    assert json.loads(web.events("web_login_refused")[-1].payload)["reason"] == "reused"


@pytest.mark.parametrize("token,reason", [
    (lambda: make_pass(secret="y" * 40), "bad_signature"),
    (lambda: make_pass(iss="iny"), "bad_issuer"),
    (lambda: make_pass(aud="iny"), "bad_audience"),
    (lambda: make_pass(iat=int(time.time()) - 600, exp=int(time.time()) - 540), "expired"),
    (lambda: make_pass(exp=int(time.time()) + 3600), "bad_lifetime"),
    (lambda: make_pass(alg="none"), "bad_alg"),
    (lambda: make_pass(sub="nikto@example.com"), "no_user"),
    (lambda: make_pass(sub="picker@example.com"), "no_role"),
    (lambda: "abc", "bad_format"),
])
def test_sso_refused(web, token, reason):
    c = web.client()
    r = c.get("/web/sso", params={"token": token()})
    assert r.status_code == 401 and "sm_web" not in c.cookies
    assert json.loads(web.events("web_login_refused")[-1].payload)["reason"] == reason


def test_sso_off_without_secret(world):
    app = create_app(world.db, web_cookie_secure=False)
    app.state.web = replace(app.state.web, sso_secret=None, sso_issuer=None, sso_login_url=None)
    c = TestClient(app, follow_redirects=False, headers=SK)
    r = c.get("/web/sso", params={"token": make_pass()})
    assert r.status_code == 401 and "nie je na tomto serveri zapnuté" in r.text
    assert "Prihlásiť cez" not in c.get("/web/login").text


def test_failed_sso_passes_have_a_limit(web):
    from stowmesh.api.auth import PIN_MAX_FAILURES
    for _ in range(PIN_MAX_FAILURES):
        assert web.client().get("/web/sso", params={"token": "abc"}).status_code == 401
    before = len(web.events("web_login_refused"))
    for token in ("abc", make_pass()):
        r = web.client().get("/web/sso", params={"token": token})
        assert r.status_code == 401 and "Priveľa neúspešných prihlásení" in r.text
    assert len(web.events("web_login_refused")) == before        # a locked address writes nothing more
    with web.w.db.begin() as conn:
        conn.execute(f"DELETE FROM {S}.pin_throttle WHERE subject IN ('sso:testclient', 'ip:testclient')")
    for _ in range(PIN_MAX_FAILURES - 1):
        web.client().get("/web/sso", params={"token": "abc"})
    assert web.client().get("/web/sso", params={"token": make_pass()}).status_code == 303
    with web.w.db.connect() as conn:                              # a good pass clears the errors of the address
        assert not conn.scalar(f"SELECT failures FROM {S}.pin_throttle WHERE subject = 'sso:testclient'")


def test_web_response_headers(web):
    c = web.client()
    r = c.get("/web/login")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    csp = r.headers["content-security-policy"]
    assert "script-src 'self';" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline';" not in csp.split(
        "script-src")[1].split(";")[0]
    assert 'src="/web/static/app.js"' in r.text
    js = c.get("/web/static/app.js")
    assert js.status_code == 200 and js.headers["x-content-type-options"] == "nosniff"
    assert TestClient(web.app).get("/v1/health").headers["x-content-type-options"] == "nosniff"
    import pathlib
    import re
    import stowmesh.web as W
    for page in (pathlib.Path(W.__file__).parent / "templates").glob("*.html"):     # the policy runs no inline script
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"\son[a-z]+\s*=", text) and not re.search(r"<script(?![^>]*\bsrc=)", text), page.name


def test_kept_label_files_are_private(tmp_path, monkeypatch):
    import os
    import stat
    from stowmesh.web import master
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path / "labels"))
    token = master._keep_pdf(b"%PDF-1.4")
    path = tmp_path / "labels" / f"{token}.pdf"
    assert path.read_bytes() == b"%PDF-1.4"
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "labels").st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        os.chmod(tmp_path / "labels", 0o777)
        master._keep_pdf(b"x")
        assert stat.S_IMODE(os.stat(tmp_path / "labels").st_mode) == 0o700


def test_set_email(web):
    assert set_email(web.w.db, "web_picker", " Picker2@Example.COM ") == "picker2@example.com"
    with pytest.raises(ValueError, match="Another user already"):
        set_email(web.w.db, "web_picker", "kancel@example.com")
    with pytest.raises(ValueError, match="Invalid e-mail"):
        set_email(web.w.db, "web_picker", "bez-zavinaca")
    assert set_email(web.w.db, "web_picker", "picker@example.com") == "picker@example.com"


def test_verify_pass_clock_skew():
    now = int(time.time())
    assert verify_pass(make_pass(iat=now + 20, exp=now + 80), SECRET, "intranet")["sub"] == "kancel@example.com"
    with pytest.raises(PassError, match="not_yet_valid"):
        verify_pass(make_pass(iat=now + 60, exp=now + 120), SECRET, "intranet")
    with pytest.raises(PassError, match="bad_jti"):
        verify_pass(make_pass(jti="kratke"), SECRET, "intranet")


def test_A24_deployment_sends_people_to_the_web_not_to_sql():
    """review v19 #2 A24: docs/deployment.md names the console pages that exist and writes no users, roles, locations
    or settings with SQL."""
    import pathlib
    import re
    import stowmesh.web as W
    create_app(None)                                         # the pages register their routes
    pages = {r.path for r in W.router.routes}
    doc = (pathlib.Path(__file__).resolve().parent.parent / "docs" / "deployment.md").read_text(encoding="utf-8")
    assert "no office UI" not in doc
    named = set(re.findall(r"`(/web/[\w-]+)`", doc))
    assert {"/web/users", "/web/locations", "/web/settings", "/web/items"} <= named and named <= pages, named - pages
    assert not re.search(r"INSERT INTO stowmesh\.(app_user|user_role|location|setting)\b", doc)
