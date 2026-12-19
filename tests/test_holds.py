"""Holding and releasing stock (Z68, docs/behaviour.md 3.11): only the free part, hold/release movements, message
stock.hold_changed only for codes from hold_erp_codes, released goods get picked, role, setting."""
import json
import uuid
from decimal import Decimal

import pytest

from stowmesh.domain import Ctx, DomainError, _insert, run

S = "stowmesh"


@pytest.fixture(scope="module")
def hw(world):
    w = world
    w.do("upsert_hold_code", ctx=w.clerk_ctx, code="rek", name="Reklamácia")
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        w.h = {n: _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=f"H-{n:02d}", kind="storage"))
               for n in range(1, 7)}
    w.mig = 1000
    return w


def put(w, loc, item, qty):
    w.mig += 1
    return w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig)["stock_id"]


def rows(w, loc, item):
    with w.db.connect() as c:
        return sorted((r.hold_code or "", r.qty, r.allocated_qty) for r in c.all(
            f"SELECT hold_code, qty, allocated_qty FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s "
            "AND qty > 0", {"l": loc, "i": item}))


def messages(w, stock_id):
    with w.db.connect() as c:
        rs = c.all(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'stock' "
                   "AND aggregate_id = %(s)s ORDER BY id", {"s": stock_id})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rs]


def test_hold_code_list(hw):
    w = hw
    assert w.do("upsert_hold_code", ctx=w.boss_ctx, code=" Rek ", name="Reklamácia dodávateľovi") == {
        "code": "REK", "created": False}
    for kw, code in ((dict(code="", name="x"), "bad_hold"), (dict(code="X", name=" "), "bad_hold")):
        with pytest.raises(DomainError) as e:
            w.do("upsert_hold_code", ctx=w.boss_ctx, **kw)
        assert e.value.code == code
    with pytest.raises(DomainError) as e:
        w.do("upsert_hold_code", ctx=w.ctx, code="Y", name="y")
    assert e.value.code == "forbidden"


def test_hold_and_release_without_erp_message(hw):
    w = hw
    sid = put(w, w.h[1], w.x, 5)
    r = w.do("hold_stock", ctx=w.boss_ctx, stock_id=sid, qty=2, hold="qc", reason="podozrenie")
    assert (r["from_hold"], r["to_hold"], r["erp_system_id"]) == (None, "QC", None)
    assert rows(w, w.h[1], w.x) == [("", 3, 0), ("QC", 2, 0)]
    r2 = w.do("release_stock", ctx=w.clerk_ctx, stock_id=r["to_stock_id"], qty=1)
    assert r2["to_stock_id"] == sid and rows(w, w.h[1], w.x) == [("", 4, 0), ("QC", 1, 0)]
    with w.db.connect() as c:
        mv = [(m.kind, m.from_location_id, m.to_location_id, m.from_hold, m.to_hold, m.qty, m.reason_code)
              for m in c.all(f"SELECT * FROM {S}.stock_movement WHERE kind IN ('hold', 'release') "
                             "AND from_location_id = %(l)s ORDER BY id", {"l": w.h[1]})]
    assert mv == [("hold", w.h[1], w.h[1], None, "QC", 2, "podozrenie"),
                  ("release", w.h[1], w.h[1], "QC", None, 1, None)]
    assert messages(w, sid) == [] and messages(w, r["to_stock_id"]) == []


def test_erp_message_only_for_listed_codes(hw):
    w = hw
    sid = put(w, w.h[2], w.x, 4)
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="hold_erp_codes", value=" rek ,REK")
    try:
        r = w.do("hold_stock", ctx=w.boss_ctx, stock_id=sid, qty=3, hold="REK", reason="reklamácia 17")
        assert r["erp_system_id"] == w.erp
        [(kind, body)] = messages(w, sid)
        assert kind == "stock.hold_changed"
        assert body == {"warehouse": "W1", "from_hold": None, "to_hold": "REK", "reason": "reklamácia 17",
                        "lines": [{"erp_item_code": "X100", "qty": "3"}]}
        assert "stock_effect" not in body
        held = r["to_stock_id"]
        w.do("hold_stock", ctx=w.boss_ctx, stock_id=held, qty=1, hold="QC")         # from REK to QC: the ERP is told
        w.do("release_stock", ctx=w.boss_ctx, stock_id=held, qty=2)
        assert [(b["from_hold"], b["to_hold"], b["lines"][0]["qty"]) for _, b in messages(w, held)] == [
            ("REK", "QC", "1"), ("REK", None, "2")]
        qc = [x for x in rows(w, w.h[2], w.x) if x[0] == "QC"]
        assert qc == [("QC", 1, 0)]
    finally:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="hold_erp_codes", value="")
    with pytest.raises(DomainError) as e:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="hold_erp_codes", value="REK,NIC")
    assert e.value.code == "bad_setting"


