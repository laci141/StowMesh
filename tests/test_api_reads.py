"""HTTP API — reading state: stock by rows, item by code, item stock summary."""
import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.domain import _insert

S = "stowmesh"


class Reader:
    def __init__(self, w):
        self.w = w
        set_pin(w.db, "jano", "123456")
        self.client = TestClient(create_app(w.db))
        device = issue_token(w.db, "RF-01")
        self.device = device
        r = self.client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                             headers={"Authorization": f"Bearer {device}"})
        assert r.status_code == 200, r.text
        self.token = r.json()["token"]

    def get(self, path, token=None, **params):
        return self.client.get(path, params=params, headers={"Authorization": f"Bearer {token or self.token}"})

    def rows(self, path, **params):
        r = self.get(path, **params)
        assert r.status_code == 200, r.text
        return r.json()["rows"]


@pytest.fixture(scope="module")
def st(world):
    """X: 5 pcs at A-01, 4 on a tag in A-03, 2 pcs at the dock, no ERP confirmation; Y: 3 pcs at A-02 held (QC)."""
    w = world
    with w.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=w.x, barcode="8580001234567"), returning=False)
    (tag,) = w.tags(1)
    a1 = w.received_stock("X100", 5, to=w.a1)["to_stock_id"]
    tagged = w.received_stock("X100", 4, to=w.a3, tag_code=tag)["to_stock_id"]
    pending = w.received_stock("X100", 2, confirm=False)["stock_id"]
    held = w.received_stock("Y200", 3, to=w.a2, hold="QC")["to_stock_id"]
    return Reader(w), dict(a1=a1, tagged=tagged, pending=pending, held=held, tag=tag)


def test_read_requires_user(st):
    rd, _ = st
    assert rd.client.get("/v1/stock").status_code == 401
    r = rd.get("/v1/stock", token=rd.device)
    assert (r.status_code, r.json()["error"]) == (403, "login_required")


def test_stock_rows_and_filters(st):
    rd, s = st
    w = rd.w
    by_id = {r["stock_id"]: r for r in rd.rows("/v1/stock", item_id=w.x)}
    assert set(by_id) == {s["a1"], s["tagged"], s["pending"]}
    a1 = by_id[s["a1"]]
    assert (a1["location_code"], a1["place_code"], a1["qty"], a1["available"]) == ("A-01", "A-01", "5.000", "5.000")
    tg = by_id[s["tagged"]]
    assert (tg["location_kind"], tg["location_code"], tg["place_code"]) == ("tag", s["tag"], "A-03")
    pend = by_id[s["pending"]]
    assert pend["erp_pending"] is True and pend["available"] == "0.000"

    assert [r["stock_id"] for r in rd.rows("/v1/stock", location_code="a-03")] == [s["tagged"]]   # tag in a location
    assert [r["stock_id"] for r in rd.rows("/v1/stock", location_id=w.a3)] == [s["tagged"]]
    assert [r["stock_id"] for r in rd.rows("/v1/stock", tag_code=s["tag"].lower())] == [s["tagged"]]
    assert {r["stock_id"] for r in rd.rows("/v1/stock", barcode="8580001234567")} == set(by_id)
    assert {r["stock_id"] for r in rd.rows("/v1/stock", sku="X-100")} == set(by_id)

    held = rd.rows("/v1/stock", held="true")
    assert [(r["stock_id"], r["hold_code"], r["available"]) for r in held] == [(s["held"], "QC", "0.000")]
    assert s["held"] not in {r["stock_id"] for r in rd.rows("/v1/stock", held="false")}


def test_stock_paging(st):
    rd, _ = st
    all_ids = [r["stock_id"] for r in rd.rows("/v1/stock")]
    seen, after = [], 0
    while True:
        r = rd.get("/v1/stock", limit=2, after_id=after).json()
        seen += [x["stock_id"] for x in r["rows"]]
        if r["next_after_id"] is None:
            break
        after = r["next_after_id"]
    assert seen == all_ids == sorted(all_ids) and len(seen) >= 4
    assert rd.get("/v1/stock", limit=0).json()["error"] == "invalid_request"


