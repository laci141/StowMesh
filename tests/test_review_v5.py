"""K findings (docs/decisions.md) — the test PASSES WHILE THE BUG EXISTS; after the fix it flips to a regression test
(the assert describes today's wrong behaviour, a comment "bug: correct …" says what should hold).

K1 (high, FIXED — regression test): a quantity with more than 3 decimal places passed — the DB rounded it differently
    in each column (source stock 1 − 0.0005 = 1.000, target + 0.001, movement 0.001). Now core.quantity → bad_qty
    (domain, inbox) and 422 in the API.
K3 (high, FIXED — regression test): a crash between the command commit and writing the ERP message result — a repeated
    delivery of the order found the document and sent a change with the same step ID (step_conflict, no order.ack).
    Now the same create_* is repeated (run returns the stored result) and order.ack goes out.
K2 (high, FIXED — regression test): a message with bad data (duplicate erp_line_id, nonexistent warehouse, priority
    out of range, long SKU) ended with an exception and blocked process_pending. Now rejected bad_payload, an unknown
    error is failed with a counter, process_pending continues; uniqueness is retried at most once.
K4, K20, K21, K22 (state reconciliation with ERP, Z34 — DROPPED with reconciliation): acked_through point on
    out-of-order confirmation, warehouse in messages, rejected reconciliation stuck in sent, stock "awaiting recount".
    Decision: no automatic correction documents to ERP; stock is compared with ERP by a tool outside the WMS. The
    regression test verifies that reconciliation (commands, tables, inbox, acked_through) is not in the WMS.
K6 (high, FIXED — regression test): resend_receipt_part on a part still in the queue (queued) added another
    receipt.progress message — ERP got the receipt several times. Now only from rejected and only office/supervisor, and
    each send has its own number and key receipt_part:<id>:<send_no>:<random>.
K18 (medium, FIXED — regression test): receipt.closed (aggregate inbound_order) overtook the last receipt.progress
    (aggregate receipt_part). Now part messages are under the receipt document; a rejected part (inbox nack or outbox
    nack without retry) has a rejected message that holds back receipt.closed, and resend sends the same message again.
K5 (high, FIXED — regression test): a message rejected by nack without retry let further document messages through
    (shipment.confirmed without pick.confirmed). Now they are held until the office does requeue or resolve (O2).
K7 (high, FIXED — regression test): upsert_item (new item from ERP) did not remap lines of open documents
    in error state. Now it assigns them (open) and ERP gets order.ack.
K25 (low, delivery race FIXED — regression test): the same delivery at once gave 2–3× order.ack; concurrent v1 and v2
    of a new order ended duplicate_doc. Now _finish locks the message and the losing version is applied as a change.
    Rest of K25 (FIXED): the ERP reply to a part carries the send number (older = superseded), ack/nack require
    a lease token (test_outbox::test_K25_lease_token), messages have an envelope and carry no internal item_id.
K8 (high, FIXED — regression test): cross scan (goods allocated to another order) — process_replan cancelled the whole
    foreign allocation and recorded it as undelivered. Now the allocations swap only the needed quantity.
K9 (high, FIXED — regression test): an order got stuck in picking when the replan request became
    moot. Now process_replan always advances the order and the checker reports an order with nothing open.
K15 (medium, FIXED — regression test): a second "Not found" on L1 was applied to the new allocation on L2.
    Now not_at_location.
K14 (medium, FIXED — regression test): a count shortage write-off (count_shortage) was lost when, between reading
    allocations and the lock, order B allocated the same stock. Now a pending write-off is not free for allocation
    and a change of the allocation set after the locks = Retry.
K19 (medium, FIXED — regression test): a cancel before the document got rejected not_found and document v1 then passed.
K16 (medium, FIXED — regression test): picking from quarantine — a scan of a location outside storage/pick was accepted
    as picking. Now not_pickable.
K10 + K17 (medium, FIXED — regression test): a cancel during a tag swap left an open allocation on the cancelled
    order; on PG the swap waited for the lock of a foreign order (FOR UPDATE vs. KEY SHARE of the FK check). Now
    core.lock_open (after the locks verify the set, otherwise Retry) and FOR NO KEY UPDATE on PG.
K26 (low, FIXED — regression test): repeating a rejected step with the same ID wrote the signals again
    and returned replan_ids: []; SQL Server 3960 was not retried. Also unpick locks stock with one lock by id,
    putaway with a tag and tag swap give Retry, the checker has 12_replan_closed_allocation and 13_task_line_item
    (test_db_guards). The session token (api_token) has a foreign key to the session with its device and user.
K12 (medium, FIXED — regression test): the ERP2 adapter token read an ERP1 order with customer name and address,
    warehouse reads, inbox/process of all ERPs and process_replan. Now auth.staff (warehouse reads without an adapter
    token), auth.erp_scope and 404 on documents of a foreign ERP, inbox/process only of its own ERP.
K13 (medium, FIXED — regression test): a PIN could be guessed across logins from one device, and 429 and timing
    revealed whether a login exists. Now pin_throttle per login (even nonexistent) and device, dummy PBKDF2,
    PIN at least 6 characters.
K11 (medium, FIXED — regression test): the same step ID from another device returned a foreign result and a worker
    could pre-occupy the step of a future ERP message. Now client_command (step_scope, client_step_id): device
    scope, inbox steps in scope 0.
K23 (low, FIXED — regression test): /v1/work/count without a role check, and logins in /v1/movements for everyone.
K24 (low, FIXED — regression test): CHECK/length/range → 500, lists without a limit, log "NoneType: None",
    PIN did not revoke sessions, print_tags with device_id from the body, /v1/parcels/² → 500.
"""
import uuid
from decimal import Decimal

import pytest

import stowmesh.outbound as outbound_mod
from stowmesh import inbox, outbox
from stowmesh.core import Ctx, DomainError
from stowmesh.ddl import install
from stowmesh.domain import COMMANDS, _insert
from stowmesh.invariants import check
from tests.conftest import World
from tests.dbs import fresh_db

S = "stowmesh"


# ------------------------------------------------------------------ helpers

@pytest.fixture
def own(world, request):
    """Own database for a test whose bug would break the shared state (checker, inbox)."""
    name = "sm_review_v5_" + request.node.originalname.split("_")[1].lower()
    db = fresh_db(world.dialect, db=name)
    install(db)
    w = World(db)
    w.dialect = world.dialect
    yield w
    db.close()


def _q(w, sql, **p):
    with w.db.connect() as c:
        return c.all(sql, p)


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


