"""HTTP API (stowmesh/api): login, roles, commands over HTTP, step retry, error translation, overload."""
import json
import threading
import time
import urllib.parse
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import BADGE_ALPHABET, connect_link, issue_token, register_device, set_badge, set_pin
from stowmesh.api.commands import PARAMS, ROLES
from stowmesh.core import S
from stowmesh.db import DatabaseError
from stowmesh.domain import COMMANDS, _insert
from stowmesh.server_commit import server_commit

ALL_ROLES = {"picker", "receiver", "counter", "packer", "supervisor", "office", "admin", "integration", "lender", "locations"}


class Api:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            self.erp_user = _insert(c, "app_user", dict(login="erp", display_name="ERP adaptér"))
            _insert(c, "user_role", dict(user_id=self.erp_user, role="integration"), returning=False)
        register_device(w.db, "ERP-1", "integration")
        register_device(w.db, "RF-02", "scanner")
        set_pin(w.db, "jano", "123456")
        set_pin(w.db, "ucto", "567890")
        self.client = TestClient(create_app(w.db))
        self.erp = issue_token(w.db, "ERP-1", "erp", erp_code="ERP")
        self.rf1 = issue_token(w.db, "RF-01")
        self.rf2 = issue_token(w.db, "RF-02")

    def post(self, path, token=None, **body):
        return self.client.post(path, json=body, headers={"Authorization": f"Bearer {token}"} if token else {})

    def cmd(self, name, token, /, step_id=None, **args):        # a command may have its own argument named name
        return self.post(f"/v1/commands/{name}", token, step_id=str(step_id or uuid.uuid4()), **args)

    def login(self, device_token, login, pin):
        r = self.post("/v1/auth/login", device_token, login=login, pin=pin)
        assert r.status_code == 200, r.text
        return r.json()["token"]


@pytest.fixture(scope="module")
def api(world):
    return Api(world)


def test_role_map_covers_every_command():
    assert set(ROLES) == set(COMMANDS)
    assert all(set(r) <= ALL_ROLES and r for r in ROLES.values())
    assert PARAMS                                          # each command's model was built at import


def test_connect_link():
    """Scanner connection code — the app reads the same format (app/lib/connect_link.dart)."""
    link = connect_link("http://10.0.0.5:8080", "a-b_c")
    assert link == "stowmesh://connect?server=http%3A%2F%2F10.0.0.5%3A8080&token=a-b_c"
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    assert q == {"server": ["http://10.0.0.5:8080"], "token": ["a-b_c"]}


def test_health_and_openapi(api):
    assert api.client.get("/v1/health").json() == {"status": "ok", "commit": server_commit()}
    paths = TestClient(create_app(api.w.db, docs=True)).get("/openapi.json").json()["paths"]   # serve --docs
    assert "/v1/commands/pick" in paths and "/v1/auth/login" in paths
    quiet = api.client                                                    # M22: no API docs by default
    assert [quiet.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404, 404, 404]
    assert quiet.get("/v1/health").json()["status"] == "ok"


def test_tokens_and_login(api):
    assert api.cmd("allocate", None, order_id=1).json()["error"] == "unauthorized"
    assert api.cmd("allocate", "nesmysel", order_id=1).status_code == 401
    r = api.cmd("allocate", api.rf1, order_id=1)                       # a device token is not enough
    assert (r.status_code, r.json()["error"]) == (403, "login_required")
    assert api.post("/v1/auth/login", api.rf1, login="jano", pin="0000").json()["error"] == "bad_login"
    assert api.post("/v1/auth/login", api.rf1, login="nikto", pin="123456").status_code == 401
    assert api.post("/v1/auth/login", api.erp, login="jano", pin="123456").json()["error"] == "device_token_required"

    tok = api.login(api.rf1, "jano", "123456")
    me = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    assert me["user"]["login"] == "jano" and me["device_id"] == api.w.device
    assert "pick" in me["commands"] and "create_outbound_order" not in me["commands"]
    assert me["server_commit"] == server_commit()                        # review v19 #2 A15