def test_empty_rows_hidden_by_default(st):
    rd, _ = st
    w = rd.w
    with w.db.connect() as c:
        empty = c.column(f"SELECT id FROM {S}.stock WHERE qty = 0")
    assert empty                                                   # putaway emptied the dock rows
    shown = {r["stock_id"] for r in rd.rows("/v1/stock", limit=1000)}
    assert not shown & set(empty)
    assert set(empty) <= {r["stock_id"] for r in rd.rows("/v1/stock", include_empty="true", limit=1000)}


def test_items_lookup_and_summary(st):
    rd, _ = st
    w = rd.w
    assert [r["item_id"] for r in rd.rows("/v1/items", code="X-100")] == [w.x]
    assert [r["item_id"] for r in rd.rows("/v1/items", code="8580001234567")] == [w.x]
    assert rd.rows("/v1/items", code="NIC") == []

    x = rd.get(f"/v1/items/{w.x}/stock").json()
    assert x["sku"] == "X-100" and x["barcodes"] == ["8580001234567"]
    (wh,) = x["warehouses"]
    assert (wh["on_hand"], wh["available"], wh["erp_pending"], wh["held"]) == ("11.000", "9.000", "2.000", "0.000")
    y = rd.get(f"/v1/items/{w.y}/stock").json()["warehouses"][0]
    assert (y["on_hand"], y["available"], y["held"]) == ("3.000", "0.000", "3.000") and y["oldest_hold"]
    r = rd.get("/v1/items/999999/stock")
    assert (r.status_code, r.json()["error"]) == (404, "not_found")


def test_locations_lookup(st):
    rd, s = st
    w = rd.w
    (a1,) = rd.rows("/v1/locations", code=" a-01 ")
    assert (a1["location_id"], a1["code"], a1["parent_id"]) == (w.a1, "A-01", None)
    (tag,) = rd.rows("/v1/locations", code=s["tag"].lower())
    assert (tag["kind"], tag["parent_id"], tag["parent_code"], tag["tag_item_id"]) == ("tag", w.a3, "A-03", w.x)
    assert [r["location_id"] for r in rd.rows("/v1/locations", code="A-01", warehouse_id=w.wh)] == [w.a1]
    assert rd.rows("/v1/locations", code="NIKDE") == []
    assert [r["location_id"] for r in rd.rows("/v1/locations", code="]C0a-01\r\n")] == [w.a1]   # scanner prefix
    assert [r["stock_id"] for r in rd.rows("/v1/stock", location_code="]C0A-03")] == [s["tagged"]]


def test_locations_typed_code_and_issued_tag(st):
    """A code with an O/0 mix-up finds the only existing location (typed or scanned); the code of an issued tag
    from the legacy system returns issued (Z82)."""
    rd, _ = st
    w = rd.w
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        spoj = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="SP01", kind="storage"))
    r = rd.get("/v1/locations", code="SPO1").json()        # scan: the code in the system may have been typed by hand
    assert ([x["location_id"] for x in r["rows"]], r["code"], r["corrected_from"]) == ([spoj], "SP01", "SPO1")
    r = rd.get("/v1/locations", code="spoI", typed="true").json()
    assert ([x["location_id"] for x in r["rows"]], r["code"], r["corrected_from"]) == ([spoj], "SP01", "SPOI")
    assert rd.get("/v1/locations", code="SP01", typed="true").json()["corrected_from"] is None
    w.do("import_issued_tags", ctx=w.clerk_ctx, warehouse_id=w.wh, source="dochadzka", issued_lines=[
        {"code": "6514AT90", "item_code": "X100", "qty": 1, "issued_on": "2026-05-14", "issued_to": "Projekt 7"}])
    r = rd.get("/v1/locations", code="6514AT9O", typed="true").json()
    assert (r["rows"], r["code"], r["corrected_from"]) == ([], "6514AT90", "6514AT9O")
    iss = r["issued"]
    assert (iss["item_id"], iss["sku"], iss["qty"], iss["issued_on"], iss["issued_to"]) == (
        w.x, "X-100", "1.000", "2026-05-14", "Projekt 7")
    assert rd.get("/v1/locations", code="A-01").json()["issued"] is None


