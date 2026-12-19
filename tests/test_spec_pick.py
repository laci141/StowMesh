"""Picking on the handheld per the specification (docs/decisions.md, ch. 6) — layer S (server).

Each test carries a behaviour ID from the specification; the app tests the same IDs in app/test/spec_pick_test.dart.
Both dialects, invariant checker after the module (conftest)."""
import base64
import hashlib
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.ddl import upgrade_pick17
from stowmesh.domain import DomainError

S = "stowmesh"


def _sscc():
    return f"88{uuid.uuid4().int % 10**16:016d}"


def _picker(w):
    """HTTP client of a logged-in warehouse worker (jano) on the handheld."""
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    assert r.status_code == 200, r.text
    return client, {"Authorization": f"Bearer {r.json()['token']}"}


def _order(w, qty=4, customer=None, **extra):
    doc = w.next_doc("SP")
    if customer:
        extra["ship_to"] = {"name": customer}
    extra.setdefault("lines", [("1", "X100", qty)])
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               **extra)["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    return oid


def _alloc(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})


def _parcel(w, pid):
    with w.db.connect() as c:
        return c.one(f"SELECT status, outbound_order_id, cancel_reason FROM {S}.parcel WHERE id = %(p)s", {"p": pid})


@pytest.fixture(scope="module")
def stocked(world):
    world.received_stock("X100", 40, to=world.a1)
    return world


def test_v_b3_one_open_parcel(stocked):
    """V-B3: an order has at most one open parcel. A new label while one is open -> question (parcel_still_open);
    Yes (close_open) -> the old one is closed, the new one is opened. An empty old one is cancelled instead."""
    w = stocked
    oid = _order(w)
    s1, s2, s3 = _sscc(), _sscc(), _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=oid, sscc=s2, close_open=False)
    assert e.value.code == "parcel_still_open"
    assert e.value.data == {"parcel_id": p1, "sscc": s1}
    p2 = w.do("open_parcel", order_id=oid, sscc=s2, close_open=True)["parcel_id"]
    assert _parcel(w, p1).status == "closed" and _parcel(w, p2).status == "open"
    p3 = w.do("open_parcel", order_id=oid, sscc=s3, close_open=True)["parcel_id"]
    assert _parcel(w, p2).status == "cancelled"                        # an empty one is cancelled, not closed
    assert _parcel(w, p3).status == "open"
    # without close_open (packing station, web) the rule does not apply; the core is universal
    p4 = w.do("open_parcel", order_id=oid, sscc=_sscc())["parcel_id"]
    assert _parcel(w, p3).status == "open" and _parcel(w, p4).status == "open"


def test_v_b5_cancelled_label_reused(stocked):
    """V-B5: closing an empty parcel cancels it; its label can be reused for the same or another order."""
    w = stocked
    a, b = _order(w, 1), _order(w, 1)
    s = _sscc()
    p = w.do("open_parcel", order_id=a, sscc=s, close_open=False)["parcel_id"]
    assert w.do("close_parcel", parcel_id=p)["status"] == "cancelled"
    again = w.do("open_parcel", order_id=a, sscc=s, close_open=False)
    assert again == {"parcel_id": p, "reused": True} and _parcel(w, p).status == "open"
    assert w.do("close_parcel", parcel_id=p)["status"] == "cancelled"
    other = w.do("open_parcel", order_id=b, sscc=s, close_open=False)
    assert other["parcel_id"] == p
    r = _parcel(w, p)
    assert (r.status, r.outbound_order_id, r.cancel_reason) == ("open", b, None)
    w.do("pick", task_id=w.task(_alloc(w, b)), qty=1, parcel_id=p)
    # the label of a parcel with goods (open or closed) is not reused
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=a, sscc=s, close_open=False)
    assert e.value.code == "duplicate_sscc"