def test_login_records_app_version(api, caplog):
    """Login writes the app version (User-Agent) to event_log and to the log; opening the app (/me) to the log."""
    caplog.set_level("INFO", logger="stowmesh.api")
    ua = {"Authorization": f"Bearer {api.rf1}", "User-Agent": "Stowmesh/0.1.0+9"}
    r = api.client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"}, headers=ua)
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    with api.w.db.connect() as c:
        row = c.one(f"SELECT user_id, device_id, payload FROM {S}.event_log "
                    "WHERE event_type = 'login' AND session_id = %(s)s", {"s": sid})
    assert row.device_id == api.w.device and json.loads(row.payload) == {"app": "Stowmesh/0.1.0+9"}
    assert "login: login='jano'" in caplog.text and "'Stowmesh/0.1.0+9'" in caplog.text
    caplog.clear()
    api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['token']}",
                                           "User-Agent": "Stowmesh/0.1.0+9"})
    assert "app: device=" in caplog.text and "'Stowmesh/0.1.0+9'" in caplog.text


def test_app_update(api, tmp_path, monkeypatch):
    """Update from the app: offered only with a set directory and a matching SHA-256; only a device may download."""
    import hashlib
    auth = {"Authorization": f"Bearer {api.rf1}"}
    get = api.client.get
    assert get("/v1/app/latest", headers=auth).json() == {"version": None}        # STOWMESH_APP_DIR not set
    assert get("/v1/app/latest").status_code == 401
    monkeypatch.setenv("STOWMESH_APP_DIR", str(tmp_path))
    apk = b"PK\x03\x04 nova verzia"
    (tmp_path / "app.apk").write_bytes(apk)
    assert get("/v1/app/latest", headers=auth).json() == {"version": None}        # app.json does not exist yet
    (tmp_path / "app.json").write_text(json.dumps({"version": "0.1.0+10", "sha256": "0" * 64}))
    assert get("/v1/app/latest", headers=auth).json() == {"version": None}        # does not match (upload in progress)
    assert get("/v1/app/apk", headers=auth).status_code == 404
    sha = hashlib.sha256(apk).hexdigest()
    (tmp_path / "app.json").write_text(json.dumps({"version": "0.1.0+10", "sha256": sha.upper()}))
    assert get("/v1/app/latest", headers=auth).json() == {"version": "0.1.0+10", "sha256": sha, "size": len(apk)}
    r = get("/v1/app/apk", headers=auth)
    assert r.status_code == 200 and r.content == apk and r.headers["x-stowmesh-sha256"] == sha
    assert r.headers["content-type"] == "application/vnd.android.package-archive"
    assert get("/v1/app/apk").status_code == 401
    (tmp_path / "app.json").write_text(json.dumps({"version": "posledná", "sha256": sha}))
    assert get("/v1/app/latest", headers=auth).json() == {"version": None}


def test_receipt_flow_over_http(api):
    w = api.w
    o = api.cmd("create_inbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-PRI-1",
                erp_doc_no="API-PRI-1", lines=[["1", "X100", "5"]])
    assert o.status_code == 200, o.text
    line = o.json()["lines"][0]["line_id"]

    jano = api.login(api.rf1, "jano", "123456")
    step = uuid.uuid4()
    r = api.cmd("receive", jano, step, inbound_line_id=line, qty=5, location_id=w.dock,
                best_before="2027-03-15")                             # like the scanner: expiry date from the package
    assert r.status_code == 200, r.text
    again = api.cmd("receive", jano, step, inbound_line_id=line, qty="5.000", location_id=w.dock,
                    best_before="2027-03-15")
    assert again.json()["replayed"] is True and again.json()["stock_id"] == r.json()["stock_id"]
    row = api.client.get(f"/v1/stock?location_id={w.dock}&item_id={w.x}",
                         headers={"Authorization": f"Bearer {jano}"}).json()["rows"]
    assert [x["best_before"] for x in row if x["stock_id"] == r.json()["stock_id"]] == ["2027-03-15"]
    assert w.stock(w.dock, w.x)[0] == 5                                  # the retry wrote nothing
    clash = api.cmd("receive", jano, step, inbound_line_id=line, qty=4, location_id=w.dock)
    assert (clash.status_code, clash.json()["error"]) == (409, "step_conflict")

    part = api.cmd("close_receipt_part", jano, order_id=o.json()["order_id"]).json()["part_id"]
    (seen,) = api.client.get(f"/v1/inbound-orders/{o.json()['order_id']}",
                             headers={"Authorization": f"Bearer {jano}"}).json()["parts"]
    assert (seen["part_id"], seen["status"], seen["send_no"]) == (part, "queued", 1)      # what the ERP confirms it with
    assert api.cmd("ack_receipt_part", api.erp, part_id=part).status_code == 200
    p = api.cmd("putaway", jano, stock_id=r.json()["stock_id"], qty=5, to_location_id=w.a1)
    assert p.status_code == 200, p.text
    assert w.stock(w.a1, w.x)[0] == 5