def test_scanned_barcode_forms(st):
    """The scanner sends EAN-13 as GTIN-14, GS1-128 with AI 01 or with a symbology identifier — the item is found."""
    rd, _ = st
    w = rd.w
    for code in ("]E08580001234567", "08580001234567", "0108580001234567", "]C10108580001234567\x1d10LOT7",
                 "(01)08580001234567(10)LOT7", " 8580001234567\n"):
        assert [r["item_id"] for r in rd.rows("/v1/items", code=code)] == [w.x], code
    assert {r["item_id"] for r in rd.rows("/v1/stock", barcode="08580001234567")} == {w.x}
    assert rd.rows("/v1/items", code="0108580001234568") == []                 # different GTIN
    assert rd.rows("/v1/items", code="858000123456") == []                    # a truncated code is not the same


def test_barcode_candidates():
    from stowmesh.core import barcode_candidates, scanned_code
    assert barcode_candidates("]E04006381333931") == ["4006381333931", "04006381333931"]
    assert barcode_candidates("012345678905") == ["012345678905", "00012345678905", "0012345678905"]
    assert barcode_candidates("96385074") == ["96385074", "00000096385074", "0000096385074", "000096385074"]
    assert barcode_candidates("01040063813339311724") == ["01040063813339311724", "04006381333931",
                                                          "4006381333931"]
    assert barcode_candidates("abc-1") == ["abc-1"]                        # a non-numeric code stays, case too
    assert scanned_code("]d2 10ax01a1 ") == "10AX01A1"


# ------------------------------------------------------------------ documents (after the stock test — they change it)

@pytest.fixture(scope="module")
def out(st):
    """Order OBJ-API for 3 pcs X: allocated, released, 1 pc picked into a parcel."""
    rd, _ = st
    w = rd.w
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBJ-API",
             erp_doc_no="OBJ-API", lines=[("1", "X100", 3)])
    w.do("allocate", order_id=o["order_id"])
    w.do("release", order_id=o["order_id"])
    parcel = w.do("open_parcel", order_id=o["order_id"], sscc="000000000000000888")["parcel_id"]
    with w.db.connect() as c:
        alloc = c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s", {"o": o["order_id"]})
    w.do("pick", task_id=w.task(alloc), qty=1, parcel_id=parcel)
    return o["order_id"], parcel


def test_inbound_orders(st):
    rd, _ = st
    rows = rd.rows("/v1/inbound-orders")
    assert [r["erp_doc_no"] for r in rows] == ["PRI00001", "PRI00002", "PRI00003", "PRI00004"]
    assert rows[0]["qty_expected"] == "5.000" and rows[0]["line_count"] == 1
    assert [r["erp_doc_no"] for r in rd.rows("/v1/inbound-orders", erp_doc_no="PRI00003")] == ["PRI00003"]
    by_status = rd.rows("/v1/inbound-orders", status=[rows[2]["status"], "cancelled"])
    assert rows[2]["order_id"] in [r["order_id"] for r in by_status]
    assert rd.rows("/v1/inbound-orders", status="cancelled") == []

    pending = rd.get(f"/v1/inbound-orders/{rows[2]['order_id']}").json()
    (line,) = pending["lines"]
    assert (line["sku"], line["uom"], line["qty_expected"], line["qty_received"]) == ("X-100", "ks", "2.000", "2.000")
    assert [(p["part_no"], p["status"], p["qty_received"]) for p in pending["parts"]] == [(1, "open", "2.000")]
    # the ramps and quarantines of the warehouse: the scanner names them ("scan the ramp, e.g. PRIJEM")
    assert "PRIJEM" in pending["receiving_places"] and "A-01" not in pending["receiving_places"]
    assert isinstance(pending["quarantine_places"], list)
    done = rd.get(f"/v1/inbound-orders/{rows[0]['order_id']}").json()
    assert [(p["status"], p["qty_received"]) for p in done["parts"]] == [("confirmed", "5.000")]
    assert rd.get("/v1/inbound-orders/999999").json()["error"] == "not_found"


