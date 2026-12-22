"""Findings M1–M24 (docs/decisions.md) — regression tests. Both dialects, checker after the module.

M1 (high): side requests for replanning (foreign allocations on "Not found", tag move, count
    shortage) were never processed — the order silently hung. Now run() processes them right after step confirmation
    (separate transaction), the rest goes to the planner (wave_tick) and the checker reports an open request > 30 min.
M2 (high): a pending shortage write-off could be moved (putaway) — creating goods that do not physically exist.
M3/M4: goods to the loan location or cart outside lending/collection; recount of the loan location from a signal.
M5–M8, M17, M18: races and states in the ERP integration.
M9–M11, M19, M20, M23: waves, cart runs, allocation swaps, domain details.
"""
import os
import re
import subprocess
import uuid
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import stowmesh.domain as dom
import stowmesh.waves as waves_mod
from stowmesh import inbox, outbox
from stowmesh.core import NOW, Ctx, DomainError, Retry
from stowmesh.ddl import install
from stowmesh.domain import _insert
from stowmesh.invariants import check
from tests.conftest import World
from tests.dbs import fresh_db, shifted

S = "stowmesh"


# ------------------------------------------------------------------ helpers

@pytest.fixture
def own(world, request):
    """Dedicated database for a test that deliberately breaks state (outbox, checker)."""
    name = "sm_review_v6_" + request.node.originalname.split("_")[1].lower()
    db = fresh_db(world.dialect, db=name)
    install(db)
    w = World(db)
    w.dialect = world.dialect
    yield w
    db.close()


def _q(w, sql, **p):
    with w.db.connect() as c:
        return c.all(sql, p)


def _x(w, sql, **p):
    with w.db.begin() as c:
        return c.execute(sql, p)


def _item(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _loc(w, code, walk=None, kind="storage"):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind, walk_seq=walk))


def _sscc():
    return f"68{uuid.uuid4().int % 10**16:016d}"


def _order(w, lines, release=True, **head):
    doc = w.next_doc("V6O")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines, **head)
    w.do("allocate", order_id=o["order_id"])
    pid = None
    if release:
        w.do("release", order_id=o["order_id"])
        pid = w.do("open_parcel", order_id=o["order_id"], sscc=_sscc())["parcel_id"]
    return o["order_id"], [ln["line_id"] for ln in o["lines"]], pid


def _task(w, line_id):
    return _q(w, f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s ORDER BY id", l=line_id)[0].id


def _status(w, table, row_id):
    return _q(w, f"SELECT status FROM {S}.{table} WHERE id = %(i)s", i=row_id)[0].status


def _open_allocs(w, line_id):
    return _q(w, f"SELECT a.id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id FROM {S}.allocation a "
                 f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.outbound_line_id = %(l)s AND a.status = 'open' "
                 "ORDER BY a.id", l=line_id)


def _stock_id(w, location_id, item_id):
    return _q(w, f"SELECT MIN(id) AS id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
              l=location_id, i=item_id)[0].id


def _backdate(w, table, row_id, minutes):
    sql = f"UPDATE {S}.{table} SET created_at = {shifted(w.dialect, 'created_at', '-%(m)s', 'minute')} WHERE id = %(i)s"
    _x(w, sql, m=minutes, i=row_id)


def _received(w, code, qty):
    """Receipt with received goods on the dock (part not yet closed). Returns the receipt id."""
    doc = w.next_doc("V6R")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, qty)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=qty, location_id=w.dock)
    return o["order_id"]


def _clean(w):
    with w.db.connect() as c:
        assert check(c) == {}


@pytest.fixture(scope="module")
def places(world):
    """Loan location and cart for M3/M4 (one loan location per warehouse)."""
    w = world
    return {"loan": _loc(w, "V6-U-DRZ", kind="loan"), "cart": _loc(w, "V6-VOZ-1", kind="cart")}


# ------------------------------------------------------------------ M1

def test_M1_side_replan_processed_after_step(world):
    """Both A and B have an allocation on L. Picker A reports 'Not found' on L: B's allocation is replanned right
    after the step (previously the request hung open and order B stayed invisible)."""
    w = world
    iid = _item(w, "V6M1")
    L, M = _loc(w, "V6M1-01", 10), _loc(w, "V6M1-02", 20)
    w.received_stock("V6M1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1", 2)], release=False)
    w.received_stock("V6M1", 4, to=M)
    r = w.do("pick_short", task_id=_task(w, la), location_id=L)
    assert len(r["replans"]) == 1
    assert _status(w, "replan_request", r["replans"][0]) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]          # B no longer waits on L
    assert _q(w, f"SELECT COUNT(*) AS n FROM {S}.replan_request WHERE status = 'open' AND item_id = %(i)s",
              i=iid)[0].n == 0
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M1_scheduler_sweeps_and_checker_sees_stale(world):
    """A request nobody processed after the step (crash, race) is a checker error after 30 min and the planner
    processes it once it is older than 2 min."""
    w = world
    _item(w, "V6M1B")
    L, M = _loc(w, "V6M1B-01", 10), _loc(w, "V6M1B-02", 20)
    w.received_stock("V6M1B", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1B", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1B", 2)], release=False)
    w.received_stock("V6M1B", 4, to=M)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    assert _status(w, "replan_request", rid) == "open"
    _backdate(w, "replan_request", rid, 31)
    with w.db.connect() as c:
        assert check(c).get("12_replan_stale") == [rid]
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert rid in r["replans"] and _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M1_api_process_runs_scheduler(world):
    """A failed request is taken by the planner running in the API process (create_app(tick_seconds)) — without
    anyone calling wave_tick. With tick_seconds=0 (tests) the planner does not run."""
    import time
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    w = world
    _item(w, "V6M1D")
    L, M = _loc(w, "V6M1D-01", 10), _loc(w, "V6M1D-02", 20)
    w.received_stock("V6M1D", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1D", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1D", 2)], release=False)
    w.received_stock("V6M1D", 4, to=M)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    _backdate(w, "replan_request", rid, 3)
    with TestClient(create_app(w.db)):
        time.sleep(0.5)
    assert _status(w, "replan_request", rid) == "open"
    with TestClient(create_app(w.db, tick_seconds=1)):       # Q7: the shortest interval is 1 s
        for _ in range(150):
            if _status(w, "replan_request", rid) == "done":
                break
            time.sleep(0.1)
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]
    assert _q(w, f"SELECT pin_hash FROM {S}.app_user WHERE login = 'scheduler'")[0].pin_hash is None
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


