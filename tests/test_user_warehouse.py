"""B3.4 (review v19 #2): the warehouses a person works in (user_warehouse; no row = every warehouse). The server refuses
commands on anything of another warehouse, a read naming another warehouse, shows a document of another warehouse as
not existing and leaves the other warehouses out of lists — one place for the commands (check_command), one for a
warehouse named in a read (the principal), list_filter / check_row for the reads."""
import json
import re
import uuid

import pytest

from stowmesh.admin import ASSIGNABLE, put_user
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.core import Ctx
from stowmesh.domain import DomainError, _insert
from tests.test_api import Api

S = "stowmesh"
FOREIGN = "You do not work in this warehouse"


@pytest.fixture(scope="module")
def two(world):
    w = world
    with w.db.begin() as c:
        w.wh2 = _insert(c, "warehouse", dict(code="WB", name="Sklad B"))
        admin = put_user(c, login="spravca2", name="Správca", roles=["admin"])["user_id"]
        roles = [r for r in ASSIGNABLE if r != "admin"]
        w.only_a = put_user(c, login="anna", name="Anna z A", roles=roles, warehouse_ids=[w.wh])["user_id"]
        w.only_b = put_user(c, login="boris", name="Boris z B", roles=roles, warehouse_ids=[w.wh2])["user_id"]
    w.admin2_ctx = Ctx(user_id=admin)
    w.loc_b = w.do("create_location", ctx=w.admin2_ctx, code="B-01", zone_code="BZ", warehouse_id=w.wh2)["location_id"]
    o = w.do("create_inbound_order", warehouse_id=w.wh2, erp_system_id=w.erp, erp_doc_id="UW-B-1",
             erp_doc_no="UW-B-1", lines=[["1", "X100", "5"]])
    w.order_b, w.line_b = o["order_id"], o["lines"][0]["line_id"]
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="UW-A-1",
             erp_doc_no="UW-A-1", lines=[["1", "X100", "5"]])
    w.order_a, w.line_a = o["order_id"], o["lines"][0]["line_id"]
    w.api = Api(w)
    set_pin(w.db, "anna", "314159")
    set_pin(w.db, "boris", "271828")
    set_pin(w.db, "spravca2", "161803")
    w.anna = w.api.login(w.api.rf1, "anna", "314159")
    w.boris = w.api.login(w.api.rf2, "boris", "271828")
    register_device(w.db, "RF-03", "scanner")
    w.boss = w.api.login(issue_token(w.db, "RF-03"), "spravca2", "161803")   # one person on one device
    return w


def _web(w):
    """One office web for the module (its users are created once)."""
    from tests.test_web import Web
    if getattr(w, "uw_web", None) is None:
        w.uw_web = Web(w)
    return w.uw_web


def get(w, token, path, **q):
    return w.api.client.get(path, params=q, headers={"Authorization": f"Bearer {token}"})


def whs_of(w, login):
    with w.db.connect() as c:
        return sorted(c.column(f"SELECT x.warehouse_id FROM {S}.user_warehouse x JOIN {S}.app_user u "
                               "ON u.id = x.user_id WHERE u.login = %(l)s", {"l": login}))


def test_save_user_sets_the_warehouses(two):
    w = two
    r = w.do("save_user", ctx=w.admin2_ctx, login="cyril", name="Cyril", roles=["picker"], warehouse_ids=[w.wh2, w.wh2])
    assert r["warehouse_ids"] == [w.wh2] and whs_of(w, "cyril") == [w.wh2]
    r = w.do("save_user", ctx=w.admin2_ctx, login="cyril", name="Cyril", roles=["picker"])     # not given = unchanged
    assert r["warehouse_ids"] == [w.wh2]
    w.do("save_user", ctx=w.admin2_ctx, login="cyril", name="Cyril", roles=["picker"], warehouse_ids=[w.wh, w.wh2])
    assert whs_of(w, "cyril") == sorted([w.wh, w.wh2])
    w.do("save_user", ctx=w.admin2_ctx, login="cyril", name="Cyril", roles=["picker"], warehouse_ids=[])
    assert whs_of(w, "cyril") == []                                        # [] = every warehouse
    with pytest.raises(DomainError) as e:
        w.do("save_user", ctx=w.admin2_ctx, login="cyril", name="Cyril", roles=["picker"], warehouse_ids=[9999])
    assert e.value.code == "not_found" and whs_of(w, "cyril") == []