def test_outbound_order_and_parcel(st, out):
    rd, _ = st
    order_id, parcel_id = out
    (row,) = rd.rows("/v1/outbound-orders", erp_doc_no="OBJ-API")
    assert (row["order_id"], row["qty_ordered"], row["qty_picked"], row["line_count"]) == (order_id, "3.000", "1.000", 1)
    assert order_id in [r["order_id"] for r in rd.rows("/v1/outbound-orders", status=row["status"])]

    o = rd.get(f"/v1/outbound-orders/{order_id}").json()
    assert o["status"] == row["status"] and o["ship_to"] is None
    (line,) = o["lines"]
    assert (line["sku"], line["qty_ordered"], line["qty_picked"]) == ("X-100", "3.000", "1.000")
    assert o["allocations"] and all(a["line_id"] == line["line_id"] for a in o["allocations"])
    assert [(p["parcel_id"], p["sscc"], p["units"]) for p in o["parcels"]] == [(parcel_id, "000000000000000888", "1.000")]

    by_sscc = rd.get("/v1/parcels/000000000000000888").json()
    by_id = rd.get(f"/v1/parcels/{parcel_id}").json()
    assert by_sscc == by_id and by_id["erp_doc_no"] == "OBJ-API"
    assert [(x["sku"], x["qty"]) for x in by_id["content"]] == [("X-100", "1.000")]
    assert rd.get("/v1/parcels/123456789012345678").status_code == 404
    assert rd.get("/v1/parcels/abc").json()["error"] == "invalid_request"


# ------------------------------------------------------------------ warehouse worker tasks

def test_work_pick(st, out):
    rd, _ = st
    w = rd.w
    order_id, _ = out
    rows = rd.rows("/v1/work/pick", order_id=order_id)
    assert rows and all(r["picker_id"] == w.worker and r["sku"] == "X-100" for r in rows)
    assert sum(float(r["qty_to_pick"]) for r in rows) == 2                  # 3 ordered, 1 picked
    assert {r["place_code"] for r in rows} <= {"A-01", "A-03"}
    (task_id,) = {r["task_id"] for r in rows}                               # one line = one task
    assert rows[0]["task_status"] == "in_progress" and rows[0]["task_done"] == "1.000"
    assert rd.rows("/v1/work/pick", order_id=999999) == []
    # spots of the whole order (pilot 11. 12.: the counter started from zero after returning to the document)
    places = rd.get("/v1/work/pick", order_id=order_id).json()["places"]
    with w.db.connect() as c:
        done, open_ = (c.scalar(f"SELECT COUNT(*) FROM stowmesh.allocation WHERE order_id = %(o)s AND status = '{s}'",
                                {"o": order_id}) for s in ("done", "open"))
    assert places == {"done": done, "total": done + open_} and places["total"] - places["done"] == len(rows)
    assert rd.get("/v1/work/pick", order_id=999999).json()["places"] == {"done": 0, "total": 0}
    assert "places" not in rd.get("/v1/work/pick").json()
    # the order's open parcel (pilot 16.12.: after returning to the document the scanner asked for a new label)
    with w.db.connect() as c:
        p = c.one("SELECT id, sscc FROM stowmesh.parcel WHERE outbound_order_id = %(o)s AND status = 'open' "
                  "ORDER BY id DESC", {"o": order_id})
    assert rd.get("/v1/work/pick", order_id=order_id).json()["parcel"] == \
        (None if p is None else {"parcel_id": p.id, "sscc": p.sscc})
    assert rd.get("/v1/work/pick", order_id=999999).json()["parcel"] is None
    assert "parcel" not in rd.get("/v1/work/pick").json()
    # list by orders (pilot 16.12.: hundreds of spot cards)
    (o,) = [x for x in rd.rows("/v1/work/pick/orders") if x["order_id"] == order_id]
    assert (o["places"], o["first_place"], o["mine"], o["later"]) == (len(rows), rows[0]["place_code"], True, 0)
    assert [(u["uom"], float(u["qty"])) for u in o["units"]] == [(rows[0]["uom"], 2)]

    t = rd.get(f"/v1/work/tasks/{task_id}").json()
    assert (t["kind"], t["status"], t["order_id"], t["qty_done"], t["assigned_to"]) == \
        ("pick", "in_progress", order_id, "1.000", w.worker)
    assert sum(float(p["qty_to_pick"]) for p in t["places"]) == 2
    assert rd.get("/v1/work/tasks/999999").json()["error"] == "not_found"