@pytest.fixture(scope="module")
def api(world):
    from tests.test_api import Api
    return Api(world)


def test_M1_lead_sees_open_replans(world, api):
    """Reading /v1/work/replans: the supervisor (office) sees open requests with the order, the worker does not."""
    w = world
    _item(w, "V6M1C")
    L = _loc(w, "V6M1C-01", 10)
    w.received_stock("V6M1C", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1C", 2)])
    ob, _, _ = _order(w, [("1", "V6M1C", 2)], release=False)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    r = api.client.get("/v1/work/replans", headers={"Authorization": f"Bearer {office}"})
    assert r.status_code == 200, r.text
    assert [x["order_id"] for x in r.json()["rows"] if x["request_id"] == rid] == [ob]
    assert api.client.get("/v1/work/replans", headers={"Authorization": f"Bearer {jano}"}).status_code == 403
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ M2

def test_M2_pending_writeoff_cannot_be_moved(world):
    """L has 10 pcs, all allocated. The count finds 6 — a write-off of 4 pcs is pending. After cancelling the order
    only 6 pcs can be moved; the write-off then writes off 4 pcs from L (previously 10 moved and 0 written off)."""
    w = world
    iid = _item(w, "V6M2")
    L, M = _loc(w, "V6M2-01", 10), _loc(w, "V6M2-02", 20)
    w.received_stock("V6M2", 10, to=L)
    oa, _, _ = _order(w, [("1", "V6M2", 10)], release=False)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=6)
        w.do("finish_location", count_id=cid, location_id=L)
        req = _q(w, f"SELECT id, writeoff_qty FROM {S}.replan_request WHERE status = 'open' "
                    "AND reason = 'count_shortage' AND location_id = %(l)s", l=L)[0]
        assert req.writeoff_qty == 4
        w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")
        st = _stock_id(w, L, iid)
        with pytest.raises(DomainError) as e:
            w.do("putaway", stock_id=st, to_location_id=M, qty=10, reason="presun")
        assert e.value.code == "insufficient_stock" and Decimal(e.value.data["writeoff"]) == 4
        w.do("putaway", stock_id=st, to_location_id=M, qty=6, reason="presun")
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    assert Decimal(res["written_off"]) == 4
    assert w.stock(L, iid) == (Decimal(0), Decimal(0)) and w.stock(M, iid) == (Decimal(6), Decimal(0))
    _clean(w)


def test_M2_pending_writeoff_not_used_for_pick_elsewhere(world):
    """B has an allocation on K, the picker scans L. L has 10 free pcs, 4 of which await a shortage write-off —
    at most 6 can be picked there (previously the allocation moved to 7 pcs and the write-off had nothing left)."""
    w = world
    iid = _item(w, "V6M2P")
    L, K = _loc(w, "V6M2P-01", 10), _loc(w, "V6M2P-02", 20)
    w.received_stock("V6M2P", 10, to=L)
    oa, _, _ = _order(w, [("1", "V6M2P", 10)], release=False)         # all of L for A
    w.received_stock("V6M2P", 7, to=K)
    ob, (lb,), pb = _order(w, [("1", "V6M2P", 7)])
    assert [r.location_id for r in _open_allocs(w, lb)] == [K]
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=6)
        w.do("finish_location", count_id=cid, location_id=L)
        req = _q(w, f"SELECT id FROM {S}.replan_request WHERE status = 'open' "
                    "AND reason = 'count_shortage' AND location_id = %(l)s", l=L)[0]
        w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")
        with pytest.raises(DomainError):
            w.do("pick", task_id=_task(w, lb), qty=7, parcel_id=pb, location_id=L)
        assert [(r.location_id, r.rest) for r in _open_allocs(w, lb)] == [(K, 7)]
        w.do("pick", task_id=_task(w, lb), qty=6, parcel_id=pb, location_id=L)
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    assert Decimal(res["written_off"]) == 4
    assert w.stock(L, iid) == (Decimal(0), Decimal(0))
    _clean(w)


# ------------------------------------------------------------------ M3, M4

def test_M3_goods_only_to_allowed_places(world, places):
    """unpick, receipt, initial stock and move never put goods on the loan location (Z92: a cart without a run is an
    ordinary location of a move)."""
    w = world
    iid = _item(w, "V6M3")
    L = _loc(w, "V6M3-01", 10)
    w.received_stock("V6M3", 3, to=L)
    oid, (line,), pid = _order(w, [("1", "V6M3", 2)])
    w.do("pick", task_id=_task(w, line), qty=2, parcel_id=pid)
    assert w.do("cancel_order", ctx=w.clerk_ctx, order_id=oid, reason="storno")["status"] == "cancel_pending"
    for where in (places["loan"],):
        with pytest.raises(DomainError) as e:
            w.do("unpick", parcel_id=pid, item_id=iid, qty=2, location_id=where)
        assert e.value.code == "bad_location"
    w.do("unpick", parcel_id=pid, item_id=iid, qty=2, location_id=L)
    doc = w.next_doc("V6P")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V6M3", 1)])
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=1, location_id=places["loan"])
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("opening", ctx=w.boss_ctx, location_id=places["loan"], item_id=iid, qty=1, migration_id="V6M3")
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("putaway", stock_id=_stock_id(w, L, iid), to_location_id=places["loan"], qty=1, reason="x")
    assert e.value.code == "bad_location"
    (tag,) = w.tags()
    w.received_stock("V6M3", 1, tag_code=tag, to=L)
    for where in (places["loan"],):
        with pytest.raises(DomainError) as e:
            w.do("tag_move", tag_code=tag, to_location_id=where)
        assert e.value.code == "bad_location"
    _clean(w)