def test_v_b6_reopen_closed_parcel(stocked):
    """V-B6: a parcel of my order closed by mistake can be reopened while the order is not packed; another open
    parcel is closed at that moment (V-B3)."""
    w = stocked
    oid = _order(w, 2)
    p1 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)
    w.do("close_parcel", parcel_id=p1)
    p2 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p2)
    with pytest.raises(DomainError) as e:
        w.do("reopen_parcel", parcel_id=p1, close_open=False)
    assert e.value.code == "parcel_still_open" and e.value.data["parcel_id"] == p2
    assert w.do("reopen_parcel", parcel_id=p1, close_open=True)["status"] == "open"
    assert (_parcel(w, p1).status, _parcel(w, p2).status) == ("open", "closed")
    # after packing (confirmed to the ERP) nothing can be reopened
    w.do("close_parcel", parcel_id=p1)
    w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    with pytest.raises(DomainError) as e:
        w.do("reopen_parcel", parcel_id=p1, close_open=True)
    assert e.value.code == "bad_state"


def test_v_b1_v_l3_unfinished_order_api(stocked):
    """V-B1 + V-L3 + V-B7 over HTTP: an order in progress (parcel left open, nothing is closed) is on top of the list
    with the tail of the open parcel; the parcel tells its state and owner; the worker may reopen the parcel (V-B6)."""
    w = stocked
    client, h = _picker(w)
    oid = _order(w, 3, customer="Auto Novák")
    s1 = _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)

    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    n_mine = sum(x["mine"] for x in rows)
    assert all(x["mine"] for x in rows[:n_mine])                         # my in-progress orders on top
    (o,) = [x for x in rows if x["order_id"] == oid]
    assert o["mine"] and o["open_parcel"] == s1
    assert all(x["open_parcel"] is None for x in rows if not x["mine"])
    assert client.get("/v1/work/pick", params={"order_id": oid}, headers=h).json()["parcel"]["sscc"] == s1

    p = client.get(f"/v1/parcels/{s1}", headers=h).json()
    assert (p["status"], p["outbound_order_id"], p["customer"]) == ("open", oid, "Auto Novák")

    step = {"step_id": str(uuid.uuid4()), "parcel_id": p1}
    r = client.post("/v1/commands/close_parcel", json=step, headers=h)
    assert r.status_code == 200, r.text
    r = client.post("/v1/commands/reopen_parcel", json={"step_id": str(uuid.uuid4()), "parcel_id": p1,
                                                        "close_open": False}, headers=h)
    assert r.status_code == 200, r.text                                  # the warehouse worker (picker) may
    assert _parcel(w, p1).status == "open"
    r = client.post("/v1/commands/open_parcel", json={"step_id": str(uuid.uuid4()), "order_id": oid,
                                                      "sscc": _sscc(), "close_open": False}, headers=h)
    assert (r.status_code, r.json()["error"], r.json()["data"]["sscc"]) == (409, "parcel_still_open", s1)


def test_v_l3_done_order_open_parcel_stays_listed(stocked):
    """V-L3 (test #70 R2): a picked order whose parcel stayed open ("Back" after the last piece) stays on top of my
    list as "done · close the parcel" until I close the parcel; the detail returns the parcel; after closing it is gone.
    The split-order part is tested in test_order_parts."""
    w = stocked
    client, h = _picker(w)
    oid = _order(w, 1, customer="Autoservis Novák")
    s1 = _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)

    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    (o,) = [x for x in rows if x["order_id"] == oid]
    assert (o["done"], o["mine"], o["open_parcel"], o["places"], o["customer"]) == (True, True, s1, 0,
                                                                                   "Autoservis Novák")
    assert rows.index(o) < next((i for i, x in enumerate(rows) if not x["mine"]), len(rows))   # on top
    assert all(x["done"] is False for x in rows if x["order_id"] != oid and x["places"] > 0)
    detail = client.get("/v1/work/pick", params={"order_id": oid}, headers=h).json()
    assert detail["rows"] == [] and detail["parcel"] == {"parcel_id": p1, "sscc": s1}

    r = client.post("/v1/commands/close_parcel", json={"step_id": str(uuid.uuid4()), "parcel_id": p1}, headers=h)
    assert r.status_code == 200, r.text
    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    assert oid not in [x["order_id"] for x in rows]


def test_v_l4_urgent_order(stocked):
    """V-L4: a priority order (priority above the normal 50) has the urgent flag and is listed above normal ones."""
    w = stocked
    client, h = _picker(w)
    normal, urgent = _order(w, 1), _order(w, 1, priority=90)
    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    flags = {x["order_id"]: x["urgent"] for x in rows}
    assert flags[normal] is False and flags[urgent] is True
    ids = [x["order_id"] for x in rows if not x["mine"]]
    assert ids.index(urgent) < ids.index(normal)