def test_work_putaway(st, out):
    rd, s = st
    (row,) = rd.rows("/v1/work/putaway", warehouse_id=rd.w.wh)            # only 2 unconfirmed pcs left at the dock
    assert (row["stock_id"], row["qty"], row["erp_pending"], row["place_code"]) == (s["pending"], "2.000", True, "PRIJEM")
    sug = row["suggestion"]                                                  # a tag counts toward the rack
    assert {sug["location_code"]} | {x["location_code"] for x in sug["others"]} == {"A-01", "A-03"}


def test_work_count(st, out):
    rd, s = st
    w = rd.w
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a3, w.a1, w.a2])["count_id"]
    rows = rd.rows("/v1/work/count", count_id=cid)
    assert [r["location_code"] for r in rows] == ["A-01", "A-02", "A-03"]   # without tag rows, by code
    assert all(r["status"] == "pending" and r["scope"] == "full" for r in rows)

    # round at a location: recorded items and tags without quantity (blind), after entry also the entered count
    by_code = {r["location_code"]: r["count_location_id"] for r in rows}
    a3 = rd.get(f"/v1/work/count/{by_code['A-03']}").json()
    assert a3["status"] == "pending"
    assert [(e["sku"], e["tag_code"], e["entered"], e["qty_counted"]) for e in a3["entries"]] == \
        [("X-100", s["tag"], False, None)]
    a2 = rd.get(f"/v1/work/count/{by_code['A-02']}").json()
    assert [(e["sku"], e["tag_code"], e["entered"]) for e in a2["entries"]] == [("Y-200", None, False)]
    w.do("count_scan", count_id=cid, location_id=w.a2, item_id=w.y, qty=2)
    a2 = rd.get(f"/v1/work/count/{by_code['A-02']}").json()
    assert a2["status"] == "counting"
    assert [(e["sku"], e["entered"], e["qty_counted"], e["needs_recount"]) for e in a2["entries"]] == \
        [("Y-200", True, "2.000", False)]
    assert not any("expected" in k for e in a2["entries"] for k in e)       # the worker does not see the quantity
    assert rd.get("/v1/work/count/999999").json()["error"] == "not_found"


# ------------------------------------------------------------------ signals, score, movement history

def test_signals_and_scores(st):
    rd, _ = st
    w = rd.w
    w.do("report_signal", location_id=w.a1, kind="not_found", item_id=w.x, note="API test")
    rows = rd.rows("/v1/signals", warehouse_id=w.wh, location_id=w.a1)
    mine = [r for r in rows if r["note"] == "API test"]
    assert [(r["kind"], r["location_code"], r["sku"], r["login"]) for r in mine] == [("not_found", "A-01", "X-100", "jano")]
    assert rd.rows("/v1/signals", warehouse_id=w.wh, item_id=w.y) == []

    sc = rd.get("/v1/signals/scores", warehouse_id=w.wh, min_score=0).json()
    hit = [r for r in sc["rows"] if (r["location_id"], r["item_id"]) == (w.a1, w.x)]
    assert hit and hit[0]["location_code"] == "A-01" and hit[0]["sku"] == "X-100" and hit[0]["score"] > 0
    assert [r["score"] for r in sc["rows"]] == sorted((r["score"] for r in sc["rows"]), reverse=True)

    with w.db.begin() as c:                                          # a worker without count rights sees no signals
        u = _insert(c, "app_user", dict(login="vozik", display_name="Vozíkár"))
        _insert(c, "user_role", dict(user_id=u, role="picker"), returning=False)
    picker = issue_token(w.db, "RF-01", "vozik")
    r = rd.get("/v1/signals", token=picker, warehouse_id=w.wh)
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")
    assert rd.get("/v1/signals/scores", token=picker, warehouse_id=w.wh).status_code == 403
    assert rd.get("/v1/movements", token=picker, item_id=w.x).status_code == 200