def test_M4_no_recount_on_loan_location(world, places):
    """Neither found_here nor a signal on the loan location creates a recount (it would write off loaned goods)."""
    w = world
    iid = _item(w, "V6M4")
    with pytest.raises(DomainError) as e:
        w.do("found_here", location_id=places["loan"], item_id=iid, qty=1)
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("report_signal", location_id=places["loan"], kind="not_found", item_id=iid)
    assert e.value.code == "bad_location"
    assert not _q(w, f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s", l=places["loan"])
    _clean(w)


# ------------------------------------------------------------------ M5, M6

def test_M5_error_line_remapped_on_every_upsert(world):
    """The code binding was created but the line with the unknown code was not remapped (race): the checker reports
    it and the next item upsert remaps the line (previously not, because the binding already existed)."""
    w = world
    doc = w.next_doc("V6M5")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V6M5", 1)])
    line = o["lines"][0]["line_id"]
    assert _status(w, "outbound_line", line) == "error"
    iid = _item(w, "V6M5")                                  # binding without remapping = state after a race
    with w.db.connect() as c:
        assert check(c).get("12_error_line_mapped_outbound") == [line]
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V6M5", sku="V6M5", name="V6M5")
    assert r["item_id"] == iid and r["remapped"]
    assert _status(w, "outbound_line", line) != "error"
    w.do("cancel_order", order_id=o["order_id"], reason="koniec testu")
    _clean(w)


def _erp(w):
    if not hasattr(w, "v6_send"):
        with w.db.begin() as c:
            u = _insert(c, "app_user", dict(login="erp-v6", display_name="ERP"))
            _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        w.ictx = Ctx(user_id=u, device_id=w.device)

        def send(kind, action, doc, version, payload):
            return inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind=kind, action=action, erp_doc_id=doc,
                                erp_version=version, payload=payload)
        w.v6_send = send
    return w.v6_send