def test_v_o1_v_o3_order_overview(stocked):
    """V-O1 + V-O3: order detail for the handheld — parcels with piece and line counts (cancelled ones split by state),
    lines with unit of measure and open reservations with location (what is still missing and where)."""
    w = stocked
    client, h = _picker(w)
    oid = _order(w, lines=[("1", "X100", 2), ("2", "X100", 3)])
    p1 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    with w.db.connect() as c:
        first = c.scalar(f"SELECT MIN(a.id) FROM {S}.allocation a JOIN {S}.outbound_line l ON l.id = a.outbound_line_id "
                         f"WHERE a.order_id = %(o)s AND l.line_no = '1'", {"o": oid})
    w.do("pick", task_id=w.task(first), qty=2, parcel_id=p1)
    w.do("close_parcel", parcel_id=p1)
    empty = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("close_parcel", parcel_id=empty)                                 # empty -> cancelled

    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    parcels = {p["parcel_id"]: p for p in d["parcels"]}
    assert (parcels[p1]["status"], float(parcels[p1]["units"]), parcels[p1]["item_count"]) == ("closed", 2, 1)
    assert parcels[empty]["status"] == "cancelled" and parcels[empty]["item_count"] == 0
    lines = {str(ln["line_no"]): ln for ln in d["lines"]}
    assert lines["1"]["uom"] == "ks" and float(lines["1"]["qty_picked"]) == 2
    assert float(lines["2"]["qty_picked"]) == 0
    left = [a for a in d["allocations"] if a["line_id"] == lines["2"]["line_id"]]
    assert left and all(a["location_code"] for a in left)


def test_p1_2_p1_4_order_and_line_note(stocked):
    """P1.2, P1.4: the order note from the ERP (also long, multi-line) and the line note reach the warehouse; the
    handheld gets them in the order list and in picking lines; a new version changes them, an empty note = none."""
    w = stocked
    client, h = _picker(w)
    long_note = "Zákazník: zvolen denná\nvolať pred príchodom " + "x" * 3900
    oid = _order(w, lines=[("1", "X100", 1), ("2", "X100", 1)], note=long_note,
                 line_notes={"2": "  iba originál balenie  "})
    rows = {x["order_id"]: x for x in client.get("/v1/work/pick/orders", headers=h).json()["rows"]}
    assert rows[oid]["note"] == long_note
    pick = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()
    assert pick["note"] == long_note                                      # when the order is opened
    assert sorted((x["line_note"] or "") for x in pick["rows"]) == ["", "iba originál balenie"]
    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    assert d["note"] == long_note
    assert {str(ln["line_no"]): ln["note"] for ln in d["lines"]} == {"1": None, "2": "iba originál balenie"}

    w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 1), ("2", "X100", 1)],
         note="   ", line_notes={"1": "zabaliť zvlášť"})
    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    assert d["note"] is None
    assert {str(ln["line_no"]): ln["note"] for ln in d["lines"]} == {"1": "zabaliť zvlášť", "2": None}

    for bad in ({"note": "x" * 4001}, {"line_notes": {"1": "x" * 1001}}, {"line_notes": {"9": "neznámy riadok"}}):
        with pytest.raises(DomainError) as e:
            _order(w, **bad)
        assert e.value.code == "bad_payload", bad