def test_me_lists_only_the_own_warehouses(two):
    w = two
    assert get(w, w.anna, "/v1/auth/me").json()["warehouse_ids"] == [w.wh]
    assert get(w, w.boris, "/v1/auth/me").json()["warehouse_ids"] == [w.wh2]
    assert get(w, w.boss, "/v1/auth/me").json()["warehouse_ids"] == sorted([w.wh, w.wh2])   # no row = every one
    users = {u["login"]: u for u in get(w, w.boss, "/v1/users").json()["rows"]}
    assert (users["anna"]["warehouse_ids"], users["spravca2"]["warehouse_ids"]) == ([w.wh], [])


def test_commands_on_another_warehouse_are_refused(two):
    w = two
    api = w.api
    for args in (dict(inbound_line_id=w.line_b, qty=1, location_id=w.loc_b),        # the line and the place of B
                 dict(inbound_line_id=w.line_b, qty=1, location_id=w.dock),         # only the line of B
                 dict(inbound_line_id=w.line_a, qty=1, location_id=w.loc_b)):       # only the place of B
        r = api.cmd("receive", w.anna, **args)
        assert (r.status_code, r.json()["error"], r.json()["message"]) == (403, "forbidden", FOREIGN), args
    assert api.cmd("close_receipt", w.anna, order_id=w.order_b).status_code == 403     # order_id of receiving = a receipt
    r = api.cmd("create_location", w.anna, code="A-77", zone_code="A", warehouse_id=w.wh2)
    assert r.status_code == 403
    assert api.cmd("save_user", w.boss, login="dana", name="Dana", roles=["picker"],
                   warehouse_ids=[w.wh2]).status_code == 200                       # the administrator of every warehouse
    # a person of one warehouse need not send it where it is optional (two warehouses: otherwise warehouse_required)
    r = api.cmd("create_location", w.anna, code="A-77", zone_code="A")
    assert r.status_code == 200 and r.json()["warehouse_id"] == w.wh
    ok = api.cmd("receive", w.anna, inbound_line_id=w.line_a, qty=1, location_id=w.dock)
    assert ok.status_code == 200, ok.text
    ok = api.cmd("receive", w.boris, inbound_line_id=w.line_b, qty=1, location_id=w.loc_b)
    assert ok.status_code == 200, ok.text
    assert w.stock(w.loc_b, w.x)[0] == 1                                    # only Boris's receipt is in B


def test_reads_of_another_warehouse(two):
    w = two
    # a document of B does not exist for Anna — the same answer as a non-existing one
    r = get(w, w.anna, f"/v1/inbound-orders/{w.order_b}")
    assert (r.status_code, r.json()["error"]) == (404, "not_found")
    assert get(w, w.boris, f"/v1/inbound-orders/{w.order_b}").status_code == 200
    # lists without a warehouse: only the own one
    ids = {x["order_id"] for x in get(w, w.anna, "/v1/inbound-orders", limit=500).json()["rows"]}
    assert w.order_a in ids and w.order_b not in ids
    ids = {x["order_id"] for x in get(w, w.boss, "/v1/inbound-orders", limit=500).json()["rows"]}
    assert {w.order_a, w.order_b} <= ids
    assert {z["warehouse_id"] for z in get(w, w.anna, "/v1/zones").json()["rows"]} == {w.wh}
    assert get(w, w.anna, "/v1/locations", code="B-01").json()["rows"] == []          # a place of B is unknown to A
    assert [x["location_id"] for x in get(w, w.boris, "/v1/locations", code="B-01").json()["rows"]] == [w.loc_b]
    assert get(w, w.anna, "/v1/scan", code="B-01").json()["kind"] == "unknown"
    assert get(w, w.boris, "/v1/scan", code="B-01").json()["kind"] == "location"
    stock_a = get(w, w.anna, "/v1/stock", item_id=w.x, limit=500).json()["rows"]
    assert stock_a and {x["warehouse_id"] for x in stock_a} == {w.wh}
    whs = [x["warehouse_id"] for x in get(w, w.anna, f"/v1/items/{w.x}/stock").json()["warehouses"]]
    assert whs == [w.wh]


def routes(rs, prefix=""):
    """(prefix, route) of every route of the app — FastAPI 0.165 keeps included routers unflattened."""
    for r in rs:
        if hasattr(r, "original_router"):
            yield from routes(r.original_router.routes, prefix + r.include_context.prefix)
        elif hasattr(r, "dependant"):
            yield prefix, r