def test_close_receipt_with_difference_over_http(api):
    """Pilot test 20.12.: closing a receipt with a difference gave 500 — the error data carried Decimal quantities."""
    w = api.w
    o = api.cmd("create_inbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-PRI-DIFF",
                erp_doc_no="API-PRI-DIFF", lines=[["1", "X100", "6"]])
    line = o.json()["lines"][0]["line_id"]
    jano = api.login(api.rf1, "jano", "123456")
    assert api.cmd("receive", jano, inbound_line_id=line, qty=5, location_id=w.dock).status_code == 200
    r = api.cmd("close_receipt", jano, order_id=o.json()["order_id"])
    assert (r.status_code, r.json()["error"]) == (409, "discrepancies"), r.text
    assert r.json()["data"]["lines"] == [{"line_no": 1, "expected": "6.000", "received": "5.000"}]
    r = api.cmd("close_receipt", jano, order_id=o.json()["order_id"], confirm_discrepancies=True)
    assert (r.status_code, r.json()["status"]) == (200, "closed"), r.text


@pytest.mark.parametrize("code,status", [("bad_qty", 422), ("cart_not_empty", 409), ("not_found", 404)])
def test_T7_domain_error_data_of_every_kind_goes_over_http(api, monkeypatch, code, status):
    """Review v19 T7: a refusal whose data or message carries Decimal, date, datetime, UUID, a tuple, nesting or None
    reaches the scanner as JSON through the real app — never 500 (cf79096: Decimal in the data of close_receipt)."""
    from datetime import date, datetime, timezone
    from decimal import Decimal

    from stowmesh import domain
    from stowmesh.core import DomainError

    step = uuid.uuid4()
    data = {"qty": Decimal("2.500"), "day": date(2026, 3, 9), "at": datetime(2026, 3, 9, 8, 30, tzinfo=timezone.utc),
            "none": None, "codes": ("A", "B"), "step": step, "ok": False,
            "lines": [{"line_no": 1, "expected": Decimal("6"), "received": Decimal("5.250"), "best_before": None}]}

    def refuse(c, ctx, **kw):
        raise DomainError(code, "{qty} is not free on {day}", qty=Decimal("2.500"), day=date(2026, 3, 9), data=data)

    monkeypatch.setitem(domain.COMMANDS, "mark_full", refuse)
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("mark_full", jano, location_id=api.w.a1, item_id=api.w.x)
    assert r.status_code == status, r.text
    body = r.json()
    assert body["error"] == code and "2" in body["message"] and "2026" in body["message"]
    assert body["data"] == {"qty": "2.500", "day": "2026-03-09", "at": "2026-03-09T08:30:00+00:00", "none": None,
                            "codes": ["A", "B"], "step": str(step), "ok": False,
                            "lines": [{"line_no": 1, "expected": "6", "received": "5.250", "best_before": None}]}


def test_damaged_receipt_over_http(api):
    """Z67: the scanner sends goods condition; damaged goes only to quarantine."""
    w = api.w
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        quarantine = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="API-KAR", kind="quarantine"))
    o = api.cmd("create_inbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-PRI-DMG",
                erp_doc_no="API-PRI-DMG", lines=[["1", "X100", "2"]])
    line = o.json()["lines"][0]["line_id"]
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("receive", jano, inbound_line_id=line, qty=1, location_id=w.dock, condition="damaged")
    assert (r.status_code, r.json()["error"]) == (409, "quarantine_required")
    r = api.cmd("receive", jano, inbound_line_id=line, qty=1, location_id=quarantine, condition="damaged")
    assert r.status_code == 200, r.text
    assert (r.json()["condition"], r.json()["hold"]) == ("damaged", "DAMAGED")


def test_roles_and_domain_errors(api):
    w = api.w
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("create_outbound_order", jano, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-VYD-1",
                erp_doc_no="API-VYD-1", lines=[["1", "X100", "1"]])
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")
    ucto = api.login(api.rf2, "ucto", "567890")
    assert api.cmd("pick", ucto, task_id=1, qty=1, parcel_id=1).status_code == 403

    r = api.cmd("putaway", jano, stock_id=999999, qty=1, to_location_id=w.a1)
    assert (r.status_code, r.json()["error"]) == (404, "not_found")
    r = api.cmd("report_signal", jano, location_id=w.a1, kind="nesmysel")
    assert (r.status_code, r.json()["error"]) == (422, "bad_kind")