def _order(w, lines, release=True):
    doc = w.next_doc("V5O")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines)
    w.do("allocate", order_id=o["order_id"])
    pid = None
    if release:
        w.do("release", order_id=o["order_id"])
        pid = w.do("open_parcel", order_id=o["order_id"], sscc=f"66{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    return o["order_id"], [ln["line_id"] for ln in o["lines"]], pid


def _task(w, line_id):
    return _q(w, f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s ORDER BY id", l=line_id)[0].id


def _picked_order(w, code, qty):
    oid, (line,), pid = _order(w, [("1", code, qty)])
    w.do("pick", task_id=_task(w, line), qty=qty, parcel_id=pid)
    return oid


def _erp(w):
    """Sender of ERP messages to the inbox (user with the integration role); one per database."""
    if not hasattr(w, "v5_send"):
        with w.db.begin() as c:
            u = _insert(c, "app_user", dict(login="erp-v5", display_name="ERP"))
            _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        w.ictx = Ctx(user_id=u, device_id=w.device)

        def send(kind, action, doc, version, payload):
            return inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind=kind, action=action, erp_doc_id=doc,
                                erp_version=version, payload=payload)
        w.v5_send = send
    return w.v5_send


def _drain(w):
    """ERP processes (confirms) everything in the queue."""
    while True:
        f = outbox.fetch(w.db, w.erp, limit=500)
        if not f["messages"]:
            return
        outbox.ack(w.db, w.erp, f["messages"])


# ------------------------------------------------------------------ K1

def test_K1_qty_with_more_than_three_decimals(world, own):
    """K1 regression: a quantity with more than 3 decimal places, infinite, non-numeric or out of column range
    ends with bad_qty — never goods out of nothing nor a database error (500)."""
    w = own
    st = w.received_stock("X100", 1)["stock_id"]
    for bad in ("0.0005", "1.0001", "NaN", "Infinity", "-1", "0", "abc", "1000000.001", True):
        with pytest.raises(DomainError) as e:
            w.do("putaway", stock_id=st, to_location_id=w.a1, qty=bad)
        assert e.value.code == "bad_qty", bad
    w.do("putaway", stock_id=st, to_location_id=w.a1, qty="0.5000")       # extra zeros do not matter
    assert w.stock(w.dock, w.x) == (Decimal("0.500"), Decimal(0))
    assert w.stock(w.a1, w.x) == (Decimal("0.500"), Decimal(0))
    for bad in ("0.0004", "1e7"):                                       # previously column CHECK → 500
        with pytest.raises(DomainError) as e:
            w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=f"V5-K1-{bad}",
                 erp_doc_no="K1", lines=[("1", "X100", bad)])
        assert e.value.code == "bad_qty"
    send = _erp(w)
    for kind, doc, qty in (("outbound_order", "V5-K1-ABC", "abc"), ("inbound_order", "V5-K1-IN", "0.0004")):
        r = send(kind, "upsert", doc, 1, {"warehouse_code": "W1", "erp_doc_no": doc, "lines": [["1", "X100", qty]]})
        assert (r["status"], r["result"]["error"]) == ("rejected", "bad_qty")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K1_count_above_row_limit(world, own):
    """K1 regression (capability review #68): a count over the stock-line limit (scanned code instead of a number) ends
    with bad_qty on entry; a surplus overflowing the stock line ends with bad_qty on finish — not CHECK (500)."""
    w = own
    loc = _loc(w, "K1-CNT")
    cnt = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    for bad in ("1000001", "12345678905"):
        with pytest.raises(DomainError) as e:
            w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty=bad)
        assert e.value.code == "bad_qty", bad
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="600000")
    w.do("finish_location", count_id=cnt, location_id=loc)
    assert w.stock(loc, w.x) == (Decimal(600000), Decimal(0))
    cnt = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="1200000")   # a difference of 600 000 passes
    with pytest.raises(DomainError) as e:
        w.do("finish_location", count_id=cnt, location_id=loc)                      # the line would hold 1 200 000
    assert e.value.code == "bad_qty"
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="600000", mode="set")
    w.do("finish_location", count_id=cnt, location_id=loc)
    assert w.stock(loc, w.x) == (Decimal(600000), Decimal(0))
    with w.db.connect() as c:
        assert check(c) == {}


def test_K1_api_rejects_qty_precision(world, own):
    """API: a quantity with more than 3 decimal places or infinite = 422 before reaching the domain."""
    from tests.test_api import Api
    world, api = own, Api(own)
    jano = api.login(api.rf1, "jano", "123456")
    for bad in ("0.0005", "NaN", "Infinity", "1e20"):
        r = api.cmd("putaway", jano, stock_id=1, qty=bad, to_location_id=world.a1)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), bad
        assert "qty" in [f["field"] for f in r.json()["fields"]]
    r = api.cmd("create_outbound_order", api.erp, warehouse_id=world.wh, erp_system_id=world.erp,
                erp_doc_id="V5-K1-API", erp_doc_no="K1", lines=[["1", "X100", "0.0004"]])
    assert r.status_code == 422, r.text
    r = api.cmd("create_outbound_order", api.erp, warehouse_id=world.wh, erp_system_id=world.erp,
                erp_doc_id="V5-K1-API", erp_doc_no="K1", lines=[["1", "X100", "2000000"]])
    assert (r.status_code, r.json()["error"]) == (422, "bad_qty"), r.text   # the range is checked by the domain


# ------------------------------------------------------------------ K3

def test_K3_inbox_redelivery_after_crash_before_finish(world, monkeypatch):
    """K3 regression: a domain command commits, the process dies before _finish; the message stays received. A repeated
    delivery of the order returns applied and sends order.ack, process_pending does the same for a receipt document."""
    w = world
    send = _erp(w)

    def crash(*a, **kw):
        raise RuntimeError("pád servera pred zápisom výsledku")

    out = {"warehouse_code": "W1", "erp_doc_no": "V5-B1-O", "lines": [["1", "X100", "2"]]}
    with monkeypatch.context() as m:
        m.setattr(inbox, "_finish", crash)
        with pytest.raises(RuntimeError):
            send("outbound_order", "upsert", "V5-B1-O", 1, out)
    r = send("outbound_order", "upsert", "V5-B1-O", 1, out)
    assert r["status"] == "applied" and r["result"]["replayed"] is True
    oid = _q(w, f"SELECT id FROM {S}.outbound_order WHERE erp_doc_id = 'V5-B1-O'")[0].id
    acks = _q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                 "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=oid)
    assert len(acks) == 1
    assert send("outbound_order", "upsert", "V5-B1-O", 1, out)["replayed"] is True   # next delivery: stored result
    assert len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                     "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=oid)) == 1

    inb = {"warehouse_code": "W1", "erp_doc_no": "V5-B1-P", "lines": [["1", "X100", "5"]]}
    with monkeypatch.context() as m:
        m.setattr(inbox, "_finish", crash)
        with pytest.raises(RuntimeError):
            send("inbound_order", "upsert", "V5-B1-P", 1, inb)
    mid = _q(w, f"SELECT id FROM {S}.inbox_message WHERE erp_doc_id = 'V5-B1-P'")[0].id
    res = {x["message_id"]: x for x in inbox.process_pending(w.db, w.ictx)}
    assert res[mid]["status"] == "applied"
    pid = _q(w, f"SELECT id FROM {S}.inbound_order WHERE erp_doc_id = 'V5-B1-P'")[0].id
    assert len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                     "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=pid)) == 1
    w.do("cancel_order", order_id=oid, reason="koniec testu")


# ------------------------------------------------------------------ K19

def test_K19_cancel_before_upsert_is_tombstone(world):
    """K19 regression: cancel v2 arrives before document v1 — the cancel is applied (tombstone) and v1 then superseded;
    no order is created in the warehouse and it does not go to allocation."""
    w = world
    send = _erp(w)
    r = send("outbound_order", "cancel", "V5-K19", 2, {"reason": "zákazník zrušil"})
    assert r["status"] == "applied" and r["result"]["tombstone"] is True
    r = send("outbound_order", "upsert", "V5-K19", 1, {"warehouse_code": "W1", "erp_doc_no": "V5-K19",
                                                       "lines": [["1", "X100", "1"]]})
    assert r["status"] == "superseded"
    rows = _q(w, f"SELECT o.status, (SELECT COUNT(*) FROM {S}.outbound_line l WHERE l.order_id = o.id) AS n "
                 f"FROM {S}.outbound_order o WHERE o.erp_doc_id = 'V5-K19'")
    assert [(r.status, r.n) for r in rows] == [("cancelled", 0)]   # tombstone = cancelled order without lines (M6)


# ------------------------------------------------------------------ K2

POISON = [
    ("outbound_order", "V5-B2-DUP", {"warehouse_code": "W1", "erp_doc_no": "D",
                                     "lines": [["1", "X100", "1"], ["1", "Y200", "1"]]}, "bad_payload"),
    ("inbound_order", "V5-B2-WH", {"warehouse_id": 999, "erp_doc_no": "W", "lines": [["1", "X100", "5"]]},
     "bad_payload"),
    ("outbound_order", "V5-B2-PRIO", {"warehouse_code": "W1", "erp_doc_no": "P", "priority": 100000,
                                      "lines": [["1", "X100", "1"]]}, "bad_payload"),
    ("item", "V5-B2-SKU", {"sku": "S" * 300, "name": "dlhé SKU"}, "bad_payload"),
]