def test_movements(st, out):
    rd, s = st
    w = rd.w
    r = rd.get("/v1/movements", item_id=w.x).json()
    ids = [m["movement_id"] for m in r["rows"]]
    assert ids == sorted(ids, reverse=True) and r["next_before_id"] is None
    kinds = {m["kind"] for m in r["rows"]}
    assert {"receipt", "putaway", "pick"} <= kinds and all(m["sku"] == "X-100" for m in r["rows"])

    seen, before = [], None
    while True:
        q = {"item_id": w.x, "limit": 2} | ({"before_id": before} if before else {})
        page = rd.get("/v1/movements", **q).json()
        seen += [m["movement_id"] for m in page["rows"]]
        if page["next_before_id"] is None:
            break
        before = page["next_before_id"]
    assert seen == ids

    at_a3 = rd.rows("/v1/movements", location_id=w.a3)                # tag movements in A-03
    assert at_a3 and all(s["tag"] in (m["from_location_code"], m["to_location_code"]) or
                         "A-03" in (m["from_location_code"], m["to_location_code"]) for m in at_a3)
    assert [m["kind"] for m in rd.rows("/v1/movements", item_id=w.x, kind="pick")] == ["pick"]
    assert rd.get("/v1/movements").json()["error"] == "invalid_request"


# ------------------------------------------------------------------ the paper test 16.12. (Z6)

def test_paper_test_findings(st):
    """The order list names the customer; cart run and merge spot only in a warehouse that builds cart runs; a recount
    after "Not found" says why and for which order."""
    from stowmesh.core import set_status
    from stowmesh.domain import _allowed
    from stowmesh.pickrules import uses_runs
    rd, _ = st
    w = rd.w
    with w.db.connect() as c:
        assert not uses_runs(c)
    commands = rd.get("/v1/auth/me").json()["commands"]
    assert "pick" in commands and "take_next_run" not in commands and "merge_order" not in commands
    w.set("pick_assign", "push")
    try:
        assert "take_next_run" in rd.get("/v1/auth/me").json()["commands"]
    finally:
        w.set("pick_assign", "pull")

    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBJ-Z6", erp_doc_no="OBJ-Z6",
             lines=[("1", "X100", 1)], customer_ref="C-77", ship_to={"name": " Autoservis Novák s.r.o. "})
    plain = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBJ-Z6B",
                 erp_doc_no="OBJ-Z6B", lines=[("1", "X100", 1)], customer_ref="C-88")
    for x in (o, plain):
        w.do("allocate", order_id=x["order_id"])
        w.do("release", order_id=x["order_id"])
    by_id = {x["order_id"]: x for x in rd.rows("/v1/work/pick/orders")}
    assert by_id[o["order_id"]]["customer"] == "Autoservis Novák s.r.o."
    assert by_id[plain["order_id"]]["customer"] == "C-88"                  # no name in the address: ERP reference

    (row,) = rd.rows("/v1/work/pick", order_id=o["order_id"])
    with w.db.begin() as c:                      # the recount would take over the whole round from test_work_count
        c.allowed = _allowed(w.db, c)
        for cl in c.all(f"SELECT id, status FROM {S}.count_location WHERE location_id = %(l)s "
                        "AND status IN ('pending', 'counting')", {"l": row["location_id"]}):
            set_status(c, w.boss_ctx, "count_location", cl.id, cl.status, "cancelled", "koniec testu")
    w.do("pick_short", task_id=row["task_id"], location_id=row["location_id"])
    (cnt,) = [r for r in rd.rows("/v1/work/count") if r["count_kind"] == "recount" and r["item_id"] == w.x
              and r["location_id"] == row["location_id"]]
    why = cnt["why"]
    assert (why["reason"], why["erp_doc_no"], why["customer"]) == ("not_found", "OBJ-Z6", "Autoservis Novák s.r.o.")
    assert why["by"] and why["at"]