def test_invalid_request(api):
    jano = api.login(api.rf1, "jano", "123456")
    r = api.post("/v1/commands/putaway", jano, stock_id=1, qty=1)          # step_id missing
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert "step_id" in [f["field"] for f in r.json()["fields"]]
    r = api.cmd("putaway", jano, stock_id=1, qty=1, foo=1)                 # an unknown field is not ignored
    assert "foo" in [f["field"] for f in r.json()["fields"]]


def test_logout_and_relogin_revoke(api):
    first = api.login(api.rf2, "ucto", "567890")
    second = api.login(api.rf2, "ucto", "567890")                           # a new login ends the previous session
    me = lambda t: api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {t}"})  # noqa: E731
    assert me(first).status_code == 401 and me(second).status_code == 200
    assert api.post("/v1/auth/logout", second).status_code == 200
    assert me(second).status_code == 401
    assert api.post("/v1/auth/logout", api.erp).json()["error"] == "session_required"


def test_badge_login(api):
    """Personal badge instead of typing the login on the scanner: PIN stays and shares the bad-PIN limit with login."""
    db = api.w.db
    for code in ("RF-CARD", "RF-CARD2"):
        register_device(db, code, "scanner")
    rf, rf2 = issue_token(db, "RF-CARD"), issue_token(db, "RF-CARD2")
    login = lambda dev, badge, pin: api.post("/v1/auth/login", dev, badge=badge, pin=pin)  # noqa: E731
    card = set_badge(db, "ucto")
    assert len(card) == 12 and set(card) <= set(BADGE_ALPHABET)
    r = login(rf, card, "567890")
    assert r.status_code == 200, r.text
    assert r.json()["user"]["login"] == "ucto"
    assert login(rf, card, "000000").json()["error"] == "bad_login"
    assert login(rf, "NEZNAMA", "567890").json()["error"] == "bad_login"
    for body in ({"pin": "567890"}, {"login": "ucto", "badge": card, "pin": "567890"}):
        r = api.post("/v1/auth/login", rf, **body)                              # login or badge, exactly one
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    with pytest.raises(ValueError):
        set_badge(db, "jano", card)                                             # one badge = one person
    with pytest.raises(ValueError):
        set_badge(db, "nikto")
    assert set_badge(db, "ucto", " 004711 ") == "004711"                        # own code, e.g. an attendance card
    assert login(rf, card, "567890").status_code == 401                         # the old badge stopped working
    assert login(rf, "004711", "567890").status_code == 200

    for _ in range(5):                                                          # failures via badge lock the login too
        assert login(rf2, "004711", "000000").status_code == 401
    r = api.post("/v1/auth/login", rf2, login="ucto", pin="567890")
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")
    set_pin(db, "ucto", "567890")
    assert set_badge(db, "ucto", "") is None                                    # badge removed
    assert login(rf2, "004711", "567890").status_code == 401
    assert api.post("/v1/auth/login", rf2, login="ucto", pin="567890").status_code == 200


def test_my_language(api):
    jano = api.login(api.rf1, "jano", "123456")
    h = {"Authorization": f"Bearer {jano}"}
    put = lambda tok, lang: api.client.put("/v1/auth/me/lang", json={"lang": lang},  # noqa: E731
                                           headers={"Authorization": f"Bearer {tok}"})
    assert put(jano, "de").json() == {"lang": "de"}
    assert api.client.get("/v1/auth/me", headers=h).json()["user"]["lang"] == "de"
    again = api.login(api.rf2, "jano", "123456")                            # language follows the person elsewhere
    assert api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {again}"}).json()["user"]["lang"] == "de"
    for bad in ("DE", "deutsch", "d", "de-AT", "1a"):
        r = put(again, bad)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), bad
    assert put(again, None).json() == {"lang": None}                         # back to the device language
    assert put(api.rf1, "en").json()["error"] == "session_required"           # a device token has no person
    with pytest.raises(DatabaseError), api.w.db.begin() as c:                 # no other code format outside API either
        c.execute(f"UPDATE {S}.app_user SET lang = 'DE' WHERE login = 'jano'")