def test_reserved_part_is_not_held(hw):
    w = hw
    sid = put(w, w.h[3], w.y, 5)
    doc = w.next_doc("HO")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", 3)])
    w.do("allocate", order_id=o["order_id"])
    reserved = rows(w, w.h[3], w.y)[0][2]
    with pytest.raises(DomainError) as e:
        w.do("hold_stock", ctx=w.boss_ctx, stock_id=sid, qty=5 - reserved + 1, hold="QC")
    assert e.value.code == "insufficient_stock" and Decimal(e.value.data["available"]) == 5 - reserved
    w.do("hold_stock", ctx=w.boss_ctx, stock_id=sid, qty=5 - reserved, hold="QC")
    assert rows(w, w.h[3], w.y) == sorted([("", reserved, reserved), ("QC", 5 - reserved, 0)])
    w.do("cancel_order", ctx=w.boss_ctx, order_id=o["order_id"], reason="koniec testu")


def test_released_stock_refills_short_order(hw):
    """An order that was short of goods gets the released stock immediately (as with putaway, P4)."""
    from tests.test_concurrency_v4 import _item
    w = hw
    item, code = _item(w, "HO-REFILL")
    sid = put(w, w.h[4], item, 2)
    held = w.do("hold_stock", ctx=w.boss_ctx, stock_id=sid, qty=2, hold="QC")["to_stock_id"]
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("HO"),
               erp_doc_no="HO", lines=[("1", code, 2)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] != "allocated"
    r = w.do("release_stock", ctx=w.boss_ctx, stock_id=held, qty=2)
    assert w.stock(w.h[4], item) == (2, 2), r
    w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="koniec testu")


def test_rules(hw):
    w = hw
    sid = put(w, w.h[5], w.x, 3)
    cases = ((dict(stock_id=sid, qty=1, hold="NIC"), "bad_hold"),
             (dict(stock_id=sid, qty=1, hold=""), "bad_hold"),
             (dict(stock_id=sid, qty=0, hold="QC"), "bad_qty"),
             (dict(stock_id=sid, qty=4, hold="QC"), "insufficient_stock"),
             (dict(stock_id=0, qty=1, hold="QC"), "not_found"))
    for kw, code in cases:
        with pytest.raises(DomainError) as e:
            w.do("hold_stock", ctx=w.boss_ctx, **kw)
        assert e.value.code == code, kw
    with pytest.raises(DomainError) as e:
        w.do("release_stock", ctx=w.boss_ctx, stock_id=sid, qty=1)          # not on hold
    assert e.value.code == "bad_hold"
    with pytest.raises(DomainError) as e:
        w.do("hold_stock", ctx=w.ctx, stock_id=sid, qty=1, hold="QC")       # warehouse worker without the role
    assert e.value.code == "forbidden"
    assert rows(w, w.h[5], w.x) == [("", 3, 0)]


def test_step_replay(hw):
    w = hw
    sid = put(w, w.h[6], w.y, 4)
    ctx = Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4())
    first = run(w.db, ctx, "hold_stock", stock_id=sid, qty=1, hold="QC")
    again = run(w.db, ctx, "hold_stock", stock_id=sid, qty=1, hold="QC")
    assert again["replayed"] is True and again["to_stock_id"] == first["to_stock_id"]
    assert rows(w, w.h[6], w.y) == [("", 3, 0), ("QC", 1, 0)]