def test_K2_poison_message_blocks_inbox(world, own, monkeypatch):
    """K2 regression: bad data ends rejected (bad_payload), an unknown error failed with an attempt counter
    and process_pending continues with the next message; failed is completed once the cause is removed."""
    w = own
    send = _erp(w)
    for kind, doc, payload, code in POISON:
        r = send(kind, "upsert", doc, 1, payload)
        assert (r["status"], r["result"]["error"]) == ("rejected", code), (doc, r)
    # unknown error during processing (bug in code, outage) → failed, not an exception
    real = inbox.HANDLERS["outbound_order"]
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order", lambda *a: 1 / 0)
    r = send("outbound_order", "upsert", "V5-B2-BUG", 1, {"warehouse_code": "W1", "erp_doc_no": "B",
                                                         "lines": [["1", "X100", "1"]]})
    assert (r["status"], r["attempts"]) == ("failed", 1)
    # a valid message stored just before the server crash (waits for process_pending)
    with w.db.begin() as c:
        _insert(c, "inbox_message", dict(erp_system_id=w.erp, doc_kind="outbound_order", action="upsert",
                                                erp_doc_id="V5-B2-OK", erp_version=1, payload=inbox._canon(
                                                    {"warehouse_code": "W1", "erp_doc_no": "OK",
                                                     "lines": [["1", "X100", "1"]]})))
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order",
                        lambda db, ctx, m, p: (1 / 0) if m.erp_doc_id == "V5-B2-BUG" else real(db, ctx, m, p))
    done = {r["message_id"]: r["status"] for r in inbox.process_pending(w.db, w.ictx)}
    assert sorted(done.values()) == ["applied", "failed"]
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order", real)          # cause removed
    inbox.process_pending(w.db, w.ictx)
    st = {r.erp_doc_id: (r.status, r.attempts) for r in _q(w, f"SELECT erp_doc_id, status, attempts FROM {S}.inbox_message")}
    assert st == {doc: ("rejected", 0) for _, doc, _, _ in POISON} | {"V5-B2-BUG": ("applied", 2),
                                                                       "V5-B2-OK": ("applied", 0)}
    with w.db.connect() as c:
        assert check(c) == {}


def test_K2_unique_violation_retried_once(world, own, monkeypatch):
    """Uniqueness violation is a race only once — the second is duplicate data (DomainError duplicate), not 6 tries."""
    import stowmesh.domain as dom
    from stowmesh.db import IntegrityError
    w = own
    calls = []

    class Dup(Exception):
        pgcode, args = "23505", (2627,)

    def boom(c, ctx, **kw):
        calls.append(1)
        raise IntegrityError(Dup())
    monkeypatch.setitem(dom.COMMANDS, "report_signal", boom)
    with pytest.raises(DomainError) as e:
        w.do("report_signal", location_id=w.a1, kind="not_found")
    assert e.value.code == "duplicate" and len(calls) == 2


def test_K2_bad_envelope_is_bad_payload(world, own):
    """A message envelope outside the column (erp_doc_id > 64 characters, erp_version > INT) is a permanent data error:
    bad_payload (4xx), not a database error (500) nor a misleading not_found."""
    from pydantic import ValidationError
    from stowmesh.api.erp import InboxMessage
    w = own
    send = _erp(w)
    p = {"warehouse_code": "W1", "erp_doc_no": "E", "lines": [["1", "X100", "1"]]}
    for doc, ver in (("X" * 65, 1), ("V5-B2-VER", 2 ** 31)):
        with pytest.raises(DomainError) as e:
            inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind="outbound_order", action="upsert",
                         erp_doc_id=doc, erp_version=ver, payload=p)
        assert e.value.code == "bad_payload", (doc[:10], ver, e.value)
        with pytest.raises(ValidationError):
            InboxMessage(doc_kind="outbound_order", action="upsert", erp_doc_id=doc, erp_version=ver, payload=p)
    r = send("outbound_order", "upsert", "X" * 64, 1, p)             # boundary length passes
    assert r["status"] == "applied"


# ------------------------------------------------------------------ K4, K20, K21, K22

def test_K4_K20_K21_K22_reconciliation_removed(world, own):
    """Regression: state reconciliation with ERP is dropped from the WMS (02 Z61) — no reconcile_* commands, no tables
    reconciliation*, stock.reconcile message, reconciliation inbox kind nor acked_through point in fetch/ack."""
    w = own
    send = _erp(w)
    assert not [n for n in COMMANDS if n.startswith("reconcile")]
    with pytest.raises(DomainError) as e:
        send("reconciliation", "ack", "1", 1, {})
    assert e.value.code == "bad_kind"
    tables = _q(w, "SELECT table_name AS t FROM information_schema.tables WHERE table_schema = 'stowmesh' "
                   "AND table_name LIKE %(p)s", p="reconcil%")
    assert tables == []
    w.received_stock("X100", 1, to=w.a1)
    f = outbox.fetch(w.db, w.erp, limit=500)
    assert f["messages"] and "acked_through" not in f
    assert "acked_through" not in outbox.ack(w.db, w.erp, f["messages"])
    assert not hasattr(outbox, "acked_through")


# ------------------------------------------------------------------ K6

def test_K6_resend_only_rejected_receipt_part(world):
    """A receipt part is in the queue (ERP has not seen it yet): a resend is refused and there stays one message.
    A warehouse worker must not resend; the office resends a rejected part once."""
    w = world
    _item(w, "V5B5")
    doc = w.next_doc("V5P")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]

    def progress():
        return len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                         "AND aggregate_id = %(o)s AND message_type = 'receipt.progress'", o=o["order_id"]))
    for _ in range(2):
        with pytest.raises(DomainError) as e:
            w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
        assert e.value.code == "bad_state"
    assert progress() == 1
    w.do("reject_receipt_part", part_id=part, reason="chýba cena")
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", part_id=part)                       # warehouse worker
    assert e.value.code == "forbidden"
    r = w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert (r["status"], r["send_no"]) == ("queued", 2)
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    assert progress() == 1                                              # the same message goes again (O2, K18)
    keys = []
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        outbox.ack(w.db, w.erp, f)
        keys += [m["idempotency_key"] for m in f
                 if m["message_type"] == "receipt.progress" and m["payload"]["part_id"] == part]
    assert len(keys) == 1 and keys[0].startswith(f"receipt_part:{part}:2:")     # ERP recognizes the new send
    w.do("ack_receipt_part", part_id=part)
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)


def test_K6_seen_part_rejected_only_by_erp_answer(world):
    """ERP got the part (fetch): the office must not reject it without an ERP reply — resend would send the same receipt
    again. Nor may an ERP reply for other than the current send. Only an ERP nack on send 1 allows resend; ERP
    gets 5 pcs in send 1 (rejected) and 5 pcs in send 2 — posted only once."""
    w = world
    send = _erp(w)
    _item(w, "V5B5S")
    doc = w.next_doc("V5PS")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5S", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]

    def handed():
        out = []
        while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
            outbox.ack(w.db, w.erp, f)
            out += [(m["payload"]["send_no"], sum(Decimal(x["qty"]) for x in m["payload"]["lines"])) for m in f
                    if m["message_type"] == "receipt.progress" and m["payload"]["part_id"] == part]
        return out
    assert handed() == [(1, 5)]
    for kw in ({"ctx": w.clerk_ctx}, {}):
        with pytest.raises(DomainError) as e:
            w.do("reject_receipt_part", part_id=part, reason="chýba cena", **kw)
        assert e.value.code == "bad_state"
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    assert send("receipt_part", "nack", str(part), 1, {"reason": "chýba cena"})["status"] == "applied"
    assert w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)["send_no"] == 2
    assert handed() == [(2, 5)]
    assert send("receipt_part", "ack", str(part), 2, {})["status"] == "applied"
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)


def test_K6_requeued_dead_part_still_counts_as_handed(world):
    """A receipt part message died after 10 deliveries without confirmation — ERP may have posted it. Requeue does not
    clear the "ERP got it" flag (proposal 10 §2): the office will not reject it without an ERP reply, resend fails."""
    w = world
    _erp(w)
    _item(w, "V5B5D")
    doc = w.next_doc("V5PD")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5D", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    mid = _q(w, f"SELECT id FROM {S}.outbox_message WHERE message_type = 'receipt.progress' "
                "AND aggregate_id = %(o)s", o=o["order_id"])[0].id
    got = outbox.fetch(w.db, w.erp, limit=500)["messages"]
    assert mid in [m["id"] for m in got]                                # ERP got send 1, no ack
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET attempts = %(n)s, next_attempt_at = created_at WHERE id = %(id)s",
                  {"n": outbox.MAX_ATTEMPTS, "id": mid})
    assert mid in outbox.fetch(w.db, w.erp, limit=500)["dead"]
    assert outbox.requeue(w.db, None, mid)["status"] == "pending"
    for kw in ({"ctx": w.clerk_ctx}, {}):
        with pytest.raises(DomainError) as e:
            w.do("reject_receipt_part", part_id=part, reason="x", **kw)
        assert e.value.code == "bad_state"
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    keys = []
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        outbox.ack(w.db, w.erp, f)
        keys += [m["idempotency_key"] for m in f if m["id"] == mid]
    assert keys == [m["idempotency_key"] for m in got if m["id"] == mid]        # requeue = the same send, not a new one
    assert keys[0].startswith(f"receipt_part:{part}:1:")


