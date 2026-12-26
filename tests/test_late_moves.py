"""A step from the queue of a device that worked without the network comes after what others wrote meanwhile (design 20):
a movement scanned before a count and written after it, a tag carried on by someone else, a run taken back as abandoned."""
import json
import threading
import time
import uuid
from datetime import timedelta, timezone

import pytest

from stowmesh import counting
from stowmesh.core import NOW, insert
from stowmesh.differences import batch_version, confirm_difference_batch
from stowmesh.domain import Ctx, DomainError, _allowed, run

from tests.test_e4 import _cart, _item, _order, _row
from tests.test_e4 import _loc as _shelf
from tests.test_putaway import _client
from tests.test_review_v4e import _loc, _stock_id

S = "stowmesh"


def _now(w):
    """The time of a scan: later than what was written before it, earlier than what is written after it (the clock of
    SQL Server steps by 4 ms and more, and Python cuts its 100 ns to microseconds)."""
    time.sleep(0.05)
    with w.db.connect() as c:
        t = c.scalar(f"SELECT {NOW[c.dialect]}")
    time.sleep(0.05)
    return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def _late(w, t):
    return Ctx(user_id=w.worker, device_id=w.device, client_step_id=uuid.uuid4(), client_time=t)


def _checks(w, loc, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                        "AND status = 'open'", {"l": loc, "i": item})


def _in_batch(w, loc):
    """Is the difference of the place in a new batch for the ERP?"""
    try:
        b = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    except DomainError as e:
        assert e.code == "nothing_to_batch"
        return 0
    with w.db.connect() as c:
        n = c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d "
                     "ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s AND d.location_id = %(l)s",
                     {"b": b, "l": loc})
    w.do("cancel_difference_batch", w.boss_ctx, batch_id=b, reason="test")
    return n


def _count(w, loc, qty):
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=qty)
    w.do("finish_location", count_id=cid, location_id=loc)


def test_the_difference_waits_until_the_place_is_counted_again(world):
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, "LM-01"), _loc(w, "LM-02")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    _count(w, a, 7)                                                  # 3 were carried away before the count
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == (4, 1)
    assert _in_batch(w, a) == 0                                      # the false shortage does not go to the ERP
    _count(w, a, 7)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == (7, 0)
    assert _in_batch(w, a) == 2                                      # -3 and +3: together nothing


def _sent(w, batch):
    """Quantities the batch sent to the ERP."""
    with w.db.connect() as c:
        rows = c.column(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'difference_batch' "
                        "AND aggregate_id = %(b)s", {"b": batch})
    return [float(ln["qty"]) for r in rows for ln in (json.loads(r) if isinstance(r, str) else r)["lines"]]


def test_a_late_move_takes_the_difference_out_of_a_batch_in_progress(world):
    """The office already has the draft open when the device comes back: the false shortage must not be confirmed."""
    w = world
    w.set("count_check", "0")
    try:                                                             # differences of the tests before
        old = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
        w.do("confirm_difference_batch", w.boss_ctx, batch_id=old)
    except DomainError as e:
        assert e.code == "nothing_to_batch"
    a, b = _loc(w, "LM-40"), _loc(w, "LM-41")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    _count(w, a, 7)
    batch = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    with w.db.connect() as c:
        seen = batch_version(c, batch)
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert _checks(w, a, w.y) == 1
    with pytest.raises(DomainError) as e:
        w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch, version=seen)
    assert e.value.code == "batch_changed"
    assert w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)["lines"] == 0   # nothing is left in it
    assert _sent(w, batch) == []
    _count(w, a, 7)
    assert _in_batch(w, a) == 2                                      # -3 and +3 go together in the next one


def _counted_draft(w, n):
    """Place a with 10 pcs counted as 7 and the difference in a draft; the late step (3 pcs a -> b) is still on the device."""
    w.set("count_check", "0")
    a, b = _loc(w, f"LM-{n}"), _loc(w, f"LM-{n + 1}")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    _count(w, a, 7)
    batch = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    return a, batch, lambda: run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)