def test_M6_tombstone_is_order_row(world):
    """Cancel v2 before document v1 writes a tombstone as an order line (cancelled, version 2) — v1 ends up
    superseded even under a race (unique key), never as a live order cancelled in the ERP."""
    w = world
    send = _erp(w)
    r = send("outbound_order", "cancel", "V6-M6", 2, {"reason": "zákazník zrušil"})
    assert r["status"] == "applied" and r["result"]["tombstone"] is True
    row = _q(w, f"SELECT id, status, erp_version FROM {S}.outbound_order WHERE erp_doc_id = 'V6-M6'")[0]
    assert (row.status, row.erp_version) == ("cancelled", 2)
    r = send("outbound_order", "upsert", "V6-M6", 1, {"warehouse_code": "W1", "erp_doc_no": "V6-M6",
                                                      "lines": [["1", "X100", "1"]]})
    assert r["status"] == "superseded"
    assert not _q(w, f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s", o=row.id)
    # race: creating v1 hits the tombstone via the unique key (duplicate) — v1 is then an old version
    with pytest.raises(DomainError) as e:
        w.do("create_outbound_order", ctx=w.ictx, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="V6-M6",
             erp_doc_no="V6-M6", lines=[("1", "X100", "1")], erp_version=1)
    assert e.value.code in ("duplicate", "duplicate_doc")
    _clean(w)


# ------------------------------------------------------------------ M7, M8

def test_M7_refill_runs_after_step(world, monkeypatch):
    """Re-allocation is a separate step after confirmation: if it fails (order cancelled concurrently), the putaway
    still stands; re-allocation skips a cancelled order."""
    w = world
    iid = _item(w, "V6M7")
    L = _loc(w, "V6M7-01", 10)
    oid, _, _ = _order(w, [("1", "V6M7", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "short"

    def boom(c, ctx, **kw):
        raise DomainError("bad_state", "výdajku medzitým zrušili")
    monkeypatch.setitem(dom.INTERNAL, "refill_order", boom)
    r = w.received_stock("V6M7", 2, to=L)
    monkeypatch.undo()
    assert r["refilled"] == [] and w.stock(L, iid) == (Decimal(2), Decimal(0))
    w.do("cancel_order", ctx=w.clerk_ctx, order_id=oid, reason="storno")
    with w.db.begin() as c:                                # a cancelled order is no longer re-allocated
        c.allowed = dom._allowed(w.db, c)
        assert dom.outbound.refill(c, w.boss_ctx, warehouse_id=w.wh, item_ids=[iid]) == {"refilled": []}
    oid2, _, _ = _order(w, [("1", "V6M7", 1)], release=False)
    assert _status(w, "outbound_order", oid2) == "allocated"
    w.do("cancel_order", order_id=oid2, reason="koniec testu")
    _clean(w)


def test_M8_manual_ack_resolves_dead_message(own):
    """The receipt part message is dead, the office posts the receipt manually (ack_receipt_part): the message is
    closed as resolved and receipt.closed no longer waits."""
    w = own
    part = w.do("close_receipt_part", order_id=_received(w, "X100", 2))["part_id"]
    msg = _q(w, f"SELECT MAX(id) AS id FROM {S}.outbox_message WHERE message_type = 'receipt.progress'")[0].id
    _x(w, f"UPDATE {S}.outbox_message SET status = 'dead' WHERE id = %(i)s", i=msg)
    w.do("ack_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert _status(w, "receipt_part", part) == "confirmed"
    assert _status(w, "outbox_message", msg) == "resolved"
    _clean(w)


# ------------------------------------------------------------------ M17, M18

def test_M17_ack_does_not_override_rejected(own, monkeypatch):
    """A message is rejected concurrently between read and ack: outbox.ack does not change it to acked (the document
    hold would disappear). requeue clears the lease token."""
    w = own
    w.do("close_receipt_part", order_id=_received(w, "X100", 1))
    (m,) = [x for x in outbox.fetch(w.db, w.erp, limit=50)["messages"] if x["message_type"] == "receipt.progress"]
    real_begin = w.db.begin

    @contextmanager
    def begin(*a, **k):                  # after the SELECT in ack, a concurrent rejection in another connection
        with real_begin(*a, **k) as c:
            real_all = c.all

            def all_(sql, p=None):
                rows = real_all(sql, p)
                monkeypatch.setattr(w.db, "begin", real_begin)
                _x(w, f"UPDATE {S}.outbox_message SET status = 'rejected' WHERE id = %(i)s", i=m["id"])
                return rows
            c.all = all_
            yield c
    monkeypatch.setattr(w.db, "begin", begin)
    r = outbox.ack(w.db, w.erp, [m])
    monkeypatch.undo()
    assert r["acked"] == [] and _status(w, "outbox_message", m["id"]) == "rejected"
    _x(w, f"UPDATE {S}.outbox_message SET status = 'dead' WHERE id = %(i)s", i=m["id"])
    outbox.requeue(w.db, w.erp, m["id"])
    assert _q(w, f"SELECT lease_token FROM {S}.outbox_message WHERE id = %(i)s", i=m["id"])[0].lease_token is None


def test_M18_strict_bool_and_barcodes(world):
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V6M18", 1, {"sku": "V6M18", "name": "Bool", "is_active": "false",
                                           "tag_tracked": "true"})
    assert r["status"] == "applied"
    it = _q(w, f"SELECT is_active, tag_tracked FROM {S}.item WHERE sku = 'V6M18'")[0]
    assert (bool(it.is_active), bool(it.tag_tracked)) == (False, True)
    for i, bad in enumerate(({"is_active": "nie"}, {"barcodes": 5})):      # short code: U10 (test_review_v7)
        r = send("item", "upsert", f"V6M18B{i}", 1, {"sku": f"V6M18B{i}", "name": "Zlé", **bad})
        assert r["status"] == "rejected", bad
    _clean(w)


# ------------------------------------------------------------------ M9, M10, M11

def test_M9_dropped_cart_run_stays_out_of_pool(world):
    w = world
    _item(w, "V6M9")
    w.received_stock("V6M9", 2, to=_loc(w, "V6M9-01", 10))
    oid, _, _ = _order(w, [("1", "V6M9", 1)], release=False)
    (rid,) = w.do("release", order_id=oid)["runs"]
    w.do("assign_run", ctx=w.boss_ctx, run_id=rid, user_id=w.worker)
    _x(w, f"UPDATE {S}.pick_run SET cart_dropped_at = last_seen_at WHERE id = %(r)s", r=rid)
    with w.db.connect() as c:
        now = c.scalar(f"SELECT {NOW[w.dialect]}")
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh, now=now + timedelta(hours=3))
    assert rid not in r["abandoned"] and _status(w, "pick_run", rid) == "assigned"
    for cmd, kw, ctx in (("leave_run", {}, w.ctx), ("assign_run", {"user_id": w.boss}, w.boss_ctx)):
        with pytest.raises(DomainError) as e:
            w.do(cmd, ctx=ctx, run_id=rid, **kw)
        assert e.value.code == "bad_state", cmd
    _x(w, f"UPDATE {S}.pick_run SET cart_dropped_at = NULL WHERE id = %(r)s", r=rid)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M10_stale_pool_retries_instead_of_error(world, monkeypatch):
    """The queue read without a lock contains an order meanwhile taken by another wave: the wave is rebuilt
    from the queue (Retry), the picker gets no error."""
    w = world
    _item(w, "V6M10")
    w.received_stock("V6M10", 5, to=_loc(w, "V6M10-01", 10))
    a, _, _ = _order(w, [("1", "V6M10", 1)], release=False)
    b, _, _ = _order(w, [("1", "V6M10", 1)], release=False)
    w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code="V6M10", name="Ručná",
         release_mode="manual")
    taken = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, order_ids=[a])["wave_id"]
    calls = []

    def pool(c, wh, template=None, rules=None, now=None):
        calls.append(1)
        return ([a, b] if len(calls) == 1 else [b]), {}
    monkeypatch.setattr(waves_mod, "_pool", pool)
    r = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, template_code="V6M10")
    monkeypatch.undo()
    assert r["orders"] == [b] and len(calls) == 2
    for wid in (taken, r["wave_id"]):
        w.do("cancel_wave", ctx=w.clerk_ctx, wave_id=wid, reason="koniec testu")
    for oid in (a, b):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M10_tick_template_failure_isolated(world, monkeypatch):
    """One failing template does not stop the planner — other templates and abandoned runs proceed, error in result."""
    w = world
    for code in ("V6T1", "V6T2"):
        w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code=code, name=code,
             release_mode="scheduled", times="06:00")
    ids = {x.code: x.id for x in _q(w, f"SELECT id, code FROM {S}.wave_template WHERE code IN ('V6T1', 'V6T2')")}
    seen, real = [], dom.INTERNAL["tick_template"]

    def tick(c, ctx, *, warehouse_id, template_id, now=None):
        seen.append(template_id)
        if template_id == ids["V6T1"]:
            raise DomainError("bad_state", "pokazená šablóna")
        return real(c, ctx, warehouse_id=warehouse_id, template_id=template_id, now=now)
    monkeypatch.setitem(dom.INTERNAL, "tick_template", tick)
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    monkeypatch.undo()
    assert ids["V6T2"] in seen
    assert [(e["step"], e["id"], e["code"]) for e in r["errors"]] == [("tick_template", ids["V6T1"], "bad_state")]
    _x(w, f"UPDATE {S}.wave_template SET is_active = %(f)s WHERE code IN ('V6T1', 'V6T2')", f=False)
    _clean(w)