def test_p3_3_other_item_codes_search(stocked):
    """P3.3: an item has extra codes with a kind (catalogue, PLU, OE, TecDoc, customer…) from the ERP; search works by
    any of them (also SKU, EAN), ignoring spaces, dashes and letter case. One OE code can belong to several
    items — search returns all of them; a scan in work steps (/v1/items) stays SKU and barcode only."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        name = c.scalar(f"SELECT i.name FROM {S}.item i JOIN {S}.erp_item_ref r ON r.item_id = i.id "
                        "WHERE r.erp_system_id = %(e)s AND r.erp_code = 'X100'", {"e": w.erp})
    x = w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name,
             other_codes={"oe": ["1K0 615-301.AA", "1k0615301aa"], "plu": ["4711"], "tecdoc": ["TD 99"]})["item_id"]
    y = w.do("upsert_item", erp_system_id=w.erp, erp_code="P3-OE", sku="P3-OE", name="Kotúč druhý výrobca",
             other_codes={"oe": ["1K0615301AA"], "customer": ["ZK-12"]})["item_id"]

    def found(code):
        r = client.get("/v1/items/search", headers=h, params={"code": code})
        assert r.status_code == 200, r.text
        return {(x["item_id"], x["matched_kind"]) for x in r.json()["rows"]}

    assert found("1k0-615 301aa") == {(x, "oe"), (y, "oe")}
    assert found("4711") == {(x, "plu")}
    assert found("td99") == {(x, "tecdoc")}
    assert found("X100") == {(x, "sku")}
    assert found("nič-také") == set()
    assert client.get("/v1/items", headers=h, params={"code": "4711"}).json()["rows"] == []   # scan: no

    d = client.get(f"/v1/items/{x}", headers=h).json()
    assert d["codes"] == [{"kind": "oe", "code": "1K0615301AA"}, {"kind": "plu", "code": "4711"},
                          {"kind": "tecdoc", "code": "TD99"}]
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)       # without codes: they stay
    assert len(client.get(f"/v1/items/{x}", headers=h).json()["codes"]) == 3
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name, other_codes={"plu": ["4711"]})
    assert client.get(f"/v1/items/{x}", headers=h).json()["codes"] == [{"kind": "plu", "code": "4711"}]

    for bad in ({"OE!": ["1"]}, {"oe": ["x" * 65]}, {"oe": [" - "]}, {"oe": "1K0"}):
        with pytest.raises(DomainError) as e:
            w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name, other_codes=bad)
        assert e.value.code == "bad_payload", bad


def test_p3_2_info_recent_movements(stocked):
    """P3.2 (Info screen): latest movements of an item or location (/v1/movements), newest first — kind, quantity,
    from, to and the sticker location (from/to_place_code), when (who — only for selected roles, K23). Without an item
    or location it is refused (the whole warehouse is not "info")."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        x = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                     {"e": w.erp})

    def moves(**q):
        r = client.get("/v1/movements", headers=h, params=q)
        assert r.status_code == 200, r.text
        return r.json()["rows"]

    by_item = moves(item_id=x)
    assert by_item and all(m["item_id"] == x and m["item_name"] for m in by_item)
    assert [m["movement_id"] for m in by_item] == sorted((m["movement_id"] for m in by_item), reverse=True)
    assert any(m["to_place_code"] == "A-01" for m in by_item)
    assert {"kind", "qty", "uom", "occurred_at", "from_place_code", "to_place_code"} <= set(by_item[0])
    by_place = moves(location_id=w.a1)
    assert by_place and all("A-01" in (m["from_place_code"], m["to_place_code"]) for m in by_place)
    assert len(moves(item_id=x, limit=1)) == 1
    assert client.get("/v1/movements", headers=h).status_code == 422


JPEG = b"\xff\xd8\xff\xe0" + b"spec17" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