def test_a_check_opened_while_the_batch_was_created_stops_the_confirmation(world):
    """The late step did not see the batch yet and the batch did not see its check yet."""
    w = world
    a, batch, _ = _counted_draft(w, 42)
    with w.db.begin() as c:
        insert(c, "stock_check", dict(warehouse_id=w.wh, location_id=a, item_id=w.y, reason="incomplete_count",
                                      opened_by=w.worker))
    with pytest.raises(DomainError) as e:
        w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)
    assert (e.value.code, _sent(w, batch)) == ("batch_changed", [])
    w.do("cancel_difference_batch", w.boss_ctx, batch_id=batch, reason="test")
    assert _in_batch(w, a) == 0
    _count(w, a, 7)


def test_a_late_move_during_the_confirmation_waits_and_leaves_the_batch_as_sent(world):
    w = world
    a, batch, late = _counted_draft(w, 44)
    out = []
    t = threading.Thread(target=lambda: out.append(late()))
    with w.db.begin() as c:
        c.allowed = _allowed(w.db, c)
        confirm_difference_batch(c, w.boss_ctx, batch_id=batch)
        t.start()
        t.join(1)
        assert t.is_alive()                                          # it waits for the batch, not past it
    t.join(30)
    assert len(out) == 1 and _checks(w, a, w.y) == 1
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d "
                        "ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s AND d.location_id = %(l)s",
                        {"b": batch, "l": a}) == 1
    _count(w, a, 7)
    assert _in_batch(w, a) == 1                                      # +3 corrects it in the next one


def _waiting_tag(w, n):
    """A tag on place a with 10 pcs counted as 7; the late step took 3 of them before the count: -3 of the tag waits."""
    w.set("count_check", "0")
    a, b, d = (_loc(w, f"LM-{n + i}") for i in range(3))
    tag = w.tags(1)[0]
    st = w.received_stock("Y200", 10, to=a, tag_code=tag)["to_stock_id"]
    scanned = _now(w)
    _count_tag(w, a, tag, 7)
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
    with w.db.connect() as c:
        tid = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(t)s", {"t": tag})
    assert (_checks(w, a, w.y), _in_batch(w, tid)) == (1, 0)
    return a, d, tag, tid


def _count_tag(w, loc, tag, qty):
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, tag_code=tag, qty=qty)
    w.do("finish_location", count_id=cid, location_id=loc)


def test_the_difference_of_a_tag_waits_also_where_the_tag_is_carried(world):
    w = world
    a, d, tag, tid = _waiting_tag(w, 50)
    w.do("tag_move", tag_code=tag, to_location_id=d)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (1, 0)         # nobody has counted the goods again yet
    _count_tag(w, d, tag, 7)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (0, 2)         # -3 and +3 together


def test_a_waiting_tag_found_by_a_count_elsewhere_is_counted_there(world):
    w = world
    a, d, tag, tid = _waiting_tag(w, 53)
    _count_tag(w, d, tag, 7)                                         # the count itself moves the tag
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (0, 2)


def test_a_round_that_did_not_count_the_tag_does_not_release_its_difference(world):
    """The tag is carried to a place whose round already runs: finishing it says nothing about the tag."""
    w = world
    a, d, tag, tid = _waiting_tag(w, 56)
    w.received_stock("Y200", 5, to=d)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[d])["count_id"]
    w.do("count_scan", count_id=cid, location_id=d, item_id=w.y, qty=5)
    w.do("tag_move", tag_code=tag, to_location_id=d)
    w.do("finish_location", count_id=cid, location_id=d)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (1, 0)


def test_a_tag_skipped_in_the_new_round_keeps_its_difference_waiting(world):
    w = world
    a, d, tag, tid = _waiting_tag(w, 59)
    w.received_stock("Y200", 5, to=a)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=5)
    w.do("finish_location", count_id=cid, location_id=a, partial=True)
    assert (_checks(w, a, w.y), _in_batch(w, tid)) == (1, 0)


