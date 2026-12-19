"""Inbox from ERP (stowmesh/inbox.py): idempotent intake, versions, cancel, confirmations, master data, order.ack."""
import json
from datetime import datetime, timezone

import pytest

from stowmesh.core import Ctx, DomainError
from stowmesh.domain import _insert
from stowmesh.inbox import accept, process_pending

S = "stowmesh"


@pytest.fixture(scope="module")
def erp(world):
    w = world
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="erp-in", display_name="ERP"))
        _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
        other = _insert(c, "erp_system", dict(code="ERP2", adapter="test", owner_id=owner))
    ctx = Ctx(user_id=u, device_id=w.device)

    def send(kind, action, doc, version, payload, erp_system_id=w.erp):
        return accept(w.db, ctx, erp_system_id=erp_system_id, doc_kind=kind, action=action, erp_doc_id=doc,
                      erp_version=version, payload=payload)
    send.ctx, send.other = ctx, other
    return send


def outbox(w, kind, agg):
    with w.db.connect() as c:
        rows = c.all(f"SELECT message_type, seq, payload FROM {S}.outbox_message WHERE aggregate_kind = %(k)s "
                     "AND aggregate_id = %(a)s ORDER BY seq", {"k": kind, "a": agg})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rows]


def test_item_upsert_versions(world, erp):
    w = world
    r = erp("item", "upsert", "z300", 1, {"sku": "Z-300", "name": "Zámok Z", "barcodes": ["8580000000300"]})
    assert r["status"] == "applied" and r["result"]["created"] is True
    item = r["result"]["item_id"]
    again = erp("item", "upsert", "z300", 1, {"sku": "Z-300", "name": "Zámok Z", "barcodes": ["8580000000300"]})
    assert again["replayed"] is True and again["result"]["item_id"] == item
    with pytest.raises(DomainError) as e:
        erp("item", "upsert", "z300", 1, {"sku": "Z-300", "name": "Iný názov"})
    assert e.value.code == "message_conflict"

    r = erp("item", "upsert", "Z300", 3, {"sku": "Z-300", "name": "Zámok Z2", "barcodes": ["8580000000301"],
                                         "weight_kg": "0.250"})
    assert r["status"] == "applied" and r["result"] == {"item_id": item, "created": False}
    assert erp("item", "upsert", "Z300", 2, {"sku": "Z-300", "name": "stará"})["status"] == "superseded"
    with w.db.connect() as c:
        it = c.one(f"SELECT name, weight_kg FROM {S}.item WHERE id = %(i)s", {"i": item})
        bc = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item})
    assert (it.name, str(it.weight_kg), bc) == ("Zámok Z2", "0.250", ["8580000000301"])


def test_add_item_barcodes(world, erp):
    """An ERP that sends barcodes separately: the code is added, the others stay; a retry duplicates nothing."""
    w = world
    r = w.do("add_item_barcodes", ctx=erp.ctx, erp_system_id=w.erp, erp_code=" z300 ", barcodes=["8580000000302"])
    assert r["added"] == ["8580000000302"]
    assert w.do("add_item_barcodes", ctx=erp.ctx, erp_system_id=w.erp, erp_code="Z300",
                barcodes=["8580000000302", "8580000000301"])["added"] == []
    with w.db.connect() as c:
        assert c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode",
                        {"i": r["item_id"]}) == ["8580000000301", "8580000000302"]
    for code, barcodes, err in (("NIC", ["8580000000303"], "not_found"), ("Z300", ["123"], "bad_payload"),
                                ("Z300", [], "bad_payload")):
        with pytest.raises(DomainError) as e:
            w.do("add_item_barcodes", ctx=erp.ctx, erp_system_id=w.erp, erp_code=code, barcodes=barcodes)
        assert e.value.code == err


