"""Review v19 #2 B3.4: devices and personal cards on the office web — only the administrator; a new scanner or a new
connection code is shown once as a QR, the old code stops, a lost device is disconnected with its session; a card is
scanned at sign-in instead of the login and a new card replaces the old one."""
import re
from urllib.parse import parse_qs, urlparse

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.core import insert as _insert
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def aw(world):
    w = world
    w.web = Web(w)
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="dev_admin", display_name="Admin Zariadení"))
        _insert(c, "user_role", dict(user_id=u, role="admin"), returning=False)
        p = _insert(c, "app_user", dict(login="dev_picker", display_name="Vychystávač Zebra"))
        _insert(c, "user_role", dict(user_id=p, role="picker"), returning=False)
    set_pin(w.db, "dev_admin", "864201")
    set_pin(w.db, "dev_picker", "975311")
    w.ac = w.web.client()
    assert w.web.login(w.ac, "dev_admin", "864201").status_code == 303
    return w


def _token(page):
    link = re.search(r'id="device-link">([^<]+)<', page).group(1).replace("&amp;", "&")
    q = parse_qs(urlparse(link).query)
    return q["server"][0], q["token"][0]


def _api(w, token, path="/v1/auth/me"):
    return w.web.client().get(path, headers={"Authorization": f"Bearer {token}"})


def _newest(w, code):
    page = w.ac.get("/web/devices").text
    return re.search(rf'name="code" value="{code}">.*?name="newest" value="(\d+)"', page, re.S).group(1)


def _post(w, **data):
    return w.ac.post("/web/devices", data={"csrf": w.ac.cookies.get("sm_csrf"), **data})


def test_devices_only_for_the_admin(aw):
    office = aw.web.client()
    assert aw.web.login(office, "web_kancel", "246810").status_code == 303
    assert office.get("/web/devices").status_code == 403
    assert office.post("/web/devices", data={"csrf": office.cookies.get("sm_csrf"), "code": "ZX"}).status_code == 403


def test_a_new_scanner_gets_a_qr_once_a_new_code_stops_the_old_and_disconnect_ends_the_session(aw):
    w = aw
    page = w.ac.get("/web/devices").text
    assert 'href="/web/devices"' in page and "Nové zariadenie" in page
    r = _post(w, action="add", code="ZEB-T1", kind="scanner", server="https://wms.example.com")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert 'id="device-qr"' in r.text and 'src="data:image/png;base64,' in r.text
    server, first = _token(r.text)
    assert server == "https://wms.example.com"
    assert _api(w, first).status_code == 200                       # the scanner connects with the code
    assert re.search(r'<tr id="device-\d+".*?ZEB-T1.*?Čítačka', r.text, re.S)

    for bad in ({"code": "ZEB-T1"}, {"code": "zlý kód"}, {"code": "ZEB-T2", "server": "wms.example.com"}):
        r = _post(w, action="add", kind="scanner", **{"server": "https://wms.example.com", **bad})
        assert r.status_code == 400 and 'id="device-qr"' not in r.text
    assert "Zariadenie ZEB-T1 už existuje" in _post(w, action="add", code="ZEB-T1", kind="scanner",
                                                     server="https://wms.example.com").text

    r = _post(w, action="reconnect", code="ZEB-T1", server="https://wms.example.com", newest=_newest(w, "ZEB-T1"))
    _, second = _token(r.text)
    assert second != first and _api(w, first).status_code == 401 and _api(w, second).status_code == 200

    login = w.web.client().post("/v1/auth/login", json={"login": "dev_picker", "pin": "975311"},
                                headers={"Authorization": f"Bearer {second}"})
    assert login.status_code == 200
    session = login.json()["token"]
    page = w.ac.get("/web/devices").text
    row = re.search(r'<tr id="device-\d+"[^>]*>\s*<td[^>]*>ZEB-T1</td>.*?</tr>', page, re.S).group(0)
    assert "Vychystávač Zebra" in row and "Odpojiť" in row

    r = _post(w, action="revoke", code="ZEB-T1")
    assert (r.status_code, r.headers["location"]) == (303, "/web/devices?done=revoked")
    assert _api(w, second).status_code == 401 and _api(w, session).status_code == 401
    assert "Zariadenie je odpojené" in w.ac.get("/web/devices?done=revoked").text