def test_every_read_naming_another_warehouse_is_refused(two):
    """One place (the principal) for every read with a warehouse in the query: none is forgotten."""
    w = two
    def names(d):
        return {p.name for p in d.query_params + d.path_params}.union(*(names(s) for s in d.dependencies))

    named = []
    for prefix, route in routes(w.api.client.app.routes):
        if "GET" not in route.methods or not (prefix + route.path).startswith("/v1/"):
            continue
        if "warehouse_id" not in names(route.dependant):
            continue
        path = prefix + route.path
        for name in route.param_convertors:
            path = path.replace("{" + name + "}", "1")
        named.append(path)
        r = get(w, w.anna, path, warehouse_id=w.wh2)
        assert (r.status_code, r.json().get("message")) == (403, FOREIGN), path
        mine = get(w, w.anna, path, warehouse_id=w.wh)
        assert mine.status_code == 422 or mine.json().get("message") != FOREIGN, path
    assert len(named) >= 20 and "/v1/work/pick" in named and "/v1/sync/codes" in named


def test_web_command_on_another_warehouse_is_refused(two):
    from types import SimpleNamespace

    from stowmesh.api.auth import authenticate
    from stowmesh.web.orders import do
    w = two
    me = SimpleNamespace(who=authenticate(w.db, w.anna))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=w.db)))
    res, error = do(request, me, "close_receipt", str(uuid.uuid4()), order_id=w.order_b)
    assert res is None and str(error) == FOREIGN + "."


def test_web_users_page_sets_the_warehouses(two):
    """With more than one warehouse the administrator ticks the warehouses of a person; nothing ticked = every warehouse."""
    w = two
    web = _web(w)
    ac = web.client()
    assert web.login(ac, "spravca2", "161803").status_code == 303
    page = ac.get("/web/users?edit=anna").text
    assert 'name="warehouses_shown"' in page
    assert re.search(rf'value="{w.wh}" checked> \S+', page) and not re.search(rf'value="{w.wh2}" checked', page)
    with w.db.connect() as c:
        code_a = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": w.wh})
    row = re.search(rf'<tr id="user-{w.only_a}".*?</tr>', page, re.S).group(0)
    assert f">{code_a}</td>" in row and ">WB</td>" not in row

    def save(*whs):
        page = ac.get("/web/users?edit=cyril").text
        step = re.search(r'name="step" value="([0-9a-f-]{36})"', page).group(1)
        return ac.post("/web/users", data={"csrf": ac.cookies.get("sm_csrf"), "step": step, "action": "save",
                                           "login": "cyril", "name": "Cyril", "roles": ["picker"], "active": "1",
                                           "warehouses_shown": "1", "warehouses": [str(x) for x in whs]})

    r = save(w.wh, w.wh2)
    assert (r.status_code, r.headers["location"]) == (303, "/web/users?edit=cyril&done=saved")
    assert whs_of(w, "cyril") == sorted([w.wh, w.wh2])
    assert save().status_code == 303 and whs_of(w, "cyril") == []
    assert "všetky sklady" in ac.get("/web/users").text
    r = save(9999)
    assert r.status_code == 409 and "9999" in r.text and whs_of(w, "cyril") == []



# what only warehouse B has: its documents (UW-B-…), its name and code, its place
B_MARK = re.compile(r"UW-B-|Sklad B|\bWB\b|\bB-01\b")


@pytest.fixture(scope="module")
def b_world(two):
    """Data of warehouse B on every kind of page: an issue order in a wave, a movement on B-01, a count, a print of
    tags and a message to the ERP given up — besides the receipt UW-B-1 and the place B-01 of the fixture two."""
    w = two
    o = w.do("create_outbound_order", warehouse_id=w.wh2, erp_system_id=w.erp, erp_doc_id="UW-B-OUT",
             erp_doc_no="UW-B-OUT", lines=[["1", "X100", "1"]])
    w.out_b = o["order_id"]
    w.do("receive", inbound_line_id=w.line_b, qty=1, location_id=w.loc_b)
    w.do("create_count", warehouse_id=w.wh2, location_ids=[w.loc_b])
    w.do("print_tags", ctx=w.admin2_ctx, warehouse_id=w.wh2, count=1)
    with w.db.begin() as c:
        w.wave_b = _insert(c, "wave", dict(warehouse_id=w.wh2))
        _insert(c, "status_history", dict(entity="wave", entity_id=w.wave_b, to_status="open"), returning=False)
        c.execute(f"UPDATE {S}.outbound_order SET wave_id = %(w)s WHERE id = %(o)s", {"w": w.wave_b, "o": w.out_b})
        w.msg_b = _insert(c, "outbox_message", dict(erp_system_id=w.erp, message_type="receipt.progress",
                                                    aggregate_kind="inbound_order", aggregate_id=w.order_b, seq=900,
                                                    payload=json.dumps({}), status="dead", attempts=5,
                                                    last_error="UW-B-ERR"))
    web = _web(w)
    w.ac_anna, w.ac_boris = web.client(), web.client()
    assert web.login(w.ac_anna, "anna", "314159").status_code == 303
    assert web.login(w.ac_boris, "boris", "271828").status_code == 303
    return w


