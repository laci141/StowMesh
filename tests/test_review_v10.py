"""Findings S1–S6 (docs/decisions.md; fifth code review of the published code) — regression tests. Both dialects,
checker after the module.

S1: a young replanning request stopped re-allocation of an item even when not competing for goods; checker silent.
S2: the body check thread limiter got stuck with multiple event loops.
S3: a replanning request of a cancelled order stayed open and blocked re-allocation.
S4: the same deep or unreadable input got different responses depending on escapes and token; details (tracking,
    environment variables, code None).
S5: a new order version freed goods without re-allocation by priority.
S6: the escape pre-check of the body scanned the whole body in the event loop.
"""
import threading
import time
from decimal import Decimal

from stowmesh.core import Replan, add_replan
from stowmesh.domain import _allowed
from stowmesh.invariants import check
from tests.dbs import immutable
from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status, _task, api  # noqa: F401
from tests.test_review_v7 import _age_stock

S = "stowmesh"


def _alloc(w, line_id):
    return _q(w, f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s AND status = 'open'", l=line_id)[0].id


def _replan(w, location_id, item_id, alloc_id, reason, **kw):
    with w.db.begin() as c:
        c.allowed = _allowed(w.db, c)
        return add_replan(c, w.boss_ctx, Replan(w.wh, location_id, item_id, alloc_id, reason, **kw))


def _short_since(w, order_id, minutes):
    """Order state history older by minutes (history is immutable — the trigger is disabled briefly)."""
    shift = {"postgresql": "changed_at - make_interval(mins => %(m)s)",
             "mariadb": "changed_at - INTERVAL %(m)s MINUTE"}.get(w.dialect, "DATEADD(minute, -%(m)s, changed_at)")
    with w.db.begin() as c:
        immutable(c, "status_history", False)
        c.execute(f"UPDATE {S}.status_history SET changed_at = {shift} "
                  "WHERE entity = 'outbound_order' AND entity_id = %(o)s", {"m": minutes, "o": order_id})
        immutable(c, "status_history", True)


# ------------------------------------------------------------------ S1: only competing requests, regardless of age

def test_S1_young_replan_is_processed_before_refill(world):
    """A young request of released order A is processed right after receipt and unreleased S gets the rest of the goods
    (previously re-allocation waited until the request was older than 2 min — never under a steady stream)."""
    w = world
    _item(w, "V10S1")
    L, M = _loc(w, "V10S1-01", 10), _loc(w, "V10S1-02", 20)
    w.received_stock("V10S1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1", 2)], priority=50)
    ox, (lx,), _ = _order(w, [("1", "V10S1", 2)])
    os_, _, _ = _order(w, [("1", "V10S1", 2)], release=False, priority=90)
    assert _status(w, "outbound_order", os_) == "short"
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, lx), location_id=L)["replans"]
    r = w.received_stock("V10S1", 5, to=M)
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    for oid in (oa, ox, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_S1_swap_request_does_not_block_refill(world):
    """A swap with the requester (reserved_by_other) needs no free goods — it does not stop the item re-allocation."""
    w = world
    iid = _item(w, "V10S1R")
    L, M = _loc(w, "V10S1R-01", 10), _loc(w, "V10S1R-02", 20)
    w.received_stock("V10S1R", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1R", 2)])
    os_, _, _ = _order(w, [("1", "V10S1R", 2)], release=False, priority=90)
    al = _alloc(w, la)
    rid = _replan(w, L, iid, al, "reserved_by_other", qty=Decimal(1), for_allocation_id=al)
    r = w.received_stock("V10S1R", 2, to=M)
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "open"
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_S1_checker_waits_only_first_30_min_of_short(world):
    """A competing request excuses a short order with free goods only for the first 30 min of its short state
    (previously unbounded — the checker did not detect a steady stream of young requests)."""
    w = world
    iid = _item(w, "V10S1I")
    L, M = _loc(w, "V10S1I-01", 10), _loc(w, "V10S1I-02", 20)
    w.received_stock("V10S1I", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1I", 2)])
    os_, _, _ = _order(w, [("1", "V10S1I", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    with w.deferred_replans():
        assert w.received_stock("V10S1I", 3, to=M)["refilled"] == []
    _age_stock(w, M, iid, 31)
    with w.db.connect() as c:
        assert "12_short_refill_stale" not in check(c)
    _short_since(w, os_, 31)
    with w.db.connect() as c:
        assert check(c).get("12_short_refill_stale") == [os_]
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert {"order_id": os_, "status": "allocated"} in t["refilled"] and not t["errors"]
    assert _status(w, "replan_request", rid) == "done"
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S3: a cancel cancels requests of its allocations

def test_S3_cancel_closes_replan_and_refills(world):
    """Cancel of order A with an open replanning request: the request is cancelled and the freed goods go at once to
    a short order (previously the request hung, re-allocation waited, checker reported 12_replan_closed_allocation)."""
    w = world
    iid = _item(w, "V10S3")
    L = _loc(w, "V10S3-01", 10)
    w.received_stock("V10S3", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S3", 2)])
    os_, _, _ = _order(w, [("1", "V10S3", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    r = w.do("cancel_order", order_id=oa, reason="storno")
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "cancelled"
    _clean(w)
    w.do("cancel_order", order_id=os_, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S5: a new order version re-allocates

def test_S5_new_version_refills_by_priority(world):
    """Version 2 of order C removes a line: the freed goods go right away to a short order with higher priority
    (previously a manual allocate of a lower-priority order could take them)."""
    w = world
    iid = _item(w, "V10S5")
    _item(w, "V10S5B")
    L = _loc(w, "V10S5-01", 10)
    w.received_stock("V10S5", 2, to=L)
    w.received_stock("V10S5B", 1, to=L)
    oc, _, _ = _order(w, [("1", "V10S5", 2), ("2", "V10S5B", 1)], release=False)
    low, _, _ = _order(w, [("1", "V10S5", 2)], release=False, priority=1)
    high, _, _ = _order(w, [("1", "V10S5", 2)], release=False, priority=90)
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("2", "V10S5B", 1)])
    assert r["removed"] == 1 and r["refilled"] == [{"order_id": high, "status": "allocated"}]
    assert (_status(w, "outbound_order", high), _status(w, "outbound_order", low)) == ("allocated", "short")
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oc, low, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S2: body check limiter per loop

def test_S2_body_check_limiter_per_event_loop(world):
    """12 concurrent requests with an escaped emoji, each in its own event loop (TestClient without with):
    all get a response (previously a shared limiter of 2 threads stayed occupied and further requests hung forever)."""
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    client = TestClient(create_app(world.db))
    body = '{"x": "\\ud83d\\ude00", "y": "%s"}' % ("z" * 2000)
    codes = []

    def post():
        r = client.post("/v1/inbox", content=body, headers={"Content-Type": "application/json"})
        codes.append(r.status_code)
    deadline = time.monotonic() + 30
    for _ in range(3):
        threads = [threading.Thread(target=post, daemon=True) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
    assert len(codes) == 36 and set(codes) == {401}, codes        # a valid pair passes the check, the token is missing


# ------------------------------------------------------------------ S4, S6: same bad input = same response

def _deep(n):
    return '{"a":' * n + "1" + "}" * n


def test_S4_deep_body_same_code_with_and_without_escape(world, api):
    """A too-deep body = 422 invalid_value without escapes, with escaped diacritics and with an escaped pair, with a
    token and without (previously invalid_request or invalid_value by escapes, without a token 401 or 422)."""
    erp = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    anon = {"Content-Type": "application/json"}
    for n in (70, 20000):
        for k, name in enumerate(("Kod", "K\\u00e9d", "K\\ud83d\\ude00d")):
            body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V10S4-%d-%d","erp_version":1,'
                    '"payload":{"sku":"V10S4","name":"%s","x":%s}}') % (n, k, name, _deep(n))
            for head in (erp, anon) if n < 1000 else (erp,):     # a body over 64 KB requires a token first (Q8)
                r = api.client.post("/v1/inbox", content=body, headers=head)
                assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (n, name, r.text[:200])
    _clean(world)


def test_S4_raw_nul_body_is_unreadable(api):
    """A body in UTF-16 (raw NUL bytes) is an unreadable body — invalid_request like any other non-UTF-8 body."""
    body = '{"doc_kind":"item","action":"upsert","erp_doc_id":"V10S4N","erp_version":1,"payload":{}}'
    r = api.client.post("/v1/inbox", content=body.encode("utf-16-le"),
                        headers={"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), r.text
    assert "The request body" in r.json()["message"]


def test_S4_long_tracking_number_one_code(world, api):
    """A tracking number longer than 64 chars = invalid_value at any length (previously invalid_request over 200)."""
    from tests.test_review_v8 import _login_role
    w = world
    _item(w, "V10S4T")
    L = _loc(w, "V10S4T-01", 10)
    w.received_stock("V10S4T", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V10S4T", 1)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    packer = _login_role(w, api, "v10-balic", "packer", "RF-V10S4")
    for n in (65, 201, 5000):
        r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "T" * n})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (n, r.text[:200])
    r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "T" * 64})
    assert r.status_code == 200, r.text
    _clean(w)


def test_S6_body_scan_without_alternation():
    """Pre-check: neither escaped diacritics nor Korean trigger the off-loop check; NUL, a surrogate half
    (escaped and raw) and a deep body do."""
    from stowmesh.api.errors import _needs_check
    assert not any(_needs_check(b'{"a": "K\\u00e9d", "b": [1, 2]}'))
    assert not any(_needs_check('{"a": "한국어"}'.encode()))
    for bad in (b'{"a": "\\u0000"}', b'{"a": "\\ud83d"}', b'{"a": "\xed\xa0\xbd"}', _deep(70).encode()):
        assert any(_needs_check(bad)), bad


# ------------------------------------------------------------------ details

def test_S4_environment_messages(world, monkeypatch):
    """An integer may have the form 30.0; a non-numeric value and a bound with a Slovak message; a parameter error names
    the parameter, not the environment variable."""
    import pytest
    from stowmesh.api import create_app
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "30.0")
    assert create_app(world.db).state.idle_minutes == 30
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "pol hodiny")
    with pytest.raises(ValueError, match="STOWMESH_IDLE_MINUTES = 'pol hodiny': must be a number"):
        create_app(world.db)
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "30.5")
    with pytest.raises(ValueError, match="whole number"):
        create_app(world.db)
    monkeypatch.delenv("STOWMESH_IDLE_MINUTES")
    monkeypatch.setenv("STOWMESH_SESSION_HOURS", "0.001")
    with pytest.raises(ValueError, match=r"allowed is 0\.01667"):
        create_app(world.db)
    monkeypatch.delenv("STOWMESH_SESSION_HOURS")
    with pytest.raises(ValueError, match="^tick_seconds = 0.5"):
        create_app(world.db, tick_seconds=0.5)


def test_S4_none_barcode_is_bad(world):
    """Code None (direct call from Python) is a bad code, not the text "None"."""
    from tests.test_review_v8 import _barcodes
    w = world
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V10NONE", sku="V10NONE", name="N",
             barcodes=[None, "8590000951001"])
    assert r["skipped_barcodes"] == [""] and _barcodes(w, r["item_id"]) == ["8590000951001"]
    _clean(w)