def test_outbound_lifecycle(world, erp):
    w = world
    lines = [{"erp_line_id": "1", "item_code": "X100", "qty": "2"}, {"erp_line_id": "2", "item_code": "NIC", "qty": 1}]
    r = erp("outbound_order", "upsert", "OBJ-IN-1", 1, {"warehouse_code": "W1", "erp_doc_no": "OBJ-IN-1",
                                                      "lines": lines, "priority": 70})
    assert r["status"] == "applied", r
    oid = r["result"]["order_id"]
    assert [(x["erp_line_id"], x["status"]) for x in r["result"]["lines"]] == [("1", "open"), ("2", "error")]
    (ack,) = outbox(w, "outbound_order", oid)
    assert ack[0] == "order.ack" and ack[1]["erp_version"] == 1 and ack[1]["lines"][1]["error_text"]

    r = erp("outbound_order", "upsert", "OBJ-IN-1", 2, {"warehouse_code": "W1", "erp_doc_no": "OBJ-IN-1",
                                                      "lines": [["1", "X100", "5"]]})
    assert r["status"] == "applied" and r["result"]["changed"] == 1
    r = erp("outbound_order", "cancel", "OBJ-IN-1", 3, {"reason": "zákazník zrušil"})
    assert r["status"] == "applied" and r["result"]["status"] == "cancelled"
    assert [t for t, _ in outbox(w, "outbound_order", oid)] == ["order.ack", "order.ack", "order.cancel.result"]
    late = erp("outbound_order", "upsert", "OBJ-IN-1", 2, {"warehouse_code": "W1", "erp_doc_no": "OBJ-IN-1",
                                                         "lines": [["1", "X100", "5"]]})
    assert late["replayed"] is True


def _head_of(w, oid):
    with w.db.connect() as c:
        h = c.one(f"SELECT channel, carrier_code, due_at, attrs, customer_ref, ship_to FROM {S}.outbound_order "
                  "WHERE id = %(o)s", {"o": oid})
    js = (lambda v: None if v is None else json.loads(v) if isinstance(v, str) else v)
    due = h.due_at if h.due_at is None or h.due_at.tzinfo else h.due_at.replace(tzinfo=timezone.utc)
    return h.channel, h.carrier_code, due, js(h.attrs), h.customer_ref, js(h.ship_to)


def test_outbound_head_fields_via_inbox(world, erp):
    """W7: channel, carrier, ship date and attrs come with the document message; a new version changes them, an unsent
    field stays, an empty string clears it; a ship date without time zone and non-object attrs are rejected."""
    w = world
    base = {"warehouse_code": "W1", "erp_doc_no": "OBJ-W7", "lines": [["1", "X100", "1"]]}
    r = erp("outbound_order", "upsert", "OBJ-W7", 1, {
        **base, "channel": "eshop", "carrier_code": "DPD", "due_at": "2026-12-05T15:00:00+01:00",
        "attrs": {"route": "R3", "gift": True}, "customer_ref": "C-77", "ship_to": {"zip": "01001"}})
    assert r["status"] == "applied", r
    oid = r["result"]["order_id"]
    assert _head_of(w, oid) == ("eshop", "DPD", datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc),
                                {"gift": True, "route": "R3"}, "C-77", {"zip": "01001"})

    r = erp("outbound_order", "upsert", "OBJ-W7", 2, {
        **base, "channel": "", "carrier_code": "GLS", "due_at": "2026-12-06T09:30:00+00:00", "attrs": {"route": "R1"}})
    assert r["status"] == "applied", r
    assert _head_of(w, oid) == (None, "GLS", datetime(2026, 12, 6, 9, 30, tzinfo=timezone.utc), {"route": "R1"},
                                "C-77", {"zip": "01001"})
    r = erp("outbound_order", "upsert", "OBJ-W7", 3, base)          # without header fields: nothing changes
    assert r["status"] == "applied" and _head_of(w, oid)[1:4] == ("GLS", datetime(2026, 12, 6, 9, 30,
                                                                                 tzinfo=timezone.utc), {"route": "R1"})

    bads = ({"due_at": "2026-12-06T09:30:00"}, {"due_at": "zajtra"}, {"attrs": ["R1"]}, {"carrier_code": "X" * 21})
    for i, bad in enumerate(bads):
        r = erp("outbound_order", "upsert", f"OBJ-W7-BAD{i}", 1, {**base, "erp_doc_no": f"OBJ-W7-BAD{i}", **bad})
        assert (r["status"], r["result"]["error"]) == ("rejected", "bad_payload"), bad
        r = erp("outbound_order", "upsert", "OBJ-W7", 4 + i, {**base, **bad})
        assert (r["status"], r["result"]["error"]) == ("rejected", "bad_payload"), bad
    assert _head_of(w, oid)[1] == "GLS"