def test_M11_tag_move_to_shelf_refills_short(world):
    w = world
    iid = _item(w, "V6M11")
    L = _loc(w, "V6M11-01", 10)
    oid, _, _ = _order(w, [("1", "V6M11", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "short"
    (tag,) = w.tags()
    w.received_stock("V6M11", 2, tag_code=tag)
    assert _status(w, "outbound_order", oid) == "short"           # no allocation on the dock
    r = w.do("tag_move", tag_code=tag, to_location_id=L)
    assert r["refilled"] == [{"order_id": oid, "status": "allocated"}]
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    assert w.stock(L, iid)[0] == 0                                  # goods are on the tag, not directly on L
    _clean(w)


# ------------------------------------------------------------------ M23, M24

def test_M23_loan_due_date_and_location(world, places):
    """The return date is validated (a date, not in the past of the warehouse day) also on change; with two active
    loan locations nothing is loaned at random, the return takes the item from the location it left."""
    w = world
    iid = _item(w, "V6M23")
    L = _loc(w, "V6M23-01", 10)
    w.received_stock("V6M23", 3, to=L)
    for bad in ("2001-01-01", "zajtra"):
        with pytest.raises(DomainError) as e:
            w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1", name="Hana", due_on=bad)
        assert e.value.code == "bad_date", bad
    lid = w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1", name="Hana")["loan_id"]
    with pytest.raises(DomainError) as e:
        w.do("change_loan", ctx=w.boss_ctx, loan_id=lid, due_on="2001-01-01")
    assert e.value.code == "bad_date"
    second = _loc(w, "V6-U-DRZ2", kind="loan")
    with pytest.raises(DomainError) as e:
        w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1")
    assert e.value.code == "loans_ambiguous"
    w.do("return_loan", ctx=w.boss_ctx, loan_id=lid, qty=1, location_id=L)       # from the location the item left
    assert _status(w, "loan", lid) == "closed"
    _x(w, f"UPDATE {S}.location SET is_active = %(f)s WHERE id = %(i)s", f=False, i=second)
    _clean(w)


def test_M23_unrelease_frees_shipment(world):
    """A returned wave releases the order shipment — otherwise the returned order would block others' ship_shipment."""
    w = world
    _item(w, "V6SH")
    w.received_stock("V6SH", 4, to=_loc(w, "V6SH-01", 10))
    w.set("pick_grouping", "pick")
    w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Spolu", "pick": "discrete", "grouping": "pick"}])
    try:
        ship_to = {"street": "Dlhá 7", "zip": "94901"}
        a, _, _ = _order(w, [("1", "V6SH", 1)], release=False, customer_ref="V6-K", ship_to=ship_to)
        b, _, _ = _order(w, [("1", "V6SH", 1)], release=False, customer_ref="V6-K", ship_to=ship_to)
        wid = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, order_ids=[a, b], release=True)["wave_id"]
        sid = _q(w, f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", o=a)[0].shipment_id
        assert sid is not None
        w.do("unrelease_wave", ctx=w.clerk_ctx, wave_id=wid)
        assert {x.shipment_id for x in _q(w, f"SELECT shipment_id FROM {S}.outbound_order WHERE id IN (%(a)s, %(b)s)",
                                          a=a, b=b)} == {None}
        assert _status(w, "shipment", sid) == "cancelled"
        w.do("cancel_wave", ctx=w.clerk_ctx, wave_id=wid, reason="koniec testu")
        for oid in (a, b):
            w.do("cancel_order", order_id=oid, reason="koniec testu")
    finally:
        w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")
        w.set("pick_grouping", "none")
    _clean(w)


def test_M23_rejected_step_with_new_data_writes_signals(world):
    """The same step ID with different data (the picker scanned another empty spot) writes a signal for the new spot;
    a repeat with the same data does not (K26)."""
    w = world
    iid = _item(w, "V6SIG")
    M, E1, E2 = _loc(w, "V6SIG-01", 10), _loc(w, "V6SIG-02", 20), _loc(w, "V6SIG-03", 30)
    w.received_stock("V6SIG", 1, to=M)
    oid, (line,), pid = _order(w, [("1", "V6SIG", 1)])

    def found_here(loc):
        return _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = 'found_here' AND location_id = %(l)s "
                     "AND item_id = %(i)s", l=loc, i=iid)[0].n

    step = uuid.uuid4()
    for loc in (E1, E1, E2):
        with pytest.raises(DomainError) as e:
            w.step("pick", step, task_id=_task(w, line), qty=1, parcel_id=pid, location_id=loc)
        assert e.value.code == "insufficient_stock"
    assert (found_here(E1), found_here(E2)) == (1, 1)
    # same data, but a new rejection reason (goods for another order meanwhile arrived at E2): new signal
    w.received_stock("V6SIG", 2, to=E2)
    other, _, _ = _order(w, [("1", "V6SIG", 2)])
    r = w.step("pick", step, task_id=_task(w, line), qty=1, parcel_id=pid, location_id=E2)
    assert (r["status"], r["code"]) == ("pending_replan", "reserved_by_other")
    assert _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = 'other_location_pick' "
                 "AND location_id = %(l)s AND item_id = %(i)s", l=M, i=iid)[0].n == 1
    for rid in r["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for o in (oid, other):
        w.do("cancel_order", order_id=o, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ M19, M20

def test_M19_two_foreign_swaps_merge(world):
    """B needs 2 pcs on L, where there are two foreign allocations of 1 pc each: after both swaps B has one allocation
    of 2 pcs on L and a step with 2 pcs passes (previously over_pick)."""
    w = world
    _item(w, "V6M19")
    L, M = _loc(w, "V6M19-01", 10), _loc(w, "V6M19-02", 20)
    w.received_stock("V6M19", 2, to=L)
    a1, _, _ = _order(w, [("1", "V6M19", 1)], release=False)
    a2, _, _ = _order(w, [("1", "V6M19", 1)], release=False)
    w.received_stock("V6M19", 2, to=M)
    ob, (lb,), pb = _order(w, [("1", "V6M19", 2)])
    r = w.do("pick", task_id=_task(w, lb), qty=2, parcel_id=pb, location_id=L)
    assert (r["status"], r["code"], len(r["replan_ids"])) == ("pending_replan", "reserved_by_other", 2)
    for rid in r["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, lb)] == [(L, 2)]
    w.do("pick", task_id=_task(w, lb), qty=2, parcel_id=pb, location_id=L)
    assert _status(w, "outbound_order", ob) == "picked"
    for oid in (ob, a1, a2):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M20_scan_of_other_warehouse_location(world):
    w = world
    _item(w, "V6M20")
    w.received_stock("V6M20", 1, to=_loc(w, "V6M20-01", 10))
    oid, (line,), pid = _order(w, [("1", "V6M20", 1)])
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="V6W2", name="Iný sklad"))
        z2 = _insert(c, "zone", dict(warehouse_id=wh2, code="Z", name="Z"))
        far = _insert(c, "location", dict(warehouse_id=wh2, zone_id=z2, code="V6W2-01", kind="storage"))
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=far)
    assert e.value.code == "wrong_location"
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ M12, M13 (API)

def _bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_M12_bad_input_is_422_not_500(world, api):
    """NUL in the query, in login, in a command and in an ERP message; nan in a score; a huge integer; a bad shape of
    the space model — all 422 (previously 500 and the adapter retried forever)."""
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.get("/v1/stock?sku=a%00b", headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    r = api.post("/v1/auth/login", api.rf1, login="x\x00y", pin="123456")
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    r = api.cmd("upsert_issue_reason", office, code="V6\x00", name="NUL")
    assert r.status_code == 422
    r = api.post("/v1/inbox", api.erp, doc_kind="item", action="upsert", erp_doc_id="V6\x00M12", erp_version=1,
                 payload={"sku": "V6M12", "name": "x"})
    assert r.status_code == 422
    with pytest.raises(DomainError) as e:
        _erp(w)("item", "upsert", "V6M12", 1, {"sku": "V6M12", "name": "a\x00b"})
    assert e.value.code == "invalid_value"                      # Q6: as over HTTP
    for bad in ("nan", "inf", "-inf"):
        r = api.client.get(f"/v1/signals/scores?warehouse_id={w.wh}&min_score={bad}", headers=_bearer(office))
        assert r.status_code == 422, (bad, r.text)
    r = api.cmd("allocate", office, order_id=10**30)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert dom.fingerprint("allocate", {"order_id": 10**30})          # the step fingerprint handles a huge number too
    for model in ({"spaces": 5}, {"nodes": [1]}, {"edges": "x"}):
        with pytest.raises(DomainError) as e:
            w.do("import_space_model", ctx=w.boss_ctx, warehouse_id=w.wh, model=model)
        assert e.value.code == "bad_space", model
    assert api.client.get("/v1/health").status_code == 200


def test_M13_loans_and_issues_hide_people(world, api):
    """Holders and loans are visible only to lending, office and supervisor; the worker is not shown who made an
    issue and to whom it went."""
    from stowmesh.api.auth import issue_token, register_device, set_pin
    w = world
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="v6-pozicka", display_name="Výdajňa V6"))
        _insert(c, "user_role", dict(user_id=u, role="lender"), returning=False)
    set_pin(w.db, "v6-pozicka", "246810")
    register_device(w.db, "RF-V6L", "scanner")
    lender = api.login(issue_token(w.db, "RF-V6L"), "v6-pozicka", "246810")
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    _item(w, "V6M13")
    L = _loc(w, "V6M13-01", 10)
    w.received_stock("V6M13", 2, to=L)
    iid = _q(w, f"SELECT id FROM {S}.item WHERE sku = 'V6M13'")[0].id
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="V6X", name="Likvidácia")
    done = w.do("issue_stock", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="V6X", recipient="Ján Novák",
                issue_lines=[{"location_id": L, "item_id": iid, "qty": "1"}])
    for path in ("/v1/loans", "/v1/borrowers"):
        assert api.client.get(path, headers=_bearer(jano)).status_code == 403, path
        for tok in (lender, office):
            assert api.client.get(path, headers=_bearer(tok)).status_code == 200, path
    rows = api.client.get("/v1/issues", headers=_bearer(jano)).json()["rows"]
    (mine,) = [x for x in rows if x["issue_no"] == done["issue_no"]]
    assert not {"created_by", "created_by_name", "recipient"} & set(mine)
    one = api.client.get(f"/v1/issues/{mine['issue_id']}", headers=_bearer(jano)).json()
    assert "created_by_name" not in one and "recipient" not in one and one["lines"]
    full = api.client.get(f"/v1/issues/{mine['issue_id']}", headers=_bearer(office)).json()
    assert (full["recipient"], full["created_by_name"]) == ("Ján Novák", "Účtáreň")
    _clean(w)


