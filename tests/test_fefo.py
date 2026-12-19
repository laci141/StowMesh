"""FEFO (docs/behaviour.md 3.3): lot expiry date — receipt records it, allocation takes the soonest-expiring usable lot,
an expired one (or shorter than pick_min_life_days) is neither allocated nor issued."""
from datetime import timedelta

from tests.conftest import S, ins
from stowmesh.domain import _insert

_n = [0]


def _today(w):
    """Today of the warehouse (its time zone), independent of the database calendar (review v17 V4)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    with w.db.connect() as c:
        tz = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": w.wh})
    return datetime.now(ZoneInfo(tz)).date()


def _item(w):
    _n[0] += 1
    code = f"F{_n[0]:03d}"
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT id FROM {S}.owner WHERE code = 'DEMO'")
        item = ins(c, "item", owner_id=owner, sku=code, name=f"Jogurt {code}")
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=item),
                returning=False)
    return code, item


def _receive(w, code, batches):
    """One delivery, one receipt part: [(quantity, expiry date, location)] -> lot_id in order."""
    doc = w.next_doc("PRI")
    total = sum(q for q, _, _ in batches)
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, total)])
    got = [w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=q, location_id=w.dock, best_before=bb)
           for q, bb, _ in batches]
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    w.do("ack_receipt_part", part_id=part)
    for r, (q, _, loc) in zip(got, batches):
        w.do("putaway", stock_id=r["stock_id"], to_location_id=loc, qty=q)
    return [r["lot_id"] for r in got]


def _order(w, code, qty):
    doc = w.next_doc("OBJ")
    return w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                lines=[("10", code, qty)])["order_id"]


def _allocs(w, oid):
    with w.db.connect() as c:
        return c.all(f"SELECT a.id, a.qty, s.lot_id, s.location_id FROM {S}.allocation a "
                     f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.order_id = %(o)s AND a.status = 'open' "
                     "ORDER BY a.id", {"o": oid})


def test_receive_lot_per_best_before(world):
    w = world
    today = _today(w)
    code, item = _item(w)
    a, b, c_ = _receive(w, code, [(2, today + timedelta(days=9), w.a1), (3, today + timedelta(days=9), w.a1),
                                  (1, today + timedelta(days=4), w.a1)])
    assert a == b != c_                         # same date = same lot, another date on the package = another lot
    with w.db.connect() as c:
        assert c.scalar(f"SELECT best_before FROM {S}.lot WHERE id = %(l)s", {"l": c_}) == today + timedelta(days=4)
    nd, = _receive(w, code, [(1, None, w.a1)])
    with w.db.connect() as c:
        assert c.scalar(f"SELECT best_before FROM {S}.lot WHERE id = %(l)s", {"l": nd}) is None


def test_allocate_earliest_usable_first(world):
    w = world
    today = _today(w)
    code, item = _item(w)
    # received in order: long shelf life, short (shortened delivery), expired
    late, soon, gone = _receive(w, code, [(5, today + timedelta(days=30), w.a1), (5, today + timedelta(days=5), w.a2),
                                          (5, today - timedelta(days=2), w.a3)])
    oid = _order(w, code, 7)
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    assert [(x.lot_id, x.qty) for x in _allocs(w, oid)] == [(soon, 5), (late, 2)]
    # an expired lot is not taken even by an order that is otherwise short of goods
    oid2 = _order(w, code, 5)
    assert w.do("allocate", order_id=oid2)["status"] == "short"
    assert {x.lot_id for x in _allocs(w, oid2)} == {late}
    assert w.stock(w.a3, item) == (5, 0)


def test_min_life_days(world):
    w = world
    today = _today(w)
    code, _ = _item(w)
    late, soon = _receive(w, code, [(5, today + timedelta(days=30), w.a1), (5, today + timedelta(days=5), w.a2)])
    w.set("pick_min_life_days", 10)
    try:
        oid = _order(w, code, 1)
        w.do("allocate", order_id=oid)
        assert [x.lot_id for x in _allocs(w, oid)] == [late]    # the customer wants at least 10 days of shelf life
    finally:
        w.set("pick_min_life_days", 0)


def test_expired_after_allocation_is_not_picked(world):
    w = world
    today = _today(w)
    code, item = _item(w)
    first, second = _receive(w, code, [(4, today + timedelta(days=3), w.a1), (4, today + timedelta(days=20), w.a2)])
    oid = _order(w, code, 2)
    w.do("allocate", order_id=oid)
    a, = _allocs(w, oid)
    assert a.lot_id == first
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc=f"{900000000000000000 + oid:018d}")["parcel_id"]
    with w.db.begin() as c:                     # meanwhile time has passed: the lot is past its expiry date
        c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id = %(l)s",
                  {"d": today - timedelta(days=1), "l": first})
    res = w.do("pick", task_id=w.task(a.id), qty=2, parcel_id=parcel, location_id=w.a1)
    assert res["status"] == "pending_replan" and res["code"] == "expired"
    assert w.stock(w.a1, item) == (4, 2)        # nothing was issued
    w.do("process_replan", ctx=w.boss_ctx, request_id=res["replan_ids"][0])
    b, = _allocs(w, oid)
    assert b.lot_id == second and b.location_id == w.a2
    assert w.stock(w.a1, item) == (4, 0)
    out = w.do("pick", task_id=w.task(b.id), qty=2, parcel_id=parcel, location_id=w.a2)
    assert out["order_status"] == "picked"