# ------------------------------------------------------------------ K18

def test_K18_receipt_closed_waits_for_last_part(world):
    """The last receipt part gets a nack with retry; receipt.closed is not released to ERP until the part is settled."""
    w = world
    _item(w, "V5K18")
    doc = w.next_doc("V5R")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5K18", 3)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=3, location_id=w.dock)
    w.do("close_receipt", order_id=o["order_id"])

    def mine(f):
        """Messages of this receipt document; others (other tests in the shared DB) ERP confirms immediately."""
        out = [m for m in f["messages"] if m["aggregate_id"] == o["order_id"]
               and m["aggregate_kind"] == "inbound_order"]
        outbox.ack(w.db, w.erp, [m for m in f["messages"] if m not in out])
        return out
    first = mine(outbox.fetch(w.db, w.erp, limit=500))
    assert [m["message_type"] for m in first] == ["receipt.progress"]   # receipt.closed waits behind the part
    prog = first[0]
    outbox.nack(w.db, w.erp, prog["id"], "ERP nebeží", lease_token=prog["lease_token"])
    with w.db.begin() as c:                                             # retry due immediately
        c.execute(f"UPDATE {S}.outbox_message SET next_attempt_at = created_at WHERE id = %(id)s",
                  {"id": prog["id"]})
    again = mine(outbox.fetch(w.db, w.erp, limit=500))
    assert [m["message_type"] for m in again] == ["receipt.progress"]
    outbox.ack(w.db, w.erp, again)
    f = outbox.fetch(w.db, w.erp, limit=500)
    assert [m["message_type"] for m in mine(f)] == ["receipt.closed"]
    outbox.ack(w.db, w.erp, f["messages"])
    w.do("ack_receipt_part", part_id=prog["payload"]["part_id"])
    _drain(w)


def _mine(w, kind, agg):
    """Released document messages; others (other tests in the shared DB) ERP confirms immediately."""
    f = outbox.fetch(w.db, w.erp, limit=500)["messages"]
    out = [m for m in f if (m["aggregate_kind"], m["aggregate_id"]) == (kind, agg)]
    outbox.ack(w.db, w.erp, [m for m in f if m not in out])
    return out


def _receipt_closed(w, code):
    doc = w.next_doc("V5S")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, 3)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=3, location_id=w.dock)
    w.do("close_receipt", order_id=o["order_id"])
    (prog,) = _mine(w, "inbound_order", o["order_id"])
    assert prog["message_type"] == "receipt.progress"
    return o["order_id"], prog


def test_K18_rejected_part_blocks_receipt_closed(world):
    """ERP accepts the delivered part message, then rejects the part via the inbox: the message is rejected and
    receipt.closed waits. Outbox requeue/resolve of the part is not possible (the part command decides); resend sends
    the same message (same seq) with a new send number and only after it does receipt.closed arrive."""
    w = world
    send = _erp(w)
    _item(w, "V5K18R")
    oid, prog = _receipt_closed(w, "V5K18R")
    part = prog["payload"]["part_id"]
    outbox.ack(w.db, w.erp, [prog])
    send("receipt_part", "nack", str(part), 1, {"reason": "chýba cena"})
    assert _q(w, f"SELECT status FROM {S}.outbox_message WHERE id = %(i)s", i=prog["id"])[0].status == "rejected"
    assert _mine(w, "inbound_order", oid) == []                         # receipt.closed waits
    for fn in (lambda: outbox.requeue(w.db, None, prog["id"]),
               lambda: outbox.resolve(w.db, prog["id"], "ručne", user_id=w.clerk_ctx.user_id)):
        with pytest.raises(DomainError) as e:
            fn()
        assert e.value.code == "bad_state"
    w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    (again,) = _mine(w, "inbound_order", oid)
    assert (again["id"], again["payload"]["send_no"]) == (prog["id"], 2)
    assert again["idempotency_key"].startswith(f"receipt_part:{part}:2:")
    outbox.ack(w.db, w.erp, [again])
    assert [m["message_type"] for m in _mine(w, "inbound_order", oid)] == ["receipt.closed"]
    send("receipt_part", "ack", str(part), 2, {})
    _drain(w)


def test_K18_outbox_nack_rejects_part_office_confirms(world):
    """Outbox nack without retry on receipt.progress also rejects the part (one channel). The office posts the receipt
    in ERP manually and confirms the part: the message is resolved and receipt.closed goes on."""
    w = world
    _item(w, "V5K18N")
    oid, prog = _receipt_closed(w, "V5K18N")
    part = prog["payload"]["part_id"]
    with pytest.raises(DomainError):                                    # no ctx = nobody to record the rejection
        outbox.nack(w.db, w.erp, prog["id"], "chýba cena", lease_token=prog["lease_token"], retry=False)
    r = outbox.nack(w.db, w.erp, prog["id"], "chýba cena", lease_token=prog["lease_token"], retry=False,
                    ctx=w.clerk_ctx)
    assert (r["status"], r["part_id"]) == ("rejected", part)
    assert _q(w, f"SELECT status FROM {S}.receipt_part WHERE id = %(p)s", p=part)[0].status == "rejected"
    assert _mine(w, "inbound_order", oid) == []
    w.do("ack_receipt_part", ctx=w.clerk_ctx, part_id=part)
    row = _q(w, f"SELECT status, resolved_by FROM {S}.outbox_message WHERE id = %(i)s", i=prog["id"])[0]
    assert (row.status, row.resolved_by) == ("resolved", w.clerk_ctx.user_id)
    assert [m["message_type"] for m in _mine(w, "inbound_order", oid)] == ["receipt.closed"]
    _drain(w)


# ------------------------------------------------------------------ K5

def test_K5_rejected_message_blocks_document(world):
    """ERP rejects pick.confirmed (nack without retry): shipment.confirmed of that order waits until the office
    decides. requeue = send again (order is kept), resolve = resolved manually in ERP (with a note)."""
    w = world
    _item(w, "V5K5")
    w.received_stock("V5K5", 4, to=_loc(w, "V5K5-01"))
    _drain(w)

    def picked_and_packed():
        oid, (line,), pid = _order(w, [("1", "V5K5", 1)])
        w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid)
        (pick,) = [m for m in _mine(w, "outbound_order", oid) if m["message_type"] == "pick.confirmed"]
        assert outbox.nack(w.db, w.erp, pick["id"], "doklad v ERP uzavretý", lease_token=pick["lease_token"],
                           retry=False)["status"] == "rejected"
        w.do("close_parcel", parcel_id=pid)
        w.do("pack_order", order_id=oid)
        assert _mine(w, "outbound_order", oid) == []                    # shipment.confirmed waits behind the rejection
        return oid, pick

    oid, pick = picked_and_packed()
    outbox.requeue(w.db, None, pick["id"])
    assert [m["message_type"] for m in _mine(w, "outbound_order", oid)] == ["pick.confirmed"]   # again, in order
    _drain(w)

    oid, pick = picked_and_packed()
    with pytest.raises(DomainError) as e:
        outbox.resolve(w.db, pick["id"], " ", user_id=w.clerk_ctx.user_id)
    assert e.value.code == "reason_required"
    assert outbox.resolve(w.db, pick["id"], "výdaj zaúčtovaný ručne (tieňová objednávka)",
                          user_id=w.clerk_ctx.user_id)["status"] == "resolved"
    assert [m["message_type"] for m in _mine(w, "outbound_order", oid)] == ["shipment.confirmed"]
    with pytest.raises(DomainError) as e:
        outbox.resolve(w.db, pick["id"], "znova", user_id=w.clerk_ctx.user_id)
    assert e.value.code == "bad_state"
    _drain(w)


# ------------------------------------------------------------------ K25 (content and send number)