# ------------------------------------------------------------------ M15, M21, M22 (API)

def _device(w, code):
    from stowmesh.api.auth import issue_token, register_device
    register_device(w.db, code, "scanner")
    return issue_token(w.db, code)


def _expires_in_min(w, token):
    from stowmesh.api.auth import token_hash
    left = {"postgresql": "EXTRACT(EPOCH FROM expires_at - now())",
            "mssql": "DATEDIFF(second, SYSDATETIMEOFFSET(), expires_at)",
            "mariadb": "TIMESTAMPDIFF(MICROSECOND, NOW(6), expires_at) / 1000000"}[w.dialect]
    (r,) = _q(w, f"SELECT {left} AS s FROM {S}.api_token WHERE token_hash = %(h)s", h=token_hash(token))
    return float(r.s) / 60


def test_M15_session_expires_when_idle(world, api):
    """A session on a shared scanner: valid 30 min since the last request (sliding), at most session_hours."""
    from stowmesh.api.auth import token_hash
    w = world
    tok = api.login(_device(w, "RF-V6IDLE"), "jano", "123456")
    assert 28 < _expires_in_min(w, tok) <= 30                       # not 24 h
    h = token_hash(tok)
    shift = shifted(w.dialect, "now", 5, "minute")
    _x(w, f"UPDATE {S}.api_token SET expires_at = {shift} WHERE token_hash = %(h)s", h=h)
    assert api.client.get("/v1/auth/me", headers=_bearer(tok)).status_code == 200
    assert 29.9 < _expires_in_min(w, tok) <= 31                     # the request extended validity (Y10: idle + 1 min)
    old = shifted(w.dialect, "now", -1439, "minute")
    _x(w, f"UPDATE {S}.api_token SET created_at = {old}, expires_at = {shift} "
          "WHERE token_hash = %(h)s", h=h)
    assert api.client.get("/v1/auth/me", headers=_bearer(tok)).status_code == 200
    assert _expires_in_min(w, tok) <= 1.1                            # at most 24 h since login
    past = shifted(w.dialect, "now", -1, "minute")
    _x(w, f"UPDATE {S}.api_token SET expires_at = {past} WHERE token_hash = %(h)s", h=h)
    r = api.client.get("/v1/auth/me", headers=_bearer(tok))
    assert (r.status_code, r.json()["error"]) == (401, "invalid_token")