def test_the_office_sees_the_steps_waiting_on_a_scanner(aw, monkeypatch):
    """Z102: the scanner says with each call how many steps wait on it and how old the oldest one is."""
    from stowmesh.api import auth
    w = aw
    monkeypatch.setattr(auth, "_queue_written", {})
    with w.db.begin() as c:
        d = _insert(c, "device", dict(code="ZEB-Q1", kind="scanner"))
    token = auth.issue_token(w.db, "ZEB-Q1")

    def says(value):
        r = w.web.client().get("/v1/auth/me", headers={"Authorization": f"Bearer {token}", "X-Stowmesh-Queue": value})
        assert r.status_code == 200
        with w.db.connect() as c:
            return c.one(f"SELECT queue_steps, queue_since, last_seen FROM {S}.device WHERE id = %(d)s", {"d": d})

    def row():
        return re.search(rf'<tr id="device-{d}".*?</tr>', w.ac.get("/web/devices").text, re.S).group(0)

    assert "na server sa nedostanú" not in row()
    r = says("3;3600")
    assert r.queue_steps == 3 and 3590 <= (r.last_seen - r.queue_since).total_seconds() <= 3610
    assert re.search(r">3</span>.*?od ", row(), re.S) and "čaká 3 krokov a na server sa nedostanú" in row()
    assert says("2;3600").queue_steps == 3                       # a queue being sent: not written with each step
    for bad in ("", "x", "-1;5", "5", "1;2;3", "9999999;1"):
        assert says(bad).queue_steps == 3
    r = says("0;0")                                              # the last one at once
    assert (r.queue_steps, r.queue_since) == (0, None) and "na server sa nedostanú" not in row()


def test_a_service_account_is_not_changed_on_the_web(aw):
    w = aw
    with w.db.begin() as c:
        _insert(c, "device", dict(code="ERP-SVC", kind="integration"))
    page = w.ac.get("/web/devices").text
    assert re.search(r'ERP-SVC.*?servisný účet', page, re.S)
    for action in ("reconnect", "revoke"):
        r = _post(w, action=action, code="ERP-SVC", server="https://wms.example.com")
        assert r.status_code == 400 and "ERP-SVC je servisný účet" in r.text


def _badge(w, login, **data):
    return w.ac.post("/web/users", data={"csrf": w.ac.cookies.get("sm_csrf"), "login": login, **data})


def test_a_card_signs_in_instead_of_the_login_and_a_new_card_replaces_the_old(aw):
    w = aw
    page = w.ac.get("/web/users?edit=dev_picker").text
    assert 'id="badge"' in page
    r = _badge(w, "dev_picker", action="badge", badge="KARTA-0042")
    assert r.status_code == 200 and "KARTA-0042" in re.search(r'id="badge-code".*?</div>', r.text, re.S).group(0)
    dev = w.web.client()
    with w.db.begin() as c:
        _insert(c, "device", dict(code="ZEB-B1", kind="scanner"))
    from stowmesh.api.auth import issue_token
    token = issue_token(w.db, "ZEB-B1")

    def sign_in(badge):
        return dev.post("/v1/auth/login", json={"badge": badge, "pin": "975311"},
                        headers={"Authorization": f"Bearer {token}"}).status_code

    assert sign_in("KARTA-0042") == 200
    r = _badge(w, "dev_picker", action="badge", badge="")       # a new code to print
    new = re.search(r'id="badge-code".*?font-mono text-base">([^<]+)<', r.text, re.S).group(1)
    assert len(new) == 12 and sign_in("KARTA-0042") == 401 and sign_in(new) == 200
    r = _badge(w, "dev_admin", action="badge", badge=new)       # the card of another person
    assert r.status_code == 409 and "Túto kartu už má iný používateľ" in r.text
    r = _badge(w, "dev_picker", action="badge_off")
    assert (r.status_code, r.headers["location"]) == (303, "/web/users?edit=dev_picker&done=badge_off")
    assert sign_in(new) == 401
    with w.db.connect() as c:
        assert c.scalar(f"SELECT badge FROM {S}.app_user WHERE login = 'dev_picker'") is None


def test_web_sign_ins_are_apart_from_the_scanners(aw):
    """Review v20 A25: each sign-in to the web is a device of its own; the table has only real devices, below it the
    people signed in now."""
    w = aw
    _post(w, action="add", code="ZEB-LOST", kind="scanner", server="https://wms.example.com")
    office = w.web.client()
    assert w.web.login(office, "web_kancel", "246810").status_code == 303
    page = w.ac.get("/web/devices").text
    table, below = page.split('<section id="web"')
    assert "ZEB-LOST" in table and not re.search(r">web-[0-9a-f]+<", table)
    code = re.findall(r'name="code" value="(web-[0-9a-f]+)"', below)
    n = len(code)
    assert n >= 2
    assert office.get("/web/").status_code == 200
    office.post("/web/logout", data={"csrf": office.cookies.get("sm_csrf")})
    assert len(re.findall(r'name="code" value="web-', w.ac.get("/web/devices").text)) == n - 1


def test_a_reload_of_the_page_with_the_code_keeps_the_connected_scanner(aw):
    """Review v20 A25: the browser sends the form again; the scanner connected meanwhile keeps working."""
    w = aw
    _post(w, action="add", code="ZEB-F5", kind="scanner", server="https://wms.example.com")
    form = dict(action="reconnect", code="ZEB-F5", server="https://wms.example.com", newest=_newest(w, "ZEB-F5"))
    _, token = _token(_post(w, **form).text)
    assert _api(w, token).status_code == 200
    r = _post(w, **form)
    assert r.status_code == 409 and 'id="device-qr"' not in r.text and _api(w, token).status_code == 200
    _, again = _token(_post(w, **{**form, "newest": _newest(w, "ZEB-F5")}).text)         # pressed on purpose
    assert _api(w, again).status_code == 200 and _api(w, token).status_code == 401