def test_K25_messages_without_internal_ids(world):
    """pick.confirmed carries the ERP item code, not the internal warehouse item_id; the message has an envelope."""
    w = world
    _item(w, "V5K25I")
    w.received_stock("V5K25I", 1, to=_loc(w, "V5K25I-01"))
    _drain(w)
    oid = _picked_order(w, "V5K25I", 1)
    f = outbox.fetch(w.db, w.erp, limit=500)
    outbox.ack(w.db, w.erp, f["messages"])
    (m,) = [m for m in f["messages"] if m["aggregate_id"] == oid and m["message_type"] == "pick.confirmed"]
    assert [set(ln) for ln in m["payload"]["lines"]] == [{"erp_line_id", "erp_item_code", "picked", "short"}]
    assert m["schema_version"] == 1 and m["idempotency_key"]

def test_K25_receipt_part_answer_by_send_no(world):
    """Part rejected (send_no 1), the office resends it (send_no 2). A late confirmation of the first send
    (ack v1) is not applied (superseded, the part keeps waiting); ack v3 of a nonexistent send is a data error;
    ack v2 confirms the part."""
    w = world
    send = _erp(w)
    _item(w, "V5K25P")
    doc = w.next_doc("V5Q")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5K25P", 4)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=4, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    w.do("reject_receipt_part", part_id=part, reason="chýba cena")
    w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)

    def status():
        return _q(w, f"SELECT status FROM {S}.receipt_part WHERE id = %(p)s", p=part)[0].status
    assert send("receipt_part", "ack", str(part), 1, {})["status"] == "superseded"
    assert status() == "queued"
    assert send("receipt_part", "ack", str(part), 3, {})["result"]["error"] == "bad_payload"
    assert send("receipt_part", "ack", str(part), 2, {})["status"] == "applied"
    assert status() == "confirmed"
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)
    _drain(w)


# ------------------------------------------------------------------ K7

def test_K7_upsert_item_remaps_error_lines(world):
    """An order and a receipt document arrive with a code the warehouse does not know yet (line error); then ERP sends
    the item. Open document lines are remapped (item_id, state open), ERP gets order.ack and a new version passes."""
    w = world
    send = _erp(w)
    _drain(w)
    r = send("outbound_order", "upsert", "V5-B6-O", 1,
             {"warehouse_code": "W1", "erp_doc_no": "V5-B6-O", "lines": [["1", "V5NEW", "2"], ["2", "X100", "1"]]})
    oid = r["result"]["order_id"]
    r2 = send("inbound_order", "upsert", "V5-B6-P", 1,
              {"warehouse_code": "W1", "erp_doc_no": "V5-B6-P", "lines": [["1", "V5NEW", "5"]]})
    assert [x["status"] for x in r["result"]["lines"]] == ["error", "open"]
    assert [x["status"] for x in r2["result"]["lines"]] == ["error"]
    _drain(w)
    ri = send("item", "upsert", "V5NEW", 1, {"sku": "V5-NEW", "name": "Nový"})
    assert ri["status"] == "applied"
    item_id = ri["result"]["item_id"]
    assert sorted(x["kind"] for x in ri["result"]["remapped"]) == ["inbound_order", "outbound_order"]
    acks = [m for m in outbox.fetch(w.db, w.erp, limit=500)["messages"] if m["message_type"] == "order.ack"]
    assert sorted(m["aggregate_id"] for m in acks) == sorted([oid, r2["result"]["order_id"]])

    def lines():
        return ([(x.item_id, x.status) for x in _q(w, f"SELECT item_id, status FROM {S}.outbound_line "
                                                      "WHERE order_id = %(o)s AND line_no = 1", o=oid)],
                [(x.item_id, x.status) for x in _q(w, f"SELECT item_id, status FROM {S}.inbound_line "
                                                      "WHERE order_id = %(o)s", o=r2["result"]["order_id"])])
    assert lines() == ([(item_id, "open")], [(item_id, "open")])
    r3 = send("outbound_order", "upsert", "V5-B6-O", 2,
              {"warehouse_code": "W1", "erp_doc_no": "V5-B6-O", "lines": [["1", "V5NEW", "3"], ["2", "X100", "1"]]})
    assert r3["status"] == "applied"
    assert lines()[0] == [(item_id, "open")]
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K25 (delivery race)