def test_M21_not_found_needs_location_over_http(world, api):
    """'Not found' over HTTP without location_id = 422 (not applied to a spot the picker has not visited yet)."""
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("pick_short", jano, task_id=1, reason="not_found")
    assert r.status_code == 422 and "location_id" in r.text


def test_M22_api_hardening(world, api, caplog):
    """A locked device creates no counter rows; the login limit is case-insensitive; a foreign adapter
    document = 404; /docs disabled by default; login in the log without CR/LF; too many query parameters = 422."""
    from stowmesh.api import create_app
    from fastapi.testclient import TestClient
    w = world
    dev = _device(w, "RF-V6PIN")
    for i in range(10):
        assert api.post("/v1/auth/login", dev, login=f"v6-nik-{i}", pin="000000").status_code == 401
    count = lambda: _q(w, f"SELECT COUNT(*) AS n FROM {S}.pin_throttle")[0].n
    before = count()
    for i in range(20):
        r = api.post("/v1/auth/login", dev, login=f"v6-iny-{i}", pin="000000")
        assert (r.status_code, r.json()["error"]) == (429, "device_locked")
    assert count() == before                                        # previously +20 rows

    dev2 = _device(w, "RF-V6CASE")
    for login in ("V6Case", "v6case", "V6CASE", "v6Case", "v6CASE"):
        assert api.post("/v1/auth/login", dev2, login=login, pin="000000").status_code == 401
    r = api.post("/v1/auth/login", dev2, login="V6case", pin="000000")
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")

    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        other = _insert(c, "erp_system", dict(code="V6OTHER", adapter="test", owner_id=owner))
    _item(w, "V6M22")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=other, erp_doc_id="V6M22", erp_doc_no="V6M22",
             lines=[("1", "V6M22", 1)])
    r = api.cmd("cancel_order", api.erp, order_id=o["order_id"], reason="x")
    assert (r.status_code, r.json()["error"]) == (404, "not_found")    # not 403 "belongs to another system"
    w.do("cancel_order", order_id=o["order_id"], reason="koniec testu")

    assert [api.client.get(p).status_code for p in ("/docs", "/openapi.json")] == [404, 404]
    with caplog.at_level("WARNING", logger="stowmesh.api"):
        api.post("/v1/auth/login", dev2, login="zly\r\nFAKE riadok", pin="000000")
    assert all("\n" not in r.getMessage() for r in caplog.records)
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.get("/v1/outbound?" + "&".join(["status=new"] * 250), headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    assert TestClient(create_app(w.db, docs=True)).get("/openapi.json").status_code == 200


def test_M22_inbox_limits_and_hides_db_text(world, monkeypatch):
    """A document over 1 000 lines = rejected (SQL Server: at most 2 100 parameters); an unknown processing error
    is written to last_error (visible to the adapter) without the exception text."""
    send = _erp(world)
    lines = [{"erp_line_id": str(i), "item_code": "X", "qty": "1"} for i in range(1001)]
    with pytest.raises(DomainError) as e:
        inbox._lines({"lines": lines})
    assert e.value.code == "bad_payload"

    def boom(*a, **k):
        raise RuntimeError("tajny text databazy")
    monkeypatch.setitem(inbox.HANDLERS, "item", boom)
    r = send("item", "upsert", "V6M22-ERR", 1, {"sku": "V6M22E", "name": "x"})
    assert r["status"] == "failed"
    (m,) = _q(world, f"SELECT last_error FROM {S}.inbox_message WHERE erp_doc_id = 'V6M22-ERR'")
    assert "tajny" not in m.last_error and m.last_error.startswith("internal")



# ------------------------------------------------------------------ ch. 5: public repository

ROOT = Path(__file__).resolve().parent.parent
CODE = re.compile(r"(?<![\w/.-])([A-Z])(\d{1,2})(?![\w])")
FAMILIES = set("ZBDWGPOKMREFNCLVU")
NOT_CODES = {"M64", "E0", "C1"}                  # generator constant, barcode symbology identifiers


def _tracked():
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("bez gitu")
    return [f for f in out.splitlines() if f.endswith((".py", ".sql", ".md", ".dart", ".yml", ".kts", ".xml", ".cmd"))]


def _text_files():
    """Every tracked text file (html, txt, json, sh, arb … too — AI review v19 A23): a file that is UTF-8 without a
    zero byte; binaries (images, fonts, APK) are left out."""
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("bez gitu")
    files = {}
    for f in out.splitlines():
        try:
            raw = (ROOT / f).read_bytes()
        except OSError:          # listed but deleted in the working tree
            continue
        if b"\0" in raw:
            continue
        try:
            files[f] = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return files


def _private_names():
    """Names of real people that must not be in the public tree: the author's first name (composed so it is not in the
    text) and the list in STOWMESH_PRIVATE_NAMES (comma separated, kept outside the public repository)."""
    names = ["Pe" + "ter"] + [n.strip() for n in os.environ.get("STOWMESH_PRIVATE_NAMES", "").split(",") if n.strip()]
    return re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", re.I)


def _defined_codes():
    text = (ROOT / "docs" / "decisions.md").read_text(encoding="utf-8")
    codes = {m.group(0) for m in CODE.finditer(text)}
    for a, lo, hi in re.findall(r"\b([A-Z])(\d+)–\1(\d+)\b", text):
        codes |= {f"{a}{n}" for n in range(int(lo), int(hi) + 1)}
    return codes


def test_public_tree_has_no_dead_references():
    """Ch. 5: no references to unpublished documents, no author name outside NOTICE; every decision or finding
    code in the code, schema and tools has an explanation in docs/decisions.md."""
    dead = re.compile(r"design/(?!schema\.|`)|recenzi|\b(0\d|1[0-4]) kap\.|\bv4[a-f]\b", re.I)
    names = _private_names()                      # Y14, AI review v19 A23: in every text file, the list kept privately
    defined, bad, unknown = _defined_codes(), [], set()
    for f, text in _text_files().items():
        for i, line in enumerate(text.splitlines(), 1):
            if f != "tests/test_review_v6.py" and (dead.search(line) or (names.search(line) and f != "NOTICE")):
                bad.append(f"{f}:{i}: {line.strip()[:100]}")
            if f.startswith(("stowmesh/", "design/", "tools/")) and f.endswith(
                    (".py", ".sql", ".md", ".dart", ".yml", ".kts", ".xml", ".cmd")):
                unknown |= {m.group(0) for m in CODE.finditer(line)
                            if m.group(1) in FAMILIES and m.group(0) not in defined | NOT_CODES}
    assert bad == []
    assert sorted(unknown) == []


def test_public_tree_has_no_private_paths():
    """Review v19 T9: no imports from the private repository, no 'do not commit' scratch files, no absolute
    sys.path entries - CI cannot collect such a file and it leaks local paths."""
    private = re.compile(r"Stowmesh-" + "private|necommit|do not " + "commit|sys\\.path\\.insert\\([^)]*['\"][A-Za-z]:", re.I)
    # AI review v19 A23: every text file, and no exception — a private place comes only from an environment variable
    bad = [f"{f}:{i}: {line.strip()[:100]}" for f, text in _text_files().items() if f != "tests/test_review_v6.py"
           for i, line in enumerate(text.splitlines(), 1) if private.search(line)]
    assert bad == []


def test_tests_use_invented_domains():
    """AI review v19 A23: an e-mail address or a web address in tests is of a reserved domain (example.com, .test …),
    never a real company's."""
    addr = re.compile(r"[\w.%+-]+@([\w-]+(?:\.[\w-]+)+)|https?://([\w-]+(?:\.[\w-]+)+)")
    ok = re.compile(r"(^|\.)(example\.(com|org|net)|[\w-]+\.(test|example|invalid|localhost)|localhost|127\.0\.0\.1"
                    r"|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+"
                    r"|schemas\.openxmlformats\.org|www\.w3\.org|purl\.org)$", re.I)    # XML namespaces: names only
    bad = [f"{f}:{i}: {m.group(0)}" for f, text in _text_files().items()
           if f.startswith(("tests/", "app/test/", "app/integration_test/")) and f != "tests/test_review_v6.py"
           for i, line in enumerate(text.splitlines(), 1) for m in addr.finditer(line)
           if not ok.search(m.group(1) or m.group(2))]
    assert bad == [], "\n".join(bad)


def test_tests_have_no_dates_near_today():
    """Review v19 T8: a date literal within 60 days of today goes into the past soon (nightly CI 21.12.2026: a loan due
    date '20.12.' failed) — tests compute dates from today; a date needed as a fixed fact goes to the exceptions."""
    from datetime import date, timedelta
    today = date.today()
    pats = (re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b"), re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(20\d\d)\b"))
    literal = re.compile(r"'[^']*'|\"[^\"]*\"")
    bad = []
    for f in _tracked():
        if not (f.startswith(("tests/", "app/test/")) and f.endswith((".py", ".dart"))) or f == "tests/test_review_v6.py":
            continue
        doc = False                                     # inside a docstring: a date there describes, it is not data
        for i, line in enumerate((ROOT / f).read_text(encoding="utf-8").splitlines(), 1):
            s = line.strip()
            starts_doc = s.startswith(('"""', "r\"\"\""))
            if doc or starts_doc or s.startswith(("#", "//")):
                if s.count('"""') % 2 == 1:
                    doc = not doc
                continue
            code = " ".join(literal.findall(line.split(" # ")[0].split(" // ")[0]))
            for k, rx in enumerate(pats):
                for m in rx.finditer(code):
                    y, mo, d = (m.groups() if k == 0 else m.groups()[::-1])
                    try:
                        when = date(int(y), int(mo), int(d))
                    except ValueError:
                        continue
                    if abs(when - today) <= timedelta(days=60) and "fixed date" not in line:
                        bad.append(f"{f}:{i}: {line.strip()[:100]}")
    assert bad == [], "\n".join(bad)