@pytest.mark.parametrize("found", [10, 0])
def test_a_tag_counted_as_gone_waits_until_it_is_counted_where_it_is(world, found):
    """A colleague did not find the tag, because it had been carried away without the network: -10 and nothing on it."""
    w = world
    w.set("count_check", "0")
    n = 62 if found else 64
    a, d = _loc(w, f"LM-{n}"), _loc(w, f"LM-{n + 1}")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 10, to=a, tag_code=tag)
    w.received_stock("Y200", 5, to=d)
    scanned = _now(w)
    _count_tag(w, a, tag, 0)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[d])["count_id"]
    w.do("count_scan", count_id=cid, location_id=d, item_id=w.y, qty=5)
    run(w.db, _late(w, scanned), "tag_move", tag_code=tag, to_location_id=d)
    with w.db.connect() as c:
        tid = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(t)s", {"t": tag})
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (1, 0)
    w.do("finish_location", count_id=cid, location_id=d)             # this round did not count the tag
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (1, 0)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[d])["count_id"]
    w.do("count_scan", count_id=cid, location_id=d, item_id=w.y, qty=5)
    r = w.do("finish_location", count_id=cid, location_id=d)         # the next one asks for it
    assert (r["status"], _checks(w, d, w.y), _in_batch(w, tid)) == ("incomplete", 1, 0)
    cid = r["recount_count_location_id"]
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT count_id FROM {S}.count_location WHERE id = %(i)s", {"i": cid})
    w.do("count_scan", count_id=cid, location_id=d, item_id=w.y, qty=5)
    w.do("count_scan", count_id=cid, location_id=d, tag_code=tag, qty=found)
    w.do("finish_location", count_id=cid, location_id=d)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (0, 2 if found else 1)


@pytest.mark.parametrize("found", [5, 0])
def test_loose_goods_booked_to_zero_wait_until_they_are_counted(world, found):
    """The late step took the last booked loose pieces: a round that counted only a tag says nothing about them."""
    w = world
    w.set("count_check", "0")
    n = 80 if found else 82
    a, b = _loc(w, f"LM-{n}"), _loc(w, f"LM-{n + 1}")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    _count(w, a, 5)                                                  # 5 were carried away before the count
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=5)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y), _in_batch(w, a)) == (0, 1, 0)
    tag = w.tags(1)[0]
    w.received_stock("Y200", 4, to=a, tag_code=tag)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, tag_code=tag, qty=4)
    r = w.do("finish_location", count_id=cid, location_id=a)
    assert (r["status"], _checks(w, a, w.y), _in_batch(w, a)) == ("incomplete", 1, 0)
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT count_id FROM {S}.count_location WHERE id = %(i)s",
                       {"i": r["recount_count_location_id"]})
    w.do("count_scan", count_id=cid, location_id=a, tag_code=tag, qty=4)
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=found, mode="set" if found else "not_found")
    w.do("finish_location", count_id=cid, location_id=a)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == (found, 0)
    assert _in_batch(w, a) == (2 if found else 1)                    # -5 and +5 together, or -5 confirmed


def test_an_issued_tag_returned_elsewhere_takes_its_waiting_difference_along(world):
    """The whole tag was issued before the recount; put back on another place it still has not been counted again."""
    w = world
    a, d, tag, tid = _waiting_tag(w, 70)
    with w.db.connect() as c:
        left = c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE location_id = %(t)s", {"t": tid})
    with w.db.begin() as c:
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.issue_reason WHERE code = 'LMRET'"):
            insert(c, "issue_reason", dict(code="LMRET", name="Test"), returning=False)
    w.do("issue_stock", w.boss_ctx, warehouse_id=w.wh, reason="LMRET",
         issue_lines=[{"location_id": tid, "item_id": w.y, "qty": left}])
    w.do("tag_return", tag_code=tag, to_location_id=d, qty=left)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (1, 0)
    _count_tag(w, d, tag, 7)
    assert (_checks(w, d, w.y), _in_batch(w, tid)) == (0, 2)


