"""Splitting an order into parts when picking by orders (docs/decisions.md, V-D1–V-D4) — layer S.

Zone B (another building) is unit "B", zone A the main unit. An order with spots in both is picked in parts
concurrently by two pickers, each with own parcel; done only after both. A warehouse without units is unchanged."""
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.core import Ctx
from stowmesh.domain import DomainError

from tests.conftest import _insert, ins

S = "stowmesh"


def _sscc():
    return f"88{uuid.uuid4().int % 10**16:016d}"


def _login(w, login, device):
    set_pin(w.db, login, "123456")
    client = TestClient(create_app(w.db))
    r = client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                    headers={"Authorization": f"Bearer {issue_token(w.db, device)}"})
    assert r.status_code == 200, r.text
    return client, {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def two(world):
    w = world
    with w.db.begin() as c:
        zb = ins(c, "zone", warehouse_id=w.wh, code="B", name="Budova B")
        w.b1 = ins(c, "location", warehouse_id=w.wh, zone_id=zb, code="B-01", kind="storage")
        w.fero = ins(c, "app_user", login="fero", display_name="Fero")
        _insert(c, "user_role", dict(user_id=w.fero, role="picker"), returning=False)
        w.dev2 = ins(c, "device", code="RF-02", kind="scanner")
    w.fero_ctx = Ctx(user_id=w.fero, device_id=w.dev2)
    w.received_stock("X100", 40, to=w.a1)
    w.received_stock("Y200", 40, to=w.b1)
    return w


def _order(w):
    doc = w.next_doc("PD")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 2), ("2", "Y200", 3)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    return oid


def _alloc_at(w, oid, location_id):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(a.id) FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                        "WHERE a.order_id = %(o)s AND s.location_id = %(l)s AND a.status = 'open'",
                        {"o": oid, "l": location_id})


def _rows(client, h, oid):
    return [r for r in client.get("/v1/work/pick/orders", headers=h).json()["rows"] if r["order_id"] == oid]


def test_v_d_without_areas_unchanged(two):
    """Warehouse without units: an order in two zones is one row and belongs to one picker as before."""
    w = two
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    oid = _order(w)
    (row,) = _rows(jano, hj, oid)
    assert (row["split"], row["places"]) == (False, 2)
    p = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False, pick_area="B")["parcel_id"]
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.a1)), qty=2, parcel_id=p)
    assert _rows(fero, hf, oid) == []                                         # the whole order is Jano's
    with w.db.connect() as c:
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == w.worker
        assert c.scalar(f"SELECT order_part_id FROM {S}.parcel WHERE id = %(p)s", {"p": p}) is None
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.b1)), qty=3, parcel_id=p)


def test_v_d1_to_d4_parts_in_parallel(two):
    """V-D1: zone B → unit B (manager). V-D2: order in both A and B = two rows, each taken by a different picker.
    V-D3: each part its own parcel, one open within a part, a parcel of another part rejected. V-D4: the order is
    picked only after both parts; the scanner sees what remains; packing only with both parts' parcels closed."""
    w = two
    with pytest.raises(DomainError) as e:
        w.do("set_pick_area", zone_code="B", pick_area="B")                    # not a warehouse worker
    assert e.value.code == "forbidden"
    assert w.do("set_pick_area", ctx=w.boss_ctx, zone_code="b", pick_area=" B ")["pick_area"] == "B"
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    oid = _order(w)
    rows = {r["pick_area"]: r for r in _rows(jano, hj, oid)}
    assert set(rows) == {None, "B"} and all(r["split"] and r["places"] == 1 for r in rows.values())

    # Jano the main unit, Fero unit B — concurrently, each with their own label
    pj = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False, pick_area="")["parcel_id"]
    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False,
              pick_area="B")["parcel_id"]                                   # Jano's open parcel does not get in his way
    with pytest.raises(DomainError) as e:                                      # goods from B into Jano's parcel
        w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=1, parcel_id=pj)
    assert (e.value.code, e.value.data) == ("parcel_other_part", {"pick_area": None})
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.a1)), qty=2, parcel_id=pj)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) is None
    # Jano finished his part, only Fero sees B (Jano does not have it listed, Fero has no main unit); Jano keeps his
    # finished part on top until he closes its parcel (test #70: otherwise he would not return to the open parcel)
    (jr,) = _rows(jano, hj, oid)
    assert (jr["done"], jr["split"], jr["pick_area"], jr["places"]) == (True, True, None, 0)
    (fr,) = _rows(fero, hf, oid)
    assert (fr["pick_area"], fr["mine"], fr["open_parcel"] is not None) == ("B", True, True)
    with pytest.raises(DomainError) as e:                                      # V-B3 within a part
        w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False, pick_area="B")
    assert (e.value.code, e.value.data["parcel_id"]) == ("parcel_still_open", pf)

    view = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid, "pick_area": ""}).json()
    assert view["rows"] == [] and view["places"] == {"done": 1, "total": 1}
    assert view["parts"] == [{"pick_area": "B", "pickers": ["Fero"], "places_left": 1}]     # V-D4: what remains
    fv = fero.get("/v1/work/pick", headers=hf, params={"order_id": oid, "pick_area": "B"}).json()
    assert [r["pick_area"] for r in fv["rows"]] == ["B"] and fv["parcel"]["parcel_id"] == pf
    w.do("close_parcel", parcel_id=pj)
    assert _rows(jano, hj, oid) == []
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picking"

    w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=3, parcel_id=pf)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picked"
    with pytest.raises(DomainError) as e:                                      # Fero's parcel still open
        w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    assert e.value.code == "parcel_open"
    w.do("close_parcel", ctx=w.fero_ctx, parcel_id=pf)
    w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="")      # back: unit removed


