"""Findings R (docs/decisions.md) — a test PASSES WHILE THE BUG EXISTS; after the fix it becomes a regression test.

R1–R3 (stock reconciliation with ERP, Z34): tests dropped together with reconciliation (stock is compared with ERP
    by a tool outside the WMS).
R4 (medium, fixed): a counting surplus got the newest lot of the item, even an unconfirmed receipt part — the found
    goods could not be allocated until ERP confirmed somebody else's receipt, and the receipt lot claimed
    more arrived than did.
R5 (medium, fixed): pick_short, process_replan and change_outbound_order locked their own stock and then, in a second
    statement, candidates elsewhere — lock order by id holds only within one statement, so deadlocks threatened.
"""
import uuid

import pytest

import stowmesh.core as core
from stowmesh.domain import _insert

S = "stowmesh"


@pytest.fixture
def stock_locks(monkeypatch):
    """List of stock locks (each = one lock_stock) during a command."""
    calls = []
    orig = core.lock_ids

    def rec(c, table, ids):
        if table == "stock":
            calls.append(sorted(set(ids)))
        return orig(c, table, ids)
    monkeypatch.setattr(core, "lock_ids", rec)
    return calls


def _r5_setup(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        near, far = (_insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=f"{code}-{n}", kind="storage",
                                                 walk_seq=n)) for n in (10, 20))
    w.received_stock(code, 2, to=near)
    w.received_stock(code, 5, to=far)
    with w.db.connect() as c:
        sids = {loc: c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s", {"l": loc}) for loc in (near, far)}
    return iid, near, far, sids


def _r5_order(w, code, qty):
    doc = w.next_doc("R5")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, qty)])
    w.do("allocate", order_id=o["order_id"])
    w.do("release", order_id=o["order_id"])
    pid = w.do("open_parcel", order_id=o["order_id"], sscc=f"55{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    with w.db.connect() as c:
        task = c.scalar(f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s", {"l": o["lines"][0]["line_id"]})
    return o["order_id"], task, pid


def test_R5_replan_locks_stock_once(world, stock_locks):
    """Own stock and candidates elsewhere are locked in one statement (in id order) — at "Not found",
    at replanning another order's allocation and at a new version of an order."""
    w = world
    _, near, far, sids = _r5_setup(w, "R5A")
    oa, ta, _ = _r5_order(w, "R5A", 1)
    ob, _, _ = _r5_order(w, "R5A", 1)                       # both allocated at the nearer place

    stock_locks.clear()
    with w.deferred_replans():                              # replanning separately, so the locks can be measured
        r = w.do("pick_short", task_id=ta, reason="not_found")
    assert r["reallocated"] == "1" and len(r["replans"]) == 1
    assert stock_locks == [[sids[near], sids[far]]]

    stock_locks.clear()
    res = w.do("process_replan", request_id=r["replans"][0])
    assert res["lines"][0]["reallocated"] == "1"
    assert stock_locks == [[sids[near], sids[far]]]

    stock_locks.clear()
    res = w.do("change_outbound_order", order_id=oa, erp_version=2, lines=[("1", "R5A", 3)])
    assert len(stock_locks) == 1 and sids[far] in stock_locks[0]
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")


def _inbound(w, code, qty):
    doc = w.next_doc("RV")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, qty)])
    return o["order_id"], o["lines"][0]["line_id"]


def test_R4_count_surplus_gets_own_lot(world):
    """An unconfirmed receipt part of item X lies on the ramp. Counting finds 3 pcs of X on a location without X.
    The found goods get their own counting lot (allocatable, FIFO of the oldest live lot); before the fix they
    got the lot of the unconfirmed part and the receipt "had" 8 pcs instead of 5."""
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        from stowmesh.domain import _insert
        loc = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="R4-01", kind="storage"))
    oid, line = _inbound(w, "X100", 5)
    w.do("receive", inbound_line_id=line, qty=5, location_id=w.dock)
    cnt = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty=3)
    w.do("finish_location", count_id=cnt, location_id=loc)
    with w.db.connect() as c:
        r = c.one(f"SELECT l.receipt_part_id, l.inbound_line_id, l.fifo_date FROM {S}.stock s "
                  f"JOIN {S}.lot l ON l.id = s.lot_id WHERE s.location_id = %(l)s AND s.qty > 0", {"l": loc})
        oldest = c.scalar(f"SELECT MIN(l.fifo_date) FROM {S}.stock s JOIN {S}.lot l ON l.id = s.lot_id "
                          f"WHERE s.item_id = %(i)s AND s.qty > 0 AND s.location_id <> %(l)s "
                          f"AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)", {"i": w.x, "l": loc})
        on_line = c.scalar(f"SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.lot l ON l.id = s.lot_id "
                           f"WHERE l.inbound_line_id = %(ln)s", {"ln": line})
    assert r.receipt_part_id is None and r.inbound_line_id is None
    assert oldest is None or r.fifo_date == oldest
    assert on_line == 5                       # a lot without a receipt part = allocatable (outbound._candidates)
    w.do("close_receipt", order_id=oid, confirm_discrepancies=True)


def test_R11_pick_count_chance_follows_step_id(world):
    """Cycle counting at picking (pick_count_pct) is drawn from the step ID: the same step always decides the same
    and a synthetic warehouse with the same seed gives the same run (before the fix random.random() inside the step)."""
    w = world
    _, near, _, _ = _r5_setup(w, "R11")
    oid, task, pid = _r5_order(w, "R11", 2)
    w.set("pick_count_pct", 50)
    try:
        assert "count_task" not in w.step("pick", uuid.UUID(int=10**6 + 60), task_id=task, qty=1, parcel_id=pid)
        out = w.step("pick", uuid.UUID(int=10**6 + 10), task_id=task, qty=1, parcel_id=pid)
        assert out["count_task"]["location_id"] == near
    finally:
        w.set("pick_count_pct", 0)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