@pytest.mark.parametrize("first", ["finish_location", "tag_move"])
def test_a_late_tag_move_while_its_place_is_being_finished(world, monkeypatch, first):
    """The two steps overlap: whichever is first, the difference of the tag does not go to the ERP uncounted."""
    w = world
    w.set("count_check", "0")
    n = 74 if first == "finish_location" else 76
    a, d = _loc(w, f"LM-{n}"), _loc(w, f"LM-{n + 1}")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 10, to=a, tag_code=tag)
    scanned = _now(w)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, tag_code=tag, qty=0)
    steps = {"finish_location": lambda: w.do("finish_location", count_id=cid, location_id=a),
             "tag_move": lambda: run(w.db, _late(w, scanned), "tag_move", tag_code=tag, to_location_id=d)}
    real, written, out = counting.late_moves, threading.Event(), {}

    def slow(c, ctx, moved):                                         # the first step stays before its commit
        real(c, ctx, moved)
        if threading.current_thread().name == first and not written.is_set():
            written.set()
            time.sleep(1)
    monkeypatch.setattr(counting, "late_moves", slow)

    def go(name):
        try:
            out[name] = steps[name]()
        except Exception as e:  # noqa: BLE001 — shown by the assert below
            out[name] = e
    threads = [threading.Thread(target=go, name=x, args=(x,)) for x in (first, *(set(steps) - {first}))]
    threads[0].start()
    assert written.wait(10)
    threads[1].start()
    for t in threads:
        t.join(30)
    assert all(isinstance(x, dict) for x in out.values()) and len(out) == 2, out
    with w.db.connect() as c:
        tid = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(t)s", {"t": tag})
        assert c.scalar(f"SELECT parent_id FROM {S}.location WHERE id = %(t)s", {"t": tid}) == d
    assert _in_batch(w, tid) == 0, out
    _count_tag(w, d, tag, 10)
    assert (_checks(w, d, w.y), float(w.stock(tid, w.y)[0])) == (0, 10)


def test_a_move_after_the_count_asks_for_nothing(world):
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, "LM-03"), _loc(w, "LM-04")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    _count(w, a, 10)
    run(w.db, _late(w, _now(w)), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert _checks(w, a, w.y) == 0


def test_count_then_move_from_one_queue_keeps_the_count(world):
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, "LM-05"), _loc(w, "LM-06")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    counted, moved = _now(w), _now(w)
    run(w.db, _late(w, counted), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=10)
    run(w.db, _late(w, moved), "putaway", stock_id=st, to_location_id=b, qty=3)
    done = w.do("finish_location", count_id=cid, location_id=a)
    assert (done["status"], done["changes"], float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == ("done", [], 7, 0)


def test_a_late_pick_after_a_count_asks_for_a_new_count(world):
    w = world
    w.set("count_check", "0")
    a = _loc(w, "LM-20")
    w.received_stock("X100", 10, to=a)
    order = _order(w, [("1", "X100", 3)])
    w.do("allocate", order_id=order)
    w.do("release", order_id=order)
    with w.db.connect() as c:
        task = c.one(f"SELECT a.task_id, s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                     f"JOIN {S}.outbound_line l ON l.id = a.outbound_line_id WHERE l.order_id = %(o)s", {"o": order})
    assert task.location_id == a
    parcel = w.do("open_parcel", order_id=order, sscc=f"3589999900000{order:05d}")["parcel_id"]
    scanned = _now(w)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.x, qty=7)
    w.do("finish_location", count_id=cid, location_id=a)
    run(w.db, _late(w, scanned), "pick", task_id=task.task_id, location_id=a, qty=3, parcel_id=parcel)
    assert (_checks(w, a, w.x), _in_batch(w, a)) == (1, 0)
    w.do("putaway", stock_id=_stock_id(w, a, w.x), to_location_id=w.dock, qty=w.stock(a, w.x)[0])


def test_a_late_move_after_an_unfinished_count_asks_for_a_new_count(world):
    """The other item of the place was skipped for now: the difference of the counted one was written all the same."""
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, "LM-U1"), _loc(w, "LM-U2")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    w.received_stock("X100", 2, to=a)
    scanned = _now(w)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
    assert w.do("finish_location", count_id=cid, location_id=a, partial=True)["status"] == "incomplete"
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_late_move_takes_back_the_check_count(world):
    """Counted and checked without the 3 pieces carried away before: neither number holds after the late step."""
    w = world
    w.set("count_check", "1")
    try:
        a, b = _loc(w, "LM-U3"), _loc(w, "LM-U4")
        st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
        scanned = _now(w)
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
        w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
        w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7, mode="check")
        run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
        with w.db.connect() as c:
            e = c.one(f"SELECT e.needs_recount, e.check_qty, e.check_by FROM {S}.count_entry e JOIN {S}.count_location cl "
                      "ON cl.id = e.count_location_id WHERE cl.count_id = %(c)s", {"c": cid})
        assert (bool(e.needs_recount), e.check_qty, e.check_by) == (True, None, None)
        w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7, mode="recount")
        assert w.do("finish_location", count_id=cid, location_id=a)["changes"] == []
    finally:
        w.set("count_check", "0")