def test_v_k6_item_detail_names_images(stocked):
    """V-K6: goods detail for the handheld — code, EAN, name in another language (from the ERP on the item), photos
    (from the ERP by a separate command; the same photo again changes nothing, bad content is refused, None deletes)."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        item = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                        {"e": w.erp})
        name = c.scalar(f"SELECT name FROM {S}.item WHERE id = %(i)s", {"i": item})
    up = dict(erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)
    w.do("upsert_item", **up, names={"en": "Brake pads", "hu": "Fékbetét"})
    w.do("upsert_item", **up, names={"en": " Brake pads front ", "de": ""})       # full list: hu and de removed
    w.do("upsert_item", **up)                                                       # without names: no change
    with pytest.raises(DomainError) as e:
        w.do("upsert_item", **up, names={"english": "x"})
    assert e.value.code == "bad_payload"

    b64 = base64.b64encode
    r = w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", content_type="image/jpeg",
             data_base64=b64(JPEG).decode())
    assert r["changed"] and r["sha256"] == hashlib.sha256(JPEG).hexdigest()
    assert w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", content_type="image/jpeg",
                data_base64=b64(JPEG).decode())["changed"] is False
    w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", seq=2, content_type="image/png",
         data_base64=b64(PNG).decode())
    for bad in (dict(content_type="image/png", data_base64=b64(JPEG).decode()),     # content is not PNG
                dict(content_type="image/gif", data_base64=b64(JPEG).decode()),
                dict(content_type="image/jpeg", data_base64="nie base64!"),
                dict(content_type="image/jpeg", data_base64=b64(JPEG).decode(), seq=21)):
        with pytest.raises(DomainError) as e:
            w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", **bad)
        assert e.value.code == "bad_payload", bad

    d = client.get(f"/v1/items/{item}", headers=h).json()
    assert d["sku"] == "X100" and "X100" in d["erp_codes"]
    assert d["names"] == {"en": "Brake pads front"}
    assert [(i["seq"], i["content_type"], i["size_bytes"]) for i in d["images"]] == [
        (1, "image/jpeg", len(JPEG)), (2, "image/png", len(PNG))]
    r = client.get(f"/v1/items/{item}/images/1", headers=h)
    assert (r.status_code, r.content, r.headers["content-type"]) == (200, JPEG, "image/jpeg")
    etag = r.headers["etag"]
    assert client.get(f"/v1/items/{item}/images/1", headers={**h, "If-None-Match": etag}).status_code == 304
    assert client.get(f"/v1/items/{item}/images/3", headers=h).status_code == 404

    w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", seq=2)          # no content = delete
    assert [i["seq"] for i in client.get(f"/v1/items/{item}", headers=h).json()["images"]] == [1]
    # the warehouse worker does not change photos (only the ERP adapter and the office)
    r = client.post("/v1/commands/set_item_image", headers=h, json={
        "step_id": str(uuid.uuid4()), "erp_system_id": w.erp, "erp_code": "X100", "seq": 1})
    assert r.status_code == 403, r.text


def test_v_p1_v_p2_pack_qty_critical(stocked):
    """V-P1, V-P2, V-P3: the manager sets pieces per pack and the critical flag (the ERP often lacks them); the ERP
    keeps them if not sent; the worker sees them on the picking line and in goods detail but may not set them."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        item = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                        {"e": w.erp})
        name = c.scalar(f"SELECT name FROM {S}.item WHERE id = %(i)s", {"i": item})
    r = w.do("set_item_handling", item_id=item, pack_qty=8, critical=True)
    assert (float(r["pack_qty"]), r["critical"]) == (8, True)
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)   # from the ERP without them: kept
    oid = _order(w, qty=8)
    rows = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()["rows"]
    assert rows and all((float(x["pack_qty"]), x["critical"]) == (8, True) for x in rows)
    d = client.get(f"/v1/items/{item}", headers=h).json()
    assert (float(d["pack_qty"]), d["critical"]) == (8, True)

    for bad in (0, -1, "osem", 10 ** 7):
        with pytest.raises(DomainError) as e:
            w.do("set_item_handling", item_id=item, pack_qty=bad, critical=True)
        assert e.value.code == "bad_qty", bad
    with pytest.raises(DomainError) as e:
        w.do("set_item_handling", item_id=10 ** 9, pack_qty=None, critical=False)
    assert e.value.code == "not_found"
    r = client.post("/v1/commands/set_item_handling", headers=h, json={
        "step_id": str(uuid.uuid4()), "item_id": item, "pack_qty": None, "critical": False})
    assert r.status_code == 403, r.text

    r = w.do("set_item_handling", item_id=item, pack_qty=None, critical=False)        # None = no pack size
    assert (r["pack_qty"], r["critical"]) == (None, False)
    rows = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()["rows"]
    assert all((x["pack_qty"], x["critical"]) == (None, False) for x in rows)