def test_every_default_setting_has_a_checker():
    """Review v19 T10 (M5, H2): every key of core.DEFAULTS is changed by set_setting with a checker, or is written by
    the system itself (waves.INTERNAL_SETTINGS); nothing is left for a hand-written SQL."""
    from stowmesh import core, waves
    assert set(core.DEFAULTS) == set(waves.SETTINGS) | set(waves.INTERNAL_SETTINGS)
    assert not set(waves.SETTINGS) & set(waves.INTERNAL_SETTINGS)


def test_public_ci_is_locked_down():
    """Ch. 5: CI read-only, third-party action pinned to a SHA, debug APK is not passed off as a release."""
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*\n\s+contents: read", ci, re.M)
    for uses in re.findall(r"uses: (\S+)", ci):
        if not uses.startswith("actions/"):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
    assert "--release" not in ci and "app-release" not in ci
    assert "isolated network" in (ROOT / "README.md").read_text(encoding="utf-8")     # demo without login


def test_keep_test_dbs_reads_the_value_not_its_presence():
    """AI review v19 N2: STOWMESH_KEEP_TEST_DBS=0 drops the test databases like an unset one; a typo stops the run."""
    from tests.conftest import keep_test_dbs
    assert [keep_test_dbs(v) for v in (None, "", "0", "false", "Off", "1", "yes", " TRUE ")] == [
        False, False, False, False, False, True, True, True]
    with pytest.raises(pytest.UsageError):
        keep_test_dbs("keep")
