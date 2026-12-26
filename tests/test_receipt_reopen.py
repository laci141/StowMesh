"""Review v20 A13, A14: a receipt closed by mistake is opened again while the ERP has not taken it; a part of an open
receipt goes to the ERP by itself after receipt_part_min."""
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh.core import S, DomainError
from stowmesh.outbox import ack, fetch, requeue


def _receipt(w, qty=10):
    doc = w.next_doc("RO")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", qty)])
    return o["order_id"], o["lines"][0]["line_id"]


def _messages(w, oid):
    with w.db.connect() as c:
        return [(r.message_type, r.status) for r in c.all(
            f"SELECT message_type, status FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
            "AND aggregate_id = %(o)s ORDER BY seq", {"o": oid})]


def test_a_receipt_closed_by_mistake_is_received_on(world):
    w = world
    oid, line = _receipt(w)
    w.do("receive", inbound_line_id=line, qty=4, location_id=w.a1)
    with pytest.raises(DomainError) as e:
        w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason="omyl")
    assert e.value.code == "bad_state"                               # not closed yet
    w.do("close_receipt", order_id=oid, confirm_discrepancies=True)
    with pytest.raises(DomainError) as e:
        w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason=" ")
    assert e.value.code == "reason_required"
    assert w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason="omyl")["status"] == "receiving"
    assert _messages(w, oid) == [("receipt.progress", "pending"), ("receipt.closed", "resolved")]
    w.do("receive", inbound_line_id=line, qty=6, location_id=w.a1)
    w.do("close_receipt", order_id=oid)                              # nothing differs any more
    assert _messages(w, oid) == [("receipt.progress", "pending"), ("receipt.closed", "resolved"),
                                 ("receipt.progress", "pending"), ("receipt.closed", "pending")]
    got = {}
    while True:                                                      # the ERP gets both parts and one closing with 10
        msgs = [m for m in fetch(w.db, w.erp, limit=500)["messages"]]
        if not msgs:
            break
        for m in msgs:
            if m["aggregate_kind"] == "inbound_order" and m["aggregate_id"] == oid:
                got.setdefault(m["message_type"], []).append(m["payload"]["lines"][0])
        ack(w.db, w.erp, msgs)
    assert [float(x["qty"]) for x in got["receipt.progress"]] == [4, 6]
    assert [float(x["received"]) for x in got["receipt.closed"]] == [10]
    with pytest.raises(DomainError) as e:
        w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason="omyl")
    assert e.value.code == "bad_state" and "ERP already took" in str(e.value)


def test_a_message_just_handed_out_stops_the_reopening(world):
    w = world
    oid, line = _receipt(w, 1)
    w.do("close_receipt_part", order_id=oid)
    w.do("receive", inbound_line_id=line, qty=1, location_id=w.a1)
    w.do("correct_receipt", stock_id=_stock(w, line), qty=1, reason="preklep")
    w.do("receive", inbound_line_id=line, qty=1, location_id=w.a1)
    w.do("close_receipt", order_id=oid)
    while any(s == "pending" for _, s in _messages(w, oid)):
        msgs = fetch(w.db, w.erp, limit=500)["messages"]
        ack(w.db, w.erp, [m for m in msgs if m["message_type"] != "receipt.closed"])
    assert _messages(w, oid)[-1] == ("receipt.closed", "sent")
    with pytest.raises(DomainError) as e:
        w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason="omyl")
    assert e.value.code == "bad_state"


def test_a_message_given_out_and_waiting_again_stops_the_reopening(world):
    """The adapter got the message and never confirmed it; the office returned it to the queue: the ERP may have booked it."""
    w = world
    oid, line = _receipt(w, 1)
    w.do("receive", inbound_line_id=line, qty=1, location_id=w.a1)
    w.do("close_receipt", order_id=oid)
    while _messages(w, oid)[-1][1] == "pending":
        ack(w.db, w.erp, [m for m in fetch(w.db, w.erp, limit=500)["messages"] if m["message_type"] != "receipt.closed"])
    with w.db.begin() as c:
        mid = c.scalar(f"SELECT MAX(id) FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' AND aggregate_id = %(o)s",
                       {"o": oid})
        c.execute(f"UPDATE {S}.outbox_message SET status = 'dead' WHERE id = %(i)s", {"i": mid})     # MAX_ATTEMPTS later
    requeue(w.db, w.erp, mid)
    assert _messages(w, oid)[-1] == ("receipt.closed", "pending")
    with pytest.raises(DomainError) as e:
        w.do("reopen_receipt", ctx=w.boss_ctx, order_id=oid, reason="omyl")
    assert e.value.code == "bad_state" and "ERP already took" in str(e.value)


def _stock(w, line):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MAX(s.id) FROM {S}.stock s JOIN {S}.lot l ON l.id = s.lot_id "
                        "WHERE l.inbound_line_id = %(i)s AND s.qty > 0", {"i": line})


def _parts(w, oid):
    with w.db.connect() as c:
        return c.column(f"SELECT status FROM {S}.receipt_part WHERE order_id = %(o)s ORDER BY part_no", {"o": oid})


def test_a_part_goes_to_the_erp_after_the_interval(world):
    w = world

    def tick(**later):
        return w.do("wave_tick", w.boss_ctx, warehouse_id=w.wh, now=datetime.now(timezone.utc) + timedelta(**later))

    oid, line = _receipt(w)
    w.do("receive", inbound_line_id=line, qty=4, location_id=w.a1)
    tick(minutes=59)
    assert _parts(w, oid) == ["open"]
    w.set("receipt_part_min", "0")
    tick(days=3)
    assert _parts(w, oid) == ["open"]                                # only by hand
    w.set("receipt_part_min", "60")
    assert tick(minutes=61)["receipt_parts"] and _parts(w, oid) == ["queued"]
    w.do("receive", inbound_line_id=line, qty=1, location_id=w.a1)
    w.do("correct_receipt", stock_id=_stock(w, line), qty=1, reason="preklep")
    tick(hours=5)
    assert _parts(w, oid) == ["queued", "open"]                      # everything taken back: nothing to send