def test_v_d3_parcel_of_other_part_known_on_scan(two):
    """V-D3 on label scan: the parcel tells which part it belongs to (unit and picker), so the scanner rejects it
    at once, not at the first piece; a picker with their own part does not reopen a closed parcel of another part."""
    w = two
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="B")
    jano, hj = _login(w, "jano", "RF-01")
    oid = _order(w)
    sj, sf = _sscc(), _sscc()
    pj = w.do("open_parcel", order_id=oid, sscc=sj, close_open=False, pick_area="")["parcel_id"]
    # pilot 18.12.: the Unit B card I do not have yet must not offer my main-unit parcel as "continue into it"
    jb = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid, "pick_area": "B"}).json()
    assert jb["parcel"] is None and [r["pick_area"] for r in jb["rows"]] == ["B"]
    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=sf, close_open=False, pick_area="B")["parcel_id"]
    got = jano.get(f"/v1/parcels/{sf}", headers=hj).json()
    assert (got["parcel_id"], got["pick_area"], got["part_picker_id"]) == (pf, "B", w.fero)
    got = jano.get(f"/v1/parcels/{sj}", headers=hj).json()
    assert (got["pick_area"], got["part_picker_id"]) == (None, w.worker) and got["order_part_id"] is not None
    w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=1, parcel_id=pf)
    w.do("close_parcel", ctx=w.fero_ctx, parcel_id=pf)
    with pytest.raises(DomainError) as e:                                      # Jano has his own part
        w.do("reopen_parcel", parcel_id=pf, close_open=False)
    assert (e.value.code, e.value.data) == ("parcel_other_part", {"pick_area": "B"})
    assert w.do("reopen_parcel", ctx=w.fero_ctx, parcel_id=pf, close_open=False)["status"] == "open"
    with w.db.connect() as c:                                                  # Jano's parcel stayed open
        assert c.scalar(f"SELECT status FROM {S}.parcel WHERE id = %(p)s", {"p": pj}) == "open"
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="")


def test_v_d5_help_with_big_order(two):
    """V-D5: a started order with at least N open spots (pick_help_places) is seen by another picker as "help";
    the helper starts from the end of the route with their own parcel; the original picker keeps theirs. 0 = off."""
    w = two
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    doc = w.next_doc("PD")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 1), ("2", "X100", 1), ("3", "X100", 1), ("4", "X100", 1)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    pj = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    first = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid}).json()["rows"]
    assert len(first) == 4
    w.do("pick", task_id=first[0]["task_id"], qty=1, parcel_id=pj)
    assert _rows(fero, hf, oid) == []                                  # default 15 spots — 3 are not enough
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="pick_help_places", value="3")
    (h,) = _rows(fero, hf, oid)
    assert (h["help"], h["mine"], h["pickers"], h["places"]) == (True, False, ["Jano"], 3)
    assert [r["help"] for r in _rows(jano, hj, oid)] == [False]         # Jano has it as his own

    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False,
              pick_area="")["parcel_id"]                               # Jano's open parcel does not matter
    fv = fero.get("/v1/work/pick", headers=hf, params={"order_id": oid, "pick_area": ""}).json()
    assert [r["task_id"] for r in fv["rows"]] == [r["task_id"] for r in first[1:]][::-1]   # from the end of the route
    assert fv["parcel"]["parcel_id"] == pf
    w.do("pick", ctx=w.fero_ctx, task_id=fv["rows"][0]["task_id"], qty=1, parcel_id=pf)
    (mine,) = _rows(fero, hf, oid)
    assert (mine["help"], mine["mine"], mine["open_parcel"] is not None) == (False, True, True)
    jv = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid}).json()
    assert [r["task_id"] for r in jv["rows"]] == [r["task_id"] for r in first[1:3]] and jv["parcel"]["parcel_id"] == pj
    for r in jv["rows"]:
        w.do("pick", task_id=r["task_id"], qty=1, parcel_id=pj)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picked"
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == w.worker
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="pick_help_places", value="0")