def _web_gets(w):
    """Every GET page of the office web with its ID parameters naming a document of warehouse B."""
    ids = {"location_id": w.loc_b, "item_id": w.x, "wave_id": w.wave_b, "batch_id": 999999, "new_goods_id": 999999,
           "seq": 1, "job_id": 999999}
    out = []
    for prefix, route in routes(_web(w).app.routes):
        path = prefix + route.path
        if "GET" not in route.methods or not path.startswith("/web/") or path in ("/web/login", "/web/sso") \
                or "{token}" in path:
            continue
        for name in route.param_convertors:
            value = (w.order_b if path.startswith("/web/receipts/") else w.out_b) if name == "order_id" else ids[name]
            path = path.replace("{" + name + "}", str(value))
        out.append(path)
    return out


def test_web_pages_show_only_the_own_warehouses(b_world):
    """B3.4 on the office web (review run 267): a person of warehouse A sees nothing of warehouse B on any page — not
    in a list, not in the choice of the warehouse, not by the ID of B's document, not with ?warehouse=B, not in an
    export. Every GET page of the web is walked, so a new page cannot forget it."""
    w = b_world
    pages = _web_gets(w)
    assert len(pages) >= 35 and f"/web/receipts/{w.order_b}" in pages and f"/web/waves/{w.wave_b}" in pages
    for path in pages:
        for q in ({}, {"warehouse": w.wh2, "view": "all"}, {"warehouse": w.wh2, "format": "csv"}, {"format": "csv"}):
            r = w.ac_anna.get(path, params=q)
            assert r.status_code < 500, (path, q, r.status_code)
            found = B_MARK.search(r.text)
            assert found is None, (path, q, r.text[max(0, found.start() - 200):found.end() + 100])
    # a document of B is not there — the same page as for an ID that does not exist
    for path in (f"/web/receipts/{w.order_b}", f"/web/orders/{w.out_b}", f"/web/waves/{w.wave_b}",
                 f"/web/location/{w.loc_b}", f"/web/location/{w.loc_b}/edit"):
        assert w.ac_anna.get(path).status_code == 404, path
    assert "UW-A-1" in w.ac_anna.get("/web/receipts", params={"view": "all"}).text       # her own warehouse she sees


def test_web_pages_of_warehouse_b_show_it_to_its_person(b_world):
    """The other side of the walk above: the same pages show B's data to Boris of B — the markers are really there."""
    w = b_world
    for path, q in (("/web/receipts", {"view": "all"}), (f"/web/receipts/{w.order_b}", {}),
                    ("/web/orders", {"view": "all"}), (f"/web/orders/{w.out_b}", {}), (f"/web/waves/{w.wave_b}", {}),
                    ("/web/movements", {}), (f"/web/location/{w.loc_b}", {}), (f"/web/item/{w.x}", {}),
                    ("/web/erp-queue", {}), ("/web/labels", {})):
        r = w.ac_boris.get(path, params=q)
        assert r.status_code == 200 and B_MARK.search(r.text), (path, r.status_code)
    assert "UW-A-1" not in w.ac_boris.get("/web/receipts", params={"view": "all"}).text


def test_erp_messages_of_another_warehouse(b_world):
    """The queue to the ERP: a message of a document of B is not listed for Anna (web and API) and she can neither
    return it to the queue nor resolve it; Boris of B sees it."""
    w = b_world
    page = w.ac_anna.get("/web/erp-queue").text
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', page)
    r = w.ac_anna.post("/web/erp-queue", data={"csrf": w.ac_anna.cookies.get("sm_csrf"), "action": "requeue",
                                               "message": str(w.msg_b), "step": step.group(1) if step else ""})
    assert r.status_code == 403
    rows = get(w, w.anna, "/v1/outbox", status="dead").json()["rows"]
    assert w.msg_b not in {x["message_id"] for x in rows}
    assert w.msg_b in {x["message_id"] for x in get(w, w.boris, "/v1/outbox", status="dead").json()["rows"]}
    auth = {"Authorization": f"Bearer {w.anna}"}
    assert w.api.client.post(f"/v1/outbox/{w.msg_b}/requeue", headers=auth).status_code == 404
    r = w.api.client.post(f"/v1/outbox/{w.msg_b}/resolve", headers=auth, json={"note": "x"})
    assert r.status_code == 404
    assert get(w, w.anna, "/v1/inbox").json()["rows"] == []        # a message from the ERP has no warehouse yet
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbox_message WHERE id = %(m)s", {"m": w.msg_b}) == "dead"