def test_p4_2_short_reason_codebook(stocked):
    """P4.2: the shortage kind ("not found" / less at the location) is required; the worker may add a reason
    from a list kept by the manager. The reason is on the order line (handheld, web) and in the location signal;
    an inactive or unknown reason is not used; the worker does not change the list."""
    w = stocked
    client, h = _picker(w)
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="damaged", name=" Poškodené ") == \
        {"code": "DAMAGED", "created": True}
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="OLD", name="Starý", is_active=False)["created"]
    rows = client.get("/v1/short-reasons", headers=h).json()["rows"]
    assert {r["code"]: r["name"] for r in rows} == {"DAMAGED": "Poškodené"}            # an inactive one is not offered
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="DAMAGED", name="Poškodený tovar") == \
        {"code": "DAMAGED", "created": False}
    for bad in ({"code": "", "name": "x"}, {"code": "X", "name": "  "}, {"code": "Y" * 21, "name": "x"}):
        with pytest.raises(DomainError) as e:
            w.do("upsert_short_reason", ctx=w.boss_ctx, **bad)
        assert e.value.code == "bad_reason", bad
    r = client.post("/v1/commands/upsert_short_reason", headers=h,
                    json={"step_id": str(uuid.uuid4()), "code": "LAZY", "name": "Nechcelo sa mi"})
    assert r.status_code == 403, r.text

    w.received_stock("Y200", 3, to=w.a2)
    oid = _order(w, lines=[("1", "Y200", 2)])
    task = w.task(_alloc(w, oid))
    for bad in ("OLD", "NOPE"):
        with pytest.raises(DomainError) as e:
            w.do("pick_short", task_id=task, reason="not_found", short_reason=bad)
        assert e.value.code == "bad_reason", bad
    r = client.post("/v1/commands/pick_short", headers=h, json={
        "step_id": str(uuid.uuid4()), "task_id": task, "location_id": w.a2, "reason": "not_found",
        "short_reason": "damaged"})
    assert r.status_code == 200, r.text
    (ln,) = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()["lines"]
    assert (ln["short_reason"], ln["short_reason_name"]) == ("DAMAGED", "Poškodený tovar")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT note FROM {S}.stock_signal WHERE location_id = %(l)s AND item_id = %(i)s "
                        "AND kind = 'not_found' ORDER BY id DESC", {"l": w.a2, "i": w.y}) == "DAMAGED"
    # no reason, as before; the reason is extra, not required (A-02 is for recount, goods are also on A-03)
    w.received_stock("Y200", 1, to=w.a3)
    oid2 = _order(w, lines=[("1", "Y200", 1)])
    w.do("pick_short", task_id=w.task(_alloc(w, oid2)), reason="not_found")
    (ln,) = client.get(f"/v1/outbound-orders/{oid2}", headers=h).json()["lines"]
    assert (ln["short_reason"], ln["short_reason_name"]) == (None, None)


def test_p9_1_manual_priority(stocked):
    """P9.1, P9.6: the office or the manager changes the order priority by hand; who and when is recorded; the handheld
    sees it at once (V-L4). The next ERP version does not overwrite a manual priority; without a manual change the ERP
    keeps changing it. Clearing = back to normal 50. The worker cannot change priority; a cancelled order is frozen."""
    w = stocked
    client, h = _picker(w)

    def prio(oid):
        with w.db.connect() as c:
            return c.one(f"SELECT priority, priority_set_by, priority_set_at FROM {S}.outbound_order "
                         "WHERE id = %(o)s", {"o": oid})

    def urgent(oid):
        return {x["order_id"]: x["urgent"] for x in client.get("/v1/work/pick/orders", headers=h).json()["rows"]}[oid]

    oid, other = _order(w, 1), _order(w, 1)
    assert prio(oid).priority_set_by is None and urgent(oid) is False
    assert w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid,
                priority=80) == {"order_id": oid, "priority": 80, "manual": True}
    o = prio(oid)
    assert (o.priority, o.priority_set_by) == (80, w.boss) and o.priority_set_at is not None
    assert urgent(oid) is True

    w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 1)], priority=20)
    assert prio(oid).priority == 80                                           # the manual one wins
    w.do("change_outbound_order", order_id=other, erp_version=2, lines=[("1", "X100", 1)], priority=70)
    assert (prio(other).priority, prio(other).priority_set_by) == (70, None)  # no manual change: ERP applies

    w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid, priority=50)     # manually normal: still manual
    assert (prio(oid).priority, urgent(oid)) == (50, False) and prio(oid).priority_set_by == w.boss
    # clearing the manual priority: the ERP applies again; the last version sent 20, the next version changes it
    assert w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid) == {"order_id": oid, "priority": 20,
                                                                         "manual": False}
    o = prio(oid)
    assert (o.priority, o.priority_set_by, o.priority_set_at) == (20, None, None)
    w.do("change_outbound_order", order_id=oid, erp_version=3, lines=[("1", "X100", 1)], priority=80)
    assert (prio(oid).priority, urgent(oid)) == (80, True)
    with w.db.connect() as c:                                                 # who and when, also on clearing
        log = [json.loads(p) if isinstance(p, str) else p for p in c.column(
            f"SELECT payload FROM {S}.event_log WHERE event_type = 'order_priority' AND user_id = %(u)s "
            "ORDER BY occurred_at, id", {"u": w.boss})]
    assert [(x["order_id"], x["priority"], x["manual"]) for x in log] == [(oid, 80, True), (oid, 50, True),
                                                                         (oid, 20, False)]
    third = _order(w, 1, priority=80)
    w.do("set_order_priority", ctx=w.boss_ctx, order_id=third, priority=20)
    w.do("set_order_priority", ctx=w.boss_ctx, order_id=third)
    assert (prio(third).priority, urgent(third)) == (80, True)                # back to the priority from the ERP

    for bad in (-1, 101):
        with pytest.raises(DomainError) as e:
            w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid, priority=bad)
        assert e.value.code == "bad_payload", bad
    r = client.post("/v1/commands/set_order_priority", headers=h,
                    json={"step_id": str(uuid.uuid4()), "order_id": oid, "priority": 90})
    assert r.status_code == 403, r.text
    w.do("cancel_order", ctx=w.boss_ctx, order_id=other, reason="zákazník zrušil")
    with pytest.raises(DomainError) as e:
        w.do("set_order_priority", ctx=w.boss_ctx, order_id=other, priority=80)
    assert e.value.code == "bad_state"