def test_K25_concurrent_delivery(world, monkeypatch):
    """The same delivery three times at once = one order.ack; v1 and v2 of a new order at once = document in version 2
    (whoever loses the creation is applied as a change; the older version ends superseded)."""
    import time
    from tests.test_concurrency_v4 import ROUNDS, _parallel
    real_emit = inbox.emit

    def slow_emit(*a, **kw):          # widens the gap between reading message state and writing the result in _finish
        time.sleep(0.2)
        return real_emit(*a, **kw)
    monkeypatch.setattr(inbox, "emit", slow_emit)
    w = world
    send = _erp(w)
    _drain(w)
    for r in range(max(5, ROUNDS // 3)):
        doc = f"V5-K25-{r}"
        body = {"warehouse_code": "W1", "erp_doc_no": doc, "lines": [["1", "X100", "1"]]}
        res, errors = _parallel(*[lambda: send("outbound_order", "upsert", doc, 1, body)] * 3)
        assert not errors, errors
        assert {x["status"] for x in res} == {"applied"}
        acks = _q(w, f"SELECT id FROM {S}.outbox_message WHERE message_type = 'order.ack' "
                     "AND aggregate_kind = 'outbound_order' AND aggregate_id = %(o)s", o=res[0]["result"]["order_id"])
        assert len(acks) == 1, (r, acks)
        _drain(w)

        doc2 = f"V5-K25-V-{r}"
        b1 = {"warehouse_code": "W1", "erp_doc_no": doc2, "lines": [["1", "X100", "1"]]}
        b2 = {"warehouse_code": "W1", "erp_doc_no": doc2, "lines": [["1", "X100", "2"]]}
        res, errors = _parallel(lambda: send("outbound_order", "upsert", doc2, 1, b1),
                                lambda: send("outbound_order", "upsert", doc2, 2, b2))
        assert not errors, errors
        assert res[1]["status"] == "applied", res
        assert res[0]["status"] in ("applied", "superseded"), res
        o = _q(w, f"SELECT id, erp_version FROM {S}.outbound_order WHERE erp_doc_id = %(d)s", d=doc2)[0]
        assert o.erp_version == 2
        assert [x.qty_ordered for x in _q(w, f"SELECT qty_ordered FROM {S}.outbound_line WHERE order_id = %(o)s "
                                     "AND status <> 'cancelled'", o=o.id)] == [Decimal(2)]
        for d in (doc, doc2):
            w.do("cancel_order", order_id=_q(w, f"SELECT id FROM {S}.outbound_order WHERE erp_doc_id = %(d)s",
                                             d=d)[0].id, reason="koniec testu")
        _drain(w)
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K8

def test_K8_cross_scan_swaps_only_needed_qty(world):
    """A has 10 pcs allocated on L, B 1 pc on M. Picker B takes 1 pc on L (cross scan) — only 1 pc of allocation A
    is replanned (swap with B), not all of it; A is not undelivered and B repeats the step."""
    w = world
    iid = _item(w, "V5C1")
    L, M = _loc(w, "V5C1-01", 10), _loc(w, "V5C1-02", 20)
    w.received_stock("V5C1", 10, to=L)
    oa, (la,), _ = _order(w, [("1", "V5C1", 10)])
    w.received_stock("V5C1", 1, to=M)
    ob, (lb,), pb = _order(w, [("1", "V5C1", 1)])
    r = w.do("pick", task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L)
    assert (r["status"], r["code"]) == ("pending_replan", "reserved_by_other")
    res = [w.do("process_replan", ctx=w.boss_ctx, request_id=rid) for rid in r["replan_ids"]]
    assert [Decimal(x["swapped"]) for x in res] == [1]
    # A swapped 1 pc with B: 9 pcs on L, 1 pc on M; nobody is undelivered
    ln = _q(w, f"SELECT qty_allocated, qty_short FROM {S}.outbound_line WHERE id = %(l)s", l=la)[0]
    assert (ln.qty_allocated, ln.qty_short) == (10, 0)
    assert w.stock(L, iid) == (Decimal(10), Decimal(10)) and w.stock(M, iid) == (Decimal(1), Decimal(1))
    r = w.do("pick", task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L)      # B repeats the step
    assert r.get("status") != "pending_replan", r
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=ob)[0].status == "picked"
    assert w.stock(M, iid) == (Decimal(1), Decimal(1))                                # the rest of A waits on M
    for oid in (ob, oa):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K9

def test_K9_order_stuck_in_picking_after_moot_replan(world):
    """B scans a location allocated to A (replan for allocation A); A then picks the whole allocation.
    process_replan has nothing left to do — order A should move to picked; it stayed picking, could not be packed.
    Review v20: the request ends right after that pick, not only when the scheduler comes."""
    w = world
    _item(w, "V5C2")
    a, b = _loc(w, "V5C2-01", 10), _loc(w, "V5C2-02", 20)
    w.received_stock("V5C2", 5, to=a)
    w.received_stock("V5C2", 5, to=b)
    oa, (la,), pa = _order(w, [("1", "V5C2", 5)])
    ob, (lb,), pb = _order(w, [("1", "V5C2", 5)])
    r = w.do("pick", task_id=_task(w, lb), qty=5, parcel_id=pb, location_id=a)
    assert r["code"] == "reserved_by_other"
    w.do("pick", task_id=_task(w, la), qty=5, parcel_id=pa, location_id=a)
    assert _q(w, f"SELECT status FROM {S}.replan_request WHERE id = %(i)s", i=r["replan_ids"][0])[0].status == "done"
    assert _q(w, f"SELECT status FROM {S}.outbound_line WHERE id = %(l)s", l=la)[0].status == "picked"
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=oa)[0].status == "picked"
    w.do("close_parcel", parcel_id=pa)
    w.do("pack_order", ctx=w.clerk_ctx, order_id=oa)
    w.do("cancel_order", order_id=ob, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K9_moot_replan_moves_order(world):
    """A not_found request for an allocation the picker has meanwhile picked in full: the order moves to picked
    right at picking and process_replan just closes the request."""
    from stowmesh.core import Replan, add_replan
    from stowmesh.domain import _allowed
    w = world
    iid = _item(w, "V5C9")
    a = _loc(w, "V5C9-01", 10)
    w.received_stock("V5C9", 5, to=a)
    oa, (la,), pa = _order(w, [("1", "V5C9", 5)])
    al = _q(w, f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s AND status = 'open'", l=la)[0].id
    with w.db.begin() as c:
        c.allowed = _allowed(w.db, c)
        rid = add_replan(c, w.boss_ctx, Replan(w.wh, a, iid, al, "not_found"))
    w.do("pick", task_id=_task(w, la), qty=5, parcel_id=pa, location_id=a)
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=oa)[0].status == "picked"
    assert w.do("process_replan", ctx=w.boss_ctx, request_id=rid)["status"] == "done"
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K15

def test_K15_second_not_found_applies_to_new_location(world):
    """K15 regression: the first "Not found" on L1 moves the allocation to L2. The second (double tap, still on L1)
    is refused (not_at_location) and not applied to L2 — the allocation on L2 stays, check and signal only on L1."""
    w = world
    _item(w, "V5C4")
    L1, L2 = _loc(w, "V5C4-01", 10), _loc(w, "V5C4-02", 20)
    w.received_stock("V5C4", 2, to=L1)
    w.received_stock("V5C4", 2, to=L2)
    _, (la,), _ = _order(w, [("1", "V5C4", 2)])
    t = _task(w, la)
    r = w.do("pick_short", task_id=t, location_id=L1)
    assert Decimal(r["reallocated"]) == 2
    with pytest.raises(DomainError) as e:
        w.do("pick_short", task_id=t, location_id=L1)                  # the allocation is already on L2
    assert e.value.code == "not_at_location" and e.value.data["location_id"] == L2
    open_qty = _q(w, f"SELECT SUM(a.qty - a.picked_qty - a.short_qty) AS q FROM {S}.allocation a "
                     f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.outbound_line_id = %(ln)s AND s.location_id = %(loc)s",
                  ln=la, loc=L2)[0].q
    assert Decimal(open_qty) == 2
    checks = {x.location_id for x in _q(w, f"SELECT location_id FROM {S}.stock_check WHERE status = 'open' "
                                           "AND reason = 'not_found'")}
    signals = {x.location_id for x in _q(w, f"SELECT location_id FROM {S}.stock_signal WHERE kind = 'not_found'")}
    assert checks == {L1} and signals == {L1}
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K14

def test_K14_count_shortage_lost_on_race(world, monkeypatch):
    """A count found 1 pc of 4 (all allocated to A) — a write-off of 3 pcs is pending. process_replan reads allocations
    (A), and before it locks the orders, A is cancelled and B allocates the same 4 pcs. The race is made deterministic:
    cancelling A and allocating B run in other connections just before the first lock (same order as two threads).
    Regression: B does not allocate the pending write-off (gets 1 pc) and 3 pcs are written off free stock — since S1
    re-allocation after cancel does it (processes open item requests), otherwise process_replan after the locks finds
    a different allocation set and retries."""
    w = world
    iid = _item(w, "V5C5")
    L = _loc(w, "V5C5-01", 10)
    w.received_stock("V5C5", 4, to=L)
    oa, _, _ = _order(w, [("1", "V5C5", 4)])
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
    w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=1)
    with w.deferred_replans():                                      # the race is done on a manual process_replan (M1)
        w.do("finish_location", count_id=cid, location_id=L)
    req = _q(w, f"SELECT id, writeoff_qty FROM {S}.replan_request WHERE status = 'open' AND reason = 'count_shortage' "
                "AND location_id = %(l)s", l=L)[0]
    assert req.writeoff_qty == 3

    orig, between = outbound_mod.lock_ids, {}

    def lock_ids(c, table, ids):       # S3: request locked only after the orders — the race goes before the first lock
        if table == "outbound_order" and not between:
            between["busy"] = True                       # re-allocation after cancel calls lock_ids too
            between["cancel"] = w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")["status"]
            between["b"] = _order(w, [("1", "V5C5", 4)], release=False)[0]
        return orig(c, table, ids)
    monkeypatch.setattr(outbound_mod, "lock_ids", lock_ids)
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    monkeypatch.undo()
    assert between["cancel"] == "cancelled"
    assert res["status"] == "done"          # S1: re-allocation after cancel does the write-off, else process_replan
    assert Decimal(res.get("written_off", 3)) == 3 and res.get("lines", []) == []
    assert _q(w, f"SELECT status FROM {S}.replan_request WHERE id = %(r)s", r=req.id)[0].status == "done"
    assert w.stock(L, iid) == (Decimal(1), Decimal(1))
    assert _q(w, f"SELECT qty_allocated FROM {S}.outbound_line WHERE order_id = %(o)s",
              o=between["b"])[0].qty_allocated == 1                 # B did not allocate the pending 3 pcs write-off
    with w.db.connect() as c:
        assert check(c) == {}
    w.do("cancel_order", order_id=between["b"], reason="koniec testu")


# ------------------------------------------------------------------ K16

def test_K16_pick_from_quarantine_location(world):
    """The allocation is on a regular location; the picker scans quarantine with the same item — picking should be
    refused; today goods from quarantine get into the parcel."""
    w = world
    _item(w, "V5C8")
    L = _loc(w, "V5C8-01", 10)
    Q = _loc(w, "V5C8-KAR", 90, kind="quarantine")
    w.received_stock("V5C8", 3, to=L)
    w.received_stock("V5C8", 3, to=Q)
    oa, (la,), pa = _order(w, [("1", "V5C8", 3)])
    assert {x.location_id for x in _q(w, f"SELECT s.location_id FROM {S}.allocation a JOIN {S}.stock s "
                                         "ON s.id = a.stock_id WHERE a.order_id = %(o)s", o=oa)} == {L}
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=_task(w, la), qty=3, parcel_id=pa, location_id=Q)
    assert e.value.code == "not_pickable"
    r = w.do("pick", task_id=_task(w, la), qty=3, parcel_id=pa, location_id=L)
    assert r["order_status"] == "picked"
    src = _q(w, f"SELECT m.from_location_id FROM {S}.stock s JOIN {S}.stock_movement m ON m.stock_to_id = s.id "
                "WHERE s.parcel_id = %(p)s AND m.kind = 'pick'", p=pa)
    assert [x.from_location_id for x in src] == [L]
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K10 + K17