def test_outbound_notes_via_inbox(world, erp):
    """P1.2, P1.4: order and line notes (line as an object with note) come with the document message; a version without
    line notes keeps them, a version with a note of a different line moves it."""
    w = world

    def notes(oid):
        with w.db.connect() as c:
            head = c.scalar(f"SELECT note FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid})
            return head, {r.erp_line_id: r.note for r in c.all(
                f"SELECT erp_line_id, note FROM {S}.outbound_line WHERE order_id = %(o)s", {"o": oid})}

    lines = [{"erp_line_id": "1", "item_code": "X100", "qty": "1", "note": "originál"},
             {"erp_line_id": "2", "item_code": "X100", "qty": "1"}]
    base = {"warehouse_code": "W1", "erp_doc_no": "OBJ-P14"}
    r = erp("outbound_order", "upsert", "OBJ-P14", 1, {**base, "lines": lines, "note": "volať pred dodaním"})
    assert r["status"] == "applied", r
    oid = r["result"]["order_id"]
    assert notes(oid) == ("volať pred dodaním", {"1": "originál", "2": None})
    r = erp("outbound_order", "upsert", "OBJ-P14", 2, {**base, "lines": [["1", "X100", "1"], ["2", "X100", "1"]]})
    assert r["status"] == "applied" and notes(oid) == ("volať pred dodaním", {"1": "originál", "2": None})
    lines = [{**lines[0], "note": None}, {**lines[1], "note": "zvlášť"}]
    r = erp("outbound_order", "upsert", "OBJ-P14", 3, {**base, "lines": lines, "note": ""})
    assert r["status"] == "applied" and notes(oid) == (None, {"1": None, "2": "zvlášť"})


def test_inbound_and_receipt_part_ack(world, erp):
    w = world
    r = erp("inbound_order", "upsert", "PRI-IN-1", 1, {"warehouse_id": w.wh, "erp_doc_no": "PRI-IN-1",
                                                     "lines": [["10", "X100", "4"]]})
    assert r["status"] == "applied"
    oid, line = r["result"]["order_id"], r["result"]["lines"][0]["line_id"]
    assert [t for t, _ in outbox(w, "inbound_order", oid)] == ["order.ack"]
    r = erp("inbound_order", "upsert", "PRI-IN-1", 2, {"warehouse_id": w.wh, "erp_doc_no": "PRI-IN-1",
                                                     "lines": [["10", "X100", "5"]]})
    assert (r["status"], r["result"]["error"]) == ("rejected", "unsupported")
    assert erp("inbound_order", "cancel", "PRI-IN-1", 3, {})["result"]["error"] == "unsupported"

    w.do("receive", inbound_line_id=line, qty=4, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=oid)["part_id"]
    wrong = erp("receipt_part", "ack", str(part), 1, {}, erp_system_id=erp.other)     # foreign ERP system
    assert (wrong["status"], wrong["result"]["error"]) == ("rejected", "not_found")
    assert erp("receipt_part", "ack", str(part), 1, {})["status"] == "applied"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.receipt_part WHERE id = %(p)s", {"p": part}) == "confirmed"


def test_bad_messages(world, erp):
    r = erp("outbound_order", "upsert", "OBJ-BAD", 1, {"warehouse_code": "W1", "erp_doc_no": "OBJ-BAD"})
    assert (r["status"], r["result"]["error"]) == ("rejected", "bad_payload")
    r = erp("outbound_order", "upsert", "OBJ-BAD2", 1, {"warehouse_code": "NIKDE", "erp_doc_no": "X", "lines": []})
    assert r["result"]["error"] == "not_found"
    assert erp("outbound_order", "cancel", "NEEXISTUJE", 1, {})["result"]["tombstone"] is True   # K19
    assert erp("receipt_part", "nack", "abc", 1, {})["result"]["error"] == "bad_payload"
    for kind, action in (("item", "cancel"), ("nieco", "upsert")):
        with pytest.raises(DomainError) as e:
            erp(kind, action, "1", 1, {})
        assert e.value.code == "bad_kind"


def test_process_pending_after_crash(world, erp):
    w = world
    with w.db.begin() as c:                               # message stored, processing did not finish
        _insert(c, "inbox_message", dict(erp_system_id=w.erp, doc_kind="item", action="upsert", erp_doc_id="Q1",
                                         erp_version=1, payload=json.dumps({"sku": "Q-1", "name": "Q"})),
                returning=False)
    (r,) = process_pending(w.db, erp.ctx)
    assert r["status"] == "applied" and r["result"]["created"] is True
    assert process_pending(w.db, erp.ctx) == []
    assert erp("item", "upsert", "Q1", 1, {"sku": "Q-1", "name": "Q"})["replayed"] is True
