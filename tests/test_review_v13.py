"""Findings J1–J3 (docs/decisions.md; eighth code review of the published code) — regression tests. Both dialects,
checker per module.

J1: an order not yet released confirmed short after a new version while its own goods were free, and got them back only
    in the re-allocation after the step — in that gap an order with lower priority could take them, or the order fell
    out of the wave being released. J2: the state jumped allocated → short → allocated and the result in the
    inbox stayed short.
J3: _near_first with leaving None and process_replan by the order's stops (tests in test_space.py), a long number
    in the error message H4.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh.api.app import _env_number
from tests.test_review_v6 import _clean, _item, _loc, _order, _q, _status
from tests.test_review_v11 import _lines

S = "stowmesh"


def _history(w, order_id):
    return [r.to_status for r in _q(w, f"SELECT to_status FROM {S}.status_history WHERE entity = 'outbound_order' "
                                       "AND entity_id = %(o)s ORDER BY id", o=order_id)]


# ------------------------------------------------------------------ J1, J2: own goods without a rival at once

def test_J1_unreleased_version_keeps_uncontested_goods(world):
    """Unreleased C (priority 10) holds X on L; ERP replaces line 1 with line 3. A short order with lower priority
    (5) is not a rival — C keeps the goods in the same transaction: the version returns allocated, history has no short
    (before: short, and allocated only after re-allocation in another transaction)."""
    w = world
    iid = _item(w, "V13J1")
    L = _loc(w, "V13J1-01", 10)
    w.received_stock("V13J1", 2, to=L)
    oc, _, _ = _order(w, [("1", "V13J1", 2)], release=False, priority=10)
    low, _, _ = _order(w, [("1", "V13J1", 2)], release=False, priority=5)
    assert _status(w, "outbound_order", low) == "short"
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V13J1", 2)])
    assert r["status"] == "allocated" and r["refilled"] == [], r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert "short" not in _history(w, oc)
    assert _status(w, "outbound_order", low) == "short"
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oc, low):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


@pytest.mark.parametrize("rival", ["earlier", "due", "later"])
def test_J1_equal_priority_rival_ranks_like_refill(world, rival):
    """A short order with the same priority is a rival if re-allocation would serve it first: created before C
    (lower id), or with a due date when C has none — then it gets the goods and C stays short (H1). Created after C
    without a due date it is not a rival — C keeps the goods."""
    w = world
    code = f"V13J1{rival.upper()}"
    _item(w, code)
    L = _loc(w, f"{code}-01", 10)
    head = {"due_at": datetime.now(timezone.utc) + timedelta(hours=4)} if rival == "due" else {}
    doc = w.next_doc("V13R")
    if rival == "earlier":                   # the rival has a lower id, it is allocated only after C
        other = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc,
                     erp_doc_no=doc, lines=[("1", code, 2)], priority=20)["order_id"]
    w.received_stock(code, 2, to=L)
    oc, _, _ = _order(w, [("1", code, 2)], release=False, priority=20)
    if rival == "earlier":
        w.do("allocate", order_id=other)
    else:
        other, _, _ = _order(w, [("1", code, 2)], release=False, priority=20, **head)
    assert _status(w, "outbound_order", other) == "short"
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", code, 2)])
    won = rival != "later"
    assert r["status"] == ("short" if won else "allocated"), r
    assert _status(w, "outbound_order", other) == ("allocated" if won else "short")
    assert _lines(w, oc)["3"] == (("short", 0, 0) if won else ("allocated", 2, 0))
    for oid in (oc, other):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_J1_own_replan_is_not_rival(world):
    """A replan request of another order's allocation of the item is a rival (test_review_v12 H1); an open request
    of C's own allocation is not a rival — the new line 3 gets the goods C let go from line 1."""
    from tests.test_review_v10 import _alloc, _replan
    w = world
    iid = _item(w, "V13J1O")
    L = _loc(w, "V13J1O-01", 10)
    w.received_stock("V13J1O", 4, to=L)
    oc, (l1, l2), _ = _order(w, [("1", "V13J1O", 2), ("2", "V13J1O", 2)], release=False, priority=10)
    rid = _replan(w, L, iid, _alloc(w, l2), "expired")
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2,
             lines=[("2", "V13J1O", 2), ("3", "V13J1O", 2)])
    assert r["status"] == "allocated", r
    assert "short" not in _history(w, oc)
    assert _lines(w, oc)["3"] == ("allocated", 2, 0)
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    assert _status(w, "replan_request", rid) in ("cancelled", "done")
    _clean(w)


# ------------------------------------------------------------------ J3: error message H4

def test_J3_long_number_shortened_in_error(monkeypatch):
    tiny = "0." + "0" * 400 + "1"
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", tiny)
    with pytest.raises(ValueError) as e:
        _env_number("STOWMESH_TICK_SECONDS", None, 0, upper=86400, least=1)
    msg = str(e.value)
    assert "too small" in msg and "(403 characters)" in msg and len(msg) < 120, msg
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", "1e3")
    with pytest.raises(ValueError, match=r"= '1e3': must be a number"):
        _env_number("STOWMESH_TICK_SECONDS", None, 0, upper=86400, least=1)