def test_K10_cancel_races_tag_swap(world, monkeypatch):
    """Cancel of order X reads its allocation x (tag K1) and before locking it, the picker of order Y takes goods
    from K1 — the tag swap (Z31) closes x and creates x' for X on tag K2, without locking order X. The race is made
    deterministic: the swap runs in another connection between reading and locking the cancel's allocations. Regression:
    the cancel after the locks finds a different allocation set, retries and frees x' too; without K17 (PG FOR UPDATE)
    the swap would wait for the lock of order X (FK check) and the test would hang."""
    import stowmesh.core as core_mod
    w = world
    iid = _item(w, "V5K10")
    L = _loc(w, "V5K10-01", 10)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET tag_tracked = %(t)s WHERE id = %(i)s", {"t": True, "i": iid})
    k1, k2 = w.tags(2)
    w.set("tags_enabled", 1)
    try:
        w.received_stock("V5K10", 2, to=L, tag_code=k1)
        w.received_stock("V5K10", 2, to=L, tag_code=k2)
        ox, (lx,), _ = _order(w, [("1", "V5K10", 2)])
        oy, (ly,), py = _order(w, [("1", "V5K10", 2)])
        tag_x = _q(w, f"SELECT l.code FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                      f"JOIN {S}.location l ON l.id = s.location_id WHERE a.order_id = %(o)s", o=ox)[0].code

        orig, between = core_mod.lock_ids, {}

        def lock_ids(c, table, ids):
            if table == "allocation" and not between:
                between["pick"] = w.do("pick", task_id=_task(w, ly), qty=2, parcel_id=py, tag_code=tag_x)
            return orig(c, table, ids)
        monkeypatch.setattr(core_mod, "lock_ids", lock_ids)
        r = w.do("cancel_order", ctx=w.clerk_ctx, order_id=ox, reason="storno")
        monkeypatch.undo()
        assert between["pick"]["order_status"] == "picked"
        assert r["status"] == "cancelled"
        assert _q(w, f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", o=ox) == []
        with w.db.connect() as c:
            assert check(c) == {}
    finally:
        w.set("tags_enabled", 0)


# ------------------------------------------------------------------ K26

def test_K26_rejected_step_repeated_with_same_id(world):
    """The scanner repeats a rejected step with the same ID (network outage): signals are not written again and the
    repeat returns the same open replan requests (previously 3× other_location_pick and replan_ids: [])."""
    w = world
    iid = _item(w, "V5K26")
    L, M, E = _loc(w, "V5K26-01", 10), _loc(w, "V5K26-02", 20), _loc(w, "V5K26-03", 30)
    w.received_stock("V5K26", 10, to=L)
    oa, _, _ = _order(w, [("1", "V5K26", 10)])
    w.received_stock("V5K26", 1, to=M)
    ob, (lb,), pb = _order(w, [("1", "V5K26", 1)])

    def signals(kind, loc):
        return _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = %(k)s AND location_id = %(l)s "
                     "AND item_id = %(i)s", k=kind, l=loc, i=iid)[0].n

    step = uuid.uuid4()
    first = [w.step("pick", step, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L) for _ in range(3)]
    assert [(r["status"], r["code"]) for r in first] == [("pending_replan", "reserved_by_other")] * 3
    assert first[0]["replan_ids"] and first[1]["replan_ids"] == first[2]["replan_ids"] == first[0]["replan_ids"]
    assert signals("other_location_pick", M) == 1

    # rejection without replan (empty location): the same ID 3× = one found_here signal
    step2 = uuid.uuid4()
    for _ in range(3):
        with pytest.raises(DomainError) as e:
            w.step("pick", step2, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=E)
        assert e.value.code == "insufficient_stock"
    assert signals("found_here", E) == 1
    # the same ID with corrected data (the worker scanned the right location) is not step_conflict
    r = w.step("pick", step2, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=M)
    assert r["order_status"] == "picked"
    for rid in first[0]["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (ob, oa):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K26_mssql_snapshot_conflict_is_retryable():
    """SQL Server 3960 (write conflict under SNAPSHOT) is the same as PG 40001 — the transaction is retried."""
    import pymssql
    from stowmesh.db import DatabaseError, is_retryable
    assert is_retryable(DatabaseError(pymssql.OperationalError(3960, b"Snapshot isolation transaction aborted")))
    assert not is_retryable(DatabaseError(pymssql.OperationalError(547, b"FK")))


# ------------------------------------------------------------------ K12

def test_K12_adapter_reads_only_own_erp(world, own):
    """K12 regression: the ERP2 adapter token does not see ERP1 documents (customer name, address), may not use
    warehouse reads, inbox/process handles only its own ERP's messages and the adapter may not run process_replan."""
    from tests.test_api_erp import Erp
    w, api = own, Erp(own)
    r = api.msg(api.adapter, "outbound_order", "upsert", "V5-K12", 1, warehouse_code="W1", erp_doc_no="V5-K12",
                customer_ref="Jana Tajná", lines=[{"erp_line_id": "1", "item_code": "X100", "qty": 1}])
    oid = r.json()["result"]["order_id"]
    assert api.get(f"/v1/outbound-orders/{oid}", api.adapter).status_code == 200
    assert api.get(f"/v1/outbound-orders/{oid}", api.adapter2).status_code == 404
    assert api.get("/v1/outbound-orders", api.adapter2).json()["rows"] == []
    assert api.get("/v1/outbound-orders", api.adapter2, erp_system_id=w.erp).status_code == 403
    assert [x["order_id"] for x in api.get("/v1/outbound-orders", api.adapter).json()["rows"]] == [oid]
    assert api.get("/v1/outbound-orders", api.office).status_code == 200              # the office sees everything
    for path, params in (("/v1/stock", {}), ("/v1/movements", {"item_id": w.x}), ("/v1/work/pick", {}),
                         ("/v1/waves", {"warehouse_id": w.wh}), ("/v1/parcels/1", {}), ("/v1/shipments/1", {})):
        r = api.get(path, api.adapter, **params)
        assert (r.status_code, r.json()["error"]) == (403, "erp_adapter"), path
    assert api.get("/v1/stock", api.office).status_code == 200

    with w.db.begin() as c:                                                    # ERP1 message still received after crash
        c.execute(f"UPDATE {S}.inbox_message SET status = 'received', processed_at = NULL, line_results = NULL "
                  "WHERE erp_doc_id = 'V5-K12'")
    assert api.post("/v1/inbox/process", api.adapter2).json() == {"processed": []}
    assert _q(w, f"SELECT status FROM {S}.inbox_message WHERE erp_doc_id = 'V5-K12'")[0].status == "received"
    assert len(api.post("/v1/inbox/process", api.adapter).json()["processed"]) == 1

    r = api.post("/v1/commands/process_replan", api.adapter, step_id=str(uuid.uuid4()), request_id=1)
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")


# ------------------------------------------------------------------ K13

def test_K13_pin_guessing_and_login_existence(world, own, monkeypatch):
    """K13 regression: a nonexistent login behaves like an existing one (counts attempts, 429 after five, dummy
    PBKDF2); one device after PIN_DEVICE_FAILURES failures across logins blocks sign-in on it,
    not logins on other devices; a PIN shorter than 6 characters cannot be set."""
    from stowmesh.api import auth
    from stowmesh.api.auth import issue_token, register_device, set_pin
    from tests.test_api import Api
    w, api = own, Api(own)
    hashed = []
    real = auth.verify_pin
    monkeypatch.setattr(auth, "verify_pin", lambda pin, stored: (hashed.append(pin), real(pin, stored))[1])

    def codes(token, login, pin="000000", n=6):
        out = [api.post("/v1/auth/login", token, login=login, pin=pin) for _ in range(n)]
        return [(r.status_code, r.json().get("error")) for r in out]

    register_device(w.db, "RF-03")
    rf3 = issue_token(w.db, "RF-03")
    expected = [(401, "bad_login")] * 5 + [(429, "pin_locked")]
    assert codes(api.rf1, "jano") == expected
    assert codes(rf3, "nikto") == expected                          # nonexistent login: same response
    assert len(hashed) == 10                                       # PBKDF2 also for a nonexistent login

    for dev in ("RF-04", "RF-05"):
        register_device(w.db, dev)
    rf4, rf5 = issue_token(w.db, "RF-04"), issue_token(w.db, "RF-05")
    for k in range(auth.PIN_DEVICE_FAILURES):                       # guessing across logins from one device
        assert codes(rf4, f"hadam{k}", n=1) == [(401, "bad_login")]
    assert codes(rf4, "ucto", "567890", n=1) == [(429, "device_locked")]
    api.login(rf5, "ucto", "567890")                                # ucto signs in on another device

    # an own successful sign-in between attempts does not reset the device limit (else unlimited guessing across logins)
    register_device(w.db, "RF-06")
    rf6 = issue_token(w.db, "RF-06")
    got, half = [], (auth.PIN_DEVICE_FAILURES - 1) // 2
    for k in range(2):
        for i in range(half):
            got += codes(rf6, f"hadamX{k}_{i}", n=1)
        api.login(rf6, "ucto", "567890")
    for i in range(auth.PIN_DEVICE_FAILURES - 2 * half + 1):
        got += codes(rf6, f"hadamX2_{i}", n=1)
    assert got == [(401, "bad_login")] * auth.PIN_DEVICE_FAILURES + [(429, "device_locked")]
    assert codes(rf6, "ucto", "567890", n=1) == [(429, "device_locked")]

    # failures older than the PIN_LOCK_MINUTES window are not summed (typos from the last shift do not lock the scanner)
    register_device(w.db, "RF-07")
    rf7 = issue_token(w.db, "RF-07")
    for i in range(auth.PIN_DEVICE_FAILURES - 1):
        assert codes(rf7, f"hadamY{i}", n=1) == [(401, "bad_login")]
    with w.db.begin() as c:
        c.execute(f"UPDATE {auth.S}.pin_throttle SET window_until = {auth.NOW[c.dialect]} "
                  "WHERE subject = %(s)s", {"s": auth._device_subject(c.scalar(
                      f"SELECT id FROM {auth.S}.device WHERE code = 'RF-07'"))})
    assert codes(rf7, "hadamZ", n=1) == [(401, "bad_login")]
    for _ in range(auth.PIN_DEVICE_FAILURES + 1):                   # successful sign-ins do not lock the device
        api.login(rf7, "ucto", "567890")

    with pytest.raises(ValueError):
        set_pin(w.db, "jano", "1234")
    set_pin(w.db, "jano", "654321")                                 # a new PIN clears the login lock
    api.login(api.rf1, "jano", "654321")


# ------------------------------------------------------------------ K11

def test_K11_step_id_bound_to_device(world, own):
    """K11 regression: a step ID belongs to the device — the same step from another device gets no foreign result
    (tag codes) nor a foreign command name; ERP message steps are in their own scope, so a worker cannot use them
    to pre-occupy the step of a future message."""
    from stowmesh.domain import run
    w = own
    with w.db.begin() as c:
        dev2 = _insert(c, "device", dict(code="RF-K11", kind="scanner"))
    step = uuid.uuid4()
    mine = run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=step), "print_tags",
               warehouse_id=w.wh, count=1)
    other = run(w.db, Ctx(user_id=w.boss, device_id=dev2, client_step_id=step), "print_tags",
                warehouse_id=w.wh, count=1)
    assert "replayed" not in other and other["codes"] != mine["codes"]
    again = run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=step), "print_tags",
                warehouse_id=w.wh, count=1)
    assert again["replayed"] is True and again["codes"] == mine["codes"]

    send = _erp(w)
    with w.db.connect() as c:
        nxt = (c.scalar(f"SELECT MAX(id) FROM {S}.inbox_message") or 0) + 1
    taken = uuid.uuid5(inbox.STEP_NS, f"inbox:{nxt}")                # predictable step ID of the future message
    run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=taken), "print_tags", warehouse_id=w.wh,
        count=1)
    r = send("item", "upsert", "V5-K11", 1, {"sku": "V5-K11", "name": "K11"})
    assert (r["message_id"], r["status"]) == (nxt, "applied"), r