def test_my_sound_prefs(api):
    """V-Z4/Z5: a person picks sounds in the app, they are stored on the server and follow them to another device."""
    jano = api.login(api.rf1, "jano", "123456")
    put = lambda tok, body: api.client.put("/v1/auth/me/prefs", json=body,  # noqa: E731
                                           headers={"Authorization": f"Bearer {tok}"})
    me = lambda tok: api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()  # noqa: E731
    assert me(jano)["prefs"] == {}                                           # nothing chosen: app defaults
    sound = {"error": "chyba_krava", "ok": None, "done": "hotovo_2", "attention": None, "vibrate": False}
    assert put(jano, {"sound": sound}).json() == {"prefs": {"sound": sound}}
    again = api.login(api.rf2, "jano", "123456")
    assert me(again)["prefs"] == {"sound": sound}
    assert "prefs" not in me(again)["user"]
    for bad in ({"sound": {"ok": "ok_1"}},                                   # the error sound cannot be turned off
                {"sound": {"error": None}}, {"sound": {"error": "Chyba 1"}},
                {"sound": {"error": "x", "volume": 3}}, {"theme": "dark"}):
        r = put(again, bad)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), bad
    assert put(api.rf1, {"sound": sound}).json()["error"] == "session_required"
    assert put(again, {}).json() == {"prefs": {}}
    assert me(jano)["prefs"] == {}


def test_pin_lockout(api):
    set_pin(api.w.db, "vedúci", "432100")

    def try_pin(pin):
        return api.post("/v1/auth/login", api.rf2, login="vedúci", pin=pin)

    for _ in range(4):
        assert try_pin("0000").json()["error"] == "bad_login"
    assert try_pin("432100").status_code == 200                              # success resets the counter
    for _ in range(4):
        assert try_pin("0000").status_code == 401
    assert try_pin("0000").json()["error"] == "bad_login"                  # fifth failure in a row
    r = try_pin("432100")                                                    # even the correct PIN is now locked
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")
    set_pin(api.w.db, "vedúci", "432100")                                    # manager/admin sets a new PIN
    assert try_pin("432100").status_code == 200


def test_pin_lockout_parallel(api, monkeypatch):
    """Concurrent attempts: at most PIN_MAX_FAILURES PINs are checked, the rest get 429 (attempt taken before check)."""
    from stowmesh.api import auth
    with api.w.db.begin() as c:
        _insert(c, "app_user", dict(login="skladnik9", display_name="Skladník 9"))
    set_pin(api.w.db, "skladnik9", "432100")
    auth.register_device(api.w.db, "RF-PAR")                         # own device: other tests' failures
    rf = auth.issue_token(api.w.db, "RF-PAR")                       # count against the device for the whole window
    slow = auth.verify_pin
    monkeypatch.setattr(auth, "verify_pin", lambda pin, stored: (time.sleep(0.3), slow(pin, stored))[1])
    pins = ["0000"] * 11 + ["432100"]
    gate, codes = threading.Barrier(len(pins)), []

    def attempt(pin):
        gate.wait()
        r = api.post("/v1/auth/login", rf, login="skladnik9", pin=pin)
        codes.append((pin, r.status_code))

    threads = [threading.Thread(target=attempt, args=(p,)) for p in pins]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    checked = [c for c in codes if c[1] in (200, 401)]
    assert len(checked) <= auth.PIN_MAX_FAILURES, codes
    assert all(c == 429 for _, c in codes if c not in (200, 401)), codes
    with api.w.db.connect() as c:
        locked = c.scalar(f"SELECT locked_until FROM {auth.S}.pin_throttle WHERE subject = %(s)s",
                          {"s": auth._login_subject(c, "skladnik9")})
    assert (locked is None) == ((("432100", 200)) in codes), codes  # the lock is cleared only by a successful login


def test_full_pool_is_503(api):
    db = api.w.db.with_db(api.w.db.params["dbname"])
    db.pool_size, db.pool_timeout = 1, 0.2
    try:
        client = TestClient(create_app(db))
        with db.connect():                                                 # the only connection is borrowed
            r = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {api.erp}"})
        assert (r.status_code, r.json()["error"], r.headers["retry-after"]) == (503, "overloaded", "1")
        assert client.get("/v1/auth/me", headers={"Authorization": f"Bearer {api.erp}"}).status_code == 200
    finally:
        db.close()