def test_upgrade_pick17(stocked):
    """An existing database gets the parcel cancelled -> open transition via upgrade-pick17; a rerun changes nothing."""
    w = stocked
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.status_transition WHERE entity = 'parcel' AND from_status = 'cancelled'")
        c.execute(f"DELETE FROM {S}.item_image")
        c.execute(f"DROP TABLE {S}.item_image")
        c.execute(f"ALTER TABLE {S}.item DROP CONSTRAINT item_pack_qty_check")
        if w.db.dialect == "mssql":                      # a column with a default value has a constraint on it
            dflt = c.scalar("SELECT d.name FROM sys.default_constraints d JOIN sys.columns k ON k.object_id = "
                            "d.parent_object_id AND k.column_id = d.parent_column_id WHERE d.parent_object_id = "
                            "OBJECT_ID('stowmesh.item') AND k.name = 'critical'")
            c.execute(f"ALTER TABLE {S}.item DROP CONSTRAINT {dflt}")
        c.execute(f"ALTER TABLE {S}.item DROP COLUMN pack_qty")
        c.execute(f"ALTER TABLE {S}.item DROP COLUMN critical")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP COLUMN note")
        c.execute(f"DROP TABLE {S}.item_code")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP CONSTRAINT outbound_line_short_reason_fkey")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP COLUMN short_reason")
        c.execute(f"DROP TABLE {S}.short_reason")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP CONSTRAINT outbound_order_priority_set_by_fkey")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN priority_set_by")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN priority_set_at")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP CONSTRAINT outbound_order_erp_priority_check")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN erp_priority")
        c.execute(f"ALTER TABLE {S}.parcel DROP CONSTRAINT parcel_order_part_id_fkey")      # V-D1–V-D3
        c.execute(f"ALTER TABLE {S}.parcel DROP COLUMN order_part_id")
        c.execute(f"DROP TABLE {S}.order_part")
        c.execute(f"ALTER TABLE {S}.zone DROP CONSTRAINT zone_ck2")
        c.execute(f"ALTER TABLE {S}.zone DROP COLUMN pick_area")
        c.execute(f"DROP TABLE {S}.parcel_check")                                         # V-C1
    assert upgrade_pick17(w.db) == ["item_image", "item_code", "short_reason", "item.pack_qty, item.critical",
                                    "outbound_line.note", "outbound_line.short_reason",
                                    "outbound_order.priority_set_by", "outbound_order.erp_priority",
                                    "zone.pick_area", "order_part",
                                    "parcel.order_part_id", "parcel_check", "parcel: cancelled -> open"]
    assert upgrade_pick17(w.db) == []
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.status_transition WHERE entity = 'parcel' "
                        "AND from_status = 'cancelled' AND to_status = 'open'") == 1