def test_K26_api_token_session_of_same_device_and_user(world, own):
    """K26 regression (rest): a session token belongs to the device and user of that session — the database refuses
    a token that would assign one device's session to another device or user."""
    from stowmesh.db import IntegrityError
    w = own
    with w.db.begin() as c:
        dev2 = _insert(c, "device", dict(code="RF-K26", kind="scanner"))
        sid = _insert(c, "work_session", dict(user_id=w.worker, device_id=w.device))
        _insert(c, "api_token", dict(token_hash="a" * 64, device_id=w.device, user_id=w.worker, session_id=sid),
                returning=False)
    for dev, usr in ((dev2, w.worker), (w.device, w.boss)):
        with pytest.raises(IntegrityError):
            with w.db.begin() as c:
                _insert(c, "api_token", dict(token_hash=uuid.uuid4().hex * 2, device_id=dev, user_id=usr,
                                             session_id=sid), returning=False)


# ------------------------------------------------------------------ K23

def test_K23_count_list_and_movement_logins_by_role(world, own):
    """K23 regression: the recount list (/v1/work/count) reveals suspicious locations — a worker without count gets
    403; in movement history they see what happened but not who (user_id, login, device_id); only signal roles do."""
    from stowmesh.api.auth import issue_token
    from tests.test_api_reads import Reader
    w, rd = own, Reader(own)
    w.received_stock("X100", 1, to=w.a1)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a1])["count_id"]
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="vozik", display_name="Vozíkár"))
        _insert(c, "user_role", dict(user_id=u, role="picker"), returning=False)
    picker = issue_token(w.db, "RF-01", "vozik")

    rows = rd.rows("/v1/work/count", count_id=cid)
    assert len(rows) == 1
    for path in ("/v1/work/count", f"/v1/work/count/{rows[0]['count_location_id']}"):
        r = rd.get(path, token=picker)
        assert (r.status_code, r.json()["error"]) == (403, "forbidden"), path

    mine = rd.rows("/v1/movements", item_id=w.x)
    assert mine and all(m["login"] for m in mine)
    theirs = rd.get("/v1/movements", token=picker, item_id=w.x).json()["rows"]
    assert [m["movement_id"] for m in theirs] == [m["movement_id"] for m in mine]
    assert all((m["user_id"], m["login"], m["device_id"]) == (None, None, None) for m in theirs)


# ------------------------------------------------------------------ K24

def test_K24_api_details(world, own, caplog):
    """K24 regression: a value outside the column or CHECK is 422 invalid_value (not 500), lists have an upper limit,
    print_tags does not take the device from the body, /v1/parcels/² is 422, a new PIN signs the user out and an
    unexpected error is logged with a stack trace (not "NoneType: None")."""
    import logging

    from stowmesh.api.auth import set_pin
    from stowmesh.api.commands import MAX_LIST
    from tests.test_api import Api
    w, api = own, Api(own)
    jano, ucto = api.login(api.rf1, "jano", "123456"), api.login(api.rf2, "ucto", "567890")

    def order(**over):
        args = dict(warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="V5-K24", erp_doc_no="V5-K24",
                    lines=[["1", "X100", "1"]])
        return api.cmd("create_outbound_order", ucto, **(args | over))

    for over in ({"priority": 2 ** 31}, {"erp_doc_id": "D" * 5000}, {"kind": "spot"}):
        r = order(**over)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (over, r.text)
    r = order(lines=[[str(k), "X100", "1"] for k in range(MAX_LIST + 1)])
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert order().status_code == 200

    r = api.cmd("print_tags", jano, warehouse_id=w.wh, count=1, device_id=999)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert api.cmd("print_tags", jano, warehouse_id=w.wh, count=1).status_code == 200

    for ref in ("²", "1" * 30):
        r = api.client.get(f"/v1/parcels/{ref}", headers={"Authorization": f"Bearer {jano}"})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), ref

    @api.client.app.get("/v1/_k24_boom")
    def boom():
        raise RuntimeError("K24 boom")
    with caplog.at_level(logging.ERROR, logger="stowmesh.api"):
        client = type(api.client)(api.client.app, raise_server_exceptions=False)
        assert client.get("/v1/_k24_boom").status_code == 500
    rec = [r for r in caplog.records if "unexpected error" in r.getMessage()]
    assert rec and rec[0].exc_info and rec[0].exc_info[0] is RuntimeError

    set_pin(w.db, "jano", "654321")
    r = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {jano}"})
    assert (r.status_code, r.json()["error"]) == (401, "invalid_token")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.work_session WHERE user_id = %(u)s AND ended_at IS NULL",
                        {"u": w.worker}) == 0
