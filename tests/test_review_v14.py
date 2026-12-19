"""Findings X1–X3 (docs/decisions.md; ninth code review of the published code) — regression tests. Both dialects,
checker per module.

X1: the plan of a new version of an unreleased order skipped the item's released goods with a rival, but allocation read
    the free state only after the release — a stock row that already held free goods was a candidate and the order took
    everything back (H1 bypassed, the rival stayed permanently short).
X2: the rival was left all the item's released goods even though it lacked 1 pc — the rest was free for anyone.
X3: every replanning request was a rival, even a request of an order with a lower rank. The X3 fix
    diverged from re-allocation (the request goes first regardless of rank, Q1) — reverted in A1, the test is
    in tests/test_review_v15.py.
"""
from decimal import Decimal

from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _status
from tests.test_review_v10 import _alloc, _replan
from tests.test_review_v11 import _lines


def test_X1_free_goods_on_row_do_not_bypass_rival(world):
    """Released A (priority 50) lost goods on L (request expired). Unreleased C (priority 5) holds 2 pcs on M,
    where 1 more pc lies free; ERP replaces its line 1 with line 3. C may take 3 − 2 = 1 pc: A gets 2 pcs on M
    without shortage, C re-allocates with the goods on L that A released (before, C took both pieces back on M, A got
    1 pc and stayed permanently short by 1)."""
    w = world
    iid = _item(w, "V14X1")
    L, M = _loc(w, "V14X1-01", 10), _loc(w, "V14X1-02", 20)
    w.received_stock("V14X1", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V14X1", 2)], priority=50)
    w.received_stock("V14X1", 3, to=M)
    oc, _, _ = _order(w, [("1", "V14X1", 2)], release=False, priority=5)
    assert w.stock(M, iid) == (Decimal(3), Decimal(2))
    _replan(w, L, iid, _alloc(w, la), "expired")
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V14X1", 2)])
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert {x.location_id for x in _open_allocs(w, la)} == {M} and sum(x.rest for x in _open_allocs(w, la)) == 2
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(3), Decimal(3)) and w.stock(L, iid) == (Decimal(2), Decimal(1))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_X2_rival_gets_only_what_it_needs(world, monkeypatch):
    """Unreleased C (priority 10) holds 10 pcs; a short order with priority 90 lacks 1 pc. New version of C (line 1 →
    line 3) keeps 9 pcs in the same transaction and leaves only 1 pc free for the rival (before, it released all
    10 and anyone could take them before re-allocation after the step). Re-allocation after the step is off here."""
    import stowmesh.domain
    w = world
    iid = _item(w, "V14X2")
    L = _loc(w, "V14X2-01", 10)
    w.received_stock("V14X2", 10, to=L)
    oc, _, _ = _order(w, [("1", "V14X2", 10)], release=False, priority=10)
    high, _, _ = _order(w, [("1", "V14X2", 1)], release=False, priority=90)
    assert _status(w, "outbound_order", high) == "short"
    with monkeypatch.context() as m:
        m.setattr(stowmesh.domain, "refill_items", lambda *a, **k: [])
        r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V14X2", 10)])
    assert r["status"] == "short", r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("short", 9, 0)}
    assert w.stock(L, iid) == (Decimal(10), Decimal(9))
    assert w.do("allocate", order_id=high)["status"] == "allocated"
    for oid in (oc, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)
