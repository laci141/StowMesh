"""Findings A1–A2 (docs/decisions.md; tenth code review of the published code) — regression tests. Both dialects,
checker per module.

A1: after X3 a replanning request was a rival only for an order with a higher rank, but re-allocation
    processes it first regardless of rank (Q1) — an unreleased order with a higher rank took goods from a released order
    and that one stayed permanently short.
A2: a count shortage (count_shortage) has no allocation, it was never a rival — the order kept the goods and a write-off
    then took goods from a released order, which stayed short.
"""
from decimal import Decimal

from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status
from tests.test_review_v10 import _alloc, _replan
from tests.test_review_v11 import _lines

S = "stowmesh"


def test_A1_lower_ranked_replan_is_rival(world):
    """Released A (priority 50) lost goods on L (request expired). Unreleased C (priority 90) holds 2 pcs
    on M and ERP replaces its line 1 with line 3. Re-allocation processes A's request before short orders, so
    A is a rival: A gets M, C re-allocates with the goods on L that A released (before, C kept M and A stayed
    permanently short by 2)."""
    w = world
    iid = _item(w, "V15A1")
    L, M = _loc(w, "V15A1-01", 10), _loc(w, "V15A1-02", 20)
    w.received_stock("V15A1", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V15A1", 2)], priority=50)
    w.received_stock("V15A1", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A1", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A1", 2)])
    assert _status(w, "replan_request", rid) == "done"
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, la)] == [(M, 2)]
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(L, iid) == (Decimal(2), Decimal(2)) and w.stock(M, iid) == (Decimal(2), Decimal(2))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_A2_count_shortage_is_rival(world):
    """Released A (priority 50) has 2 pcs on L, a count there finds 0 — a write-off of 2 pcs is pending. Unreleased C
    (priority 90) holds 2 pcs on M and ERP replaces its line 1 with line 3. The write-off takes A's allocation that free
    goods on L do not cover — the shortage is a rival: A gets M, C stays short (before, C kept M, the write-off undid
    A's allocation and A stayed permanently short by 2)."""
    w = world
    iid = _item(w, "V15A2")
    L, M = _loc(w, "V15A2-01", 10), _loc(w, "V15A2-02", 20)
    w.received_stock("V15A2", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V15A2", 2)], priority=50)
    w.received_stock("V15A2", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A2", 2)], release=False, priority=90)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=0)
        w.do("finish_location", count_id=cid, location_id=L)
    rid = _q(w, f"SELECT id FROM {S}.replan_request WHERE status = 'open' AND reason = 'count_shortage' "
                "AND location_id = %(l)s", l=L)[0].id
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A2", 2)])
    assert r["status"] == "short", r
    assert _status(w, "replan_request", rid) == "done"
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, la)] == [(M, 2)]
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("short", 0, 0)}
    assert w.stock(L, iid) == (Decimal(0), Decimal(0)) and w.stock(M, iid) == (Decimal(2), Decimal(2))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_A2_count_shortage_covered_by_free_is_no_rival(world):
    """A write-off covered by free goods in its location is not a rival: 1 pc lies free on L and the count finds
    0 (write-off of 1 pc). Unreleased C holds 2 pcs on M — the new version keeps them in the same transaction (J1)."""
    w = world
    iid = _item(w, "V15A2F")
    L, M = _loc(w, "V15A2F-01", 10), _loc(w, "V15A2F-02", 20)
    w.received_stock("V15A2F", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A2F", 2)], release=False, priority=90)
    w.received_stock("V15A2F", 1, to=L)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=0)
        w.do("finish_location", count_id=cid, location_id=L)
        r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A2F", 2)])
    assert r["status"] == "allocated", r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(2), Decimal(2))
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)
