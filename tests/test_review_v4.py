"""N/V findings (docs/decisions.md) — regression tests (Z20, Z21, Z33)."""
from stowmesh.domain import _insert

S = "stowmesh"


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def _stock_id(w, loc, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                        {"l": loc, "i": item})


def test_N13_count_surplus_on_held_stock_stays_held(world):
    """Z21 (N13): a surplus takes over the hold of the item's stock in the location."""
    w = world
    loc = _loc(w, "N13-01")
    w.received_stock("Y200", 5, to=loc, hold="QC")
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6)
    w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        rows = c.all(f"SELECT hold_code, SUM(qty) AS qty FROM {S}.stock WHERE location_id = %(l)s AND qty > 0 "
                     "GROUP BY hold_code", {"l": loc})
    assert [(r.hold_code, r.qty) for r in rows] == [("QC", 6)]


def _recount_cycle(w, loc, physical):
    """Common ending: the difference is not applied until the whole item is recounted (Z20)."""
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT MAX(count_id) FROM {S}.count_location WHERE location_id = %(l)s", {"l": loc})
    return cid


def test_N1_typo_fix_after_movement_requires_recount(world):
    """Typo fix after a movement: unclear which numbers hold -> recount of the whole item, nothing fictitious."""
    w = world
    loc, other = _loc(w, "N1-01"), _loc(w, "N1-02")
    w.received_stock("Y200", 6, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=60)   # typo (counted 6)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=2)               # 2 are taken away -> physically 4
    r = w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6, mode="set")
    assert r["needs_recount"] is True
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="recount")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 4


def test_N1b_add_after_movement_requires_recount(world):
    w = world
    loc, other = _loc(w, "N1B-01"), _loc(w, "N1B-02")
    w.received_stock("Y200", 10, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=3)
    assert w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="add")["needs_recount"]
    res = w.do("finish_location", count_id=cid, location_id=loc)              # without a recount = not entered (Z4)
    assert res["status"] == "incomplete" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 7


def test_R2_two_boxes_pick_from_counted_box(world):
    """Two boxes of 5, 1 leaves the first (counted) one, then 'add 5' -> recount, system 9 without fiction."""
    w = world
    loc, other = _loc(w, "R2-01"), _loc(w, "R2-02")
    w.received_stock("Y200", 10, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=1)
    assert w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5, mode="add")["needs_recount"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=9, mode="recount")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["changes"] == [] and w.stock(loc, w.y)[0] == 9