def test_a_late_check_count_after_goods_were_put_down(world, monkeypatch):
    """Goods not on a receipt are no stock movement: only their time tells that the checker did not see them."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    w.set("count_check", "1")
    try:
        a = _loc(w, "LM-U5")
        w.received_stock("Y200", 10, to=a)
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
        w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
        looked = _now(w)
        w.do("receive_unexpected", Ctx(user_id=w.boss), item_id=w.y, qty=5, location_id=a)
        assert run(w.db, _late(w, looked), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7,
                   mode="check")["needs_recount"]
    finally:
        w.set("count_check", "0")


def test_a_late_move_before_the_place_is_finished_counts_the_item_again(world):
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, "LM-21"), _loc(w, "LM-22")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
    run(w.db, _late(w, scanned), "putaway", stock_id=st, to_location_id=b, qty=3)
    w.do("count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7, mode="recount")
    done = w.do("finish_location", count_id=cid, location_id=a)
    assert (done["status"], done["changes"], float(w.stock(a, w.y)[0])) == ("done", [], 7)


@pytest.mark.parametrize("check, qty", [("0", "10"), ("1", "7")])
def test_a_late_count_sent_after_a_new_login_is_counted_again(world, monkeypatch, check, qty):
    """The time of the scan is before the new session: the move written between them must still be seen."""
    w = world
    w.set("count_check", check)
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b = _loc(w, f"LM-23{check}"), _loc(w, f"LM-24{check}")
    w.received_stock("Y200", 10, to=a)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    scanned = _now(w)
    w.do("putaway", stock_id=_stock_id(w, a, w.y), to_location_id=b, qty=3)
    client, h = _client(w)                                           # the same person logs in again on the same device
    r = client.post("/v1/commands/count_scan", headers=h, json={
        "step_id": str(uuid.uuid4()), "client_time": scanned.isoformat(), "count_id": cid, "location_id": a,
        "item_id": w.y, "qty": qty})
    assert r.status_code == 200, r.text
    assert r.json()["needs_recount"] is True


def test_a_late_first_count_does_not_overwrite_a_colleague(world):
    w = world
    a = _loc(w, "LM-25")
    w.received_stock("Y200", 5, to=a)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    scanned = _now(w)
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.y, qty=8)
    with pytest.raises(DomainError) as e:
        run(w.db, _late(w, scanned), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=5)
    assert (e.value.code, float(e.value.data["qty_counted"])) == ("count_conflict", 8)


def test_own_move_then_count_from_one_queue_keeps_the_count(world, monkeypatch):
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b = _loc(w, "LM-26"), _loc(w, "LM-27")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    moved, counted = _now(w), _now(w)
    run(w.db, _late(w, moved), "putaway", stock_id=st, to_location_id=b, qty=3)
    r = run(w.db, _late(w, counted), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
    assert r["needs_recount"] is False


@pytest.mark.parametrize("command", ["tag_move", "count_scan"])
def test_a_late_step_leaves_a_tag_carried_on_where_it_is(world, monkeypatch, command):
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    n = 30 if command == "tag_move" else 33
    a, b, d = (_loc(w, f"LM-{n + i}") for i in range(3))
    tag = w.tags(1)[0]
    w.received_stock("Y200", 5, to=a, tag_code=tag)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[b])["count_id"]
    scanned = _now(w)
    w.do("tag_move", tag_code=tag, to_location_id=d)                 # a colleague carries it on to d
    if command == "tag_move":
        r = run(w.db, _late(w, scanned), "tag_move", tag_code=tag, to_location_id=b)
        assert (r["moved"], r["superseded"]) == (False, True)
    else:
        r = run(w.db, _late(w, scanned), "count_scan", count_id=cid, location_id=b, tag_code=tag, qty=5)
        assert r["tag_elsewhere"] is True
    with w.db.connect() as c:
        assert c.scalar(f"SELECT parent_id FROM {S}.location WHERE code = %(t)s", {"t": tag}) == d


def test_a_late_step_does_not_carry_away_a_tag_brought_back(world):
    """Taken from a to b without the network, a colleague brings it back to a: for the system it never left a."""
    w = world
    a, b = _loc(w, "LM-36"), _loc(w, "LM-37")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 5, to=a, tag_code=tag)
    scanned = _now(w)
    assert w.do("tag_move", w.boss_ctx, tag_code=tag, to_location_id=a)["moved"] is False
    r = run(w.db, _late(w, scanned), "tag_move", tag_code=tag, to_location_id=b)
    assert (r["moved"], r["superseded"]) == (False, True)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT parent_id FROM {S}.location WHERE code = %(t)s", {"t": tag}) == a
    assert run(w.db, _late(w, _now(w)), "tag_move", tag_code=tag, to_location_id=b)["moved"]   # a later one does


def test_a_refused_step_sent_twice_at_once_is_refused_twice(world):
    """The answer was lost and the device sends the step again while the first one still runs: no server error."""
    w = world
    out = []
    for i in range(8):
        a, tag, step, start = _loc(w, f"LM-R{i}"), w.tags(1)[0], uuid.uuid4(), threading.Barrier(3)
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]

        def send():
            start.wait()
            try:
                w.step("count_scan", step, count_id=cid, location_id=a, tag_code=tag, qty=1)
                out.append("written")
            except DomainError:
                out.append("refused")
            except Exception as e:  # noqa: BLE001 — what the test looks for
                out.append(repr(e)[:200])

        threads = [threading.Thread(target=send) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert set(out) <= {"written", "refused"} and len(set(out)) == 1, out


def test_two_late_moves_of_a_tag_from_one_queue_both_count(world):
    w = world
    a, b, d = _loc(w, "LM-07"), _loc(w, "LM-08"), _loc(w, "LM-09")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 5, to=a, tag_code=tag)
    first, second = _now(w), _now(w)
    assert run(w.db, _late(w, first), "tag_move", tag_code=tag, to_location_id=b)["moved"]
    assert run(w.db, _late(w, second), "tag_move", tag_code=tag, to_location_id=d)["moved"]


@pytest.mark.parametrize("taken", [False, True])
def test_an_abandoned_run_returns_to_its_picker_unless_taken(world, taken):
    w = world
    n = int(taken)
    sku, dock = f"LMR{n}", f"LM-T{n}"
    item, shelf = _item(w, sku), _shelf(w, f"LM-1{n}", 9100 + n)
    _shelf(w, dock, 9110 + n, kind="shipping")
    w.received_stock(sku, 10, to=shelf)
    cart = _cart(w, f"VZ-LM{n}")
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Batch", "pick": "batch", "sort_at": dock}])
    orders = [_order(w, [("1", sku, 2)]), _order(w, [("1", sku, 3)])]
    (rid,) = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=orders, release=True)["runs"]
    w.do("assign_run", w.boss_ctx, run_id=rid, user_id=w.worker)
    w.do("start_run", run_id=rid, cart_code=f"VZ-LM{n}")
    scanned = _now(w)
    w.do("wave_tick", w.boss_ctx, warehouse_id=w.wh, now=scanned + timedelta(minutes=600))
    assert _row(w, "pick_run", rid).status == "open"
    if taken:
        w.do("assign_run", w.boss_ctx, run_id=rid, user_id=w.boss)
        with pytest.raises(DomainError):
            run(w.db, _late(w, scanned), "collect_stop", run_id=rid, item_id=item, qty=5, location_id=shelf)
        return
    run(w.db, _late(w, scanned), "collect_stop", run_id=rid, item_id=item, qty=5, location_id=shelf)
    assert float(w.stock(cart, item)[0]) == 5
    assert _row(w, "pick_run", rid).assigned_to == w.worker
