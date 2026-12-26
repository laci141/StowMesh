"""An ERP that sends no cancellations and expects them from the warehouse (erp_system.cancel_source = wms): the office cancels
its order on the web, also after picking, and books the goods back; a receipt where nothing came is closed with zeros; a
rejected message is settled by its key, a rejected receipt part too; documents the adapter cannot take over are told."""
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts, outbox
from stowmesh.api.auth import issue_token, register_device
from stowmesh.core import DomainError, S, insert
from tests.test_user_warehouse import _web, limited, two  # noqa: F401


def _office(w):
    ac = _web(w).client()
    assert _web(w).login(ac, "web_kancel", "246810").status_code == 303
    return ac


def _post(ac, path, **form):
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', ac.get(path).text)
    return ac.post(path, data={"csrf": ac.cookies.get("sm_csrf"), "step": step.group(1) if step else str(uuid.uuid4()), **form})


def _status(w, table, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT status FROM {S}.{table} WHERE id = %(o)s", {"o": oid})


def _cancels(w, who):
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET cancel_source = %(v)s WHERE id = %(e)s", {"v": who, "e": w.erp})


def _order(w, no, qty=2):
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=no, erp_doc_no=no, lines=[["1", "X100", str(qty)]])
    return o["order_id"]


def _sent(w, oid, kind="outbound_order"):
    with w.db.connect() as c:
        return [(m.message_type, m.payload if isinstance(m.payload, dict) else json.loads(m.payload)) for m in c.all(
            f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = %(k)s AND aggregate_id = %(o)s "
            "ORDER BY seq", {"k": kind, "o": oid})]


def test_the_office_cancels_an_order_of_an_erp_that_expects_it(limited):
    w = limited
    ac, oid = _office(w), _order(w, "WC-1")
    assert _post(ac, f"/web/orders/{oid}", action="cancel", reason="zákazník").status_code == 409      # the ERP cancels
    assert _status(w, "outbound_order", oid) == "new"
    _cancels(w, "wms")
    try:
        assert 'value="cancel"' in ac.get(f"/web/orders/{oid}").text
        assert _post(ac, f"/web/orders/{oid}", action="cancel", reason="zákazník").status_code == 303
        assert _status(w, "outbound_order", oid) == "cancelled"
        assert _sent(w, oid)[-1][0] == "order.cancel.result" and _sent(w, oid)[-1][1]["cancelled"] is True
    finally:
        _cancels(w, "erp")


def test_a_picked_order_is_cancelled_and_its_goods_go_back(limited):
    w = limited
    ac = _office(w)
    w.received_stock("X100", 5, to=w.a1)
    oid = _order(w, "WC-2", 3)
    w.do("allocate", ctx=w.boss_ctx, order_id=oid)
    w.do("release", ctx=w.boss_ctx, order_id=oid)
    pid = w.do("open_parcel", order_id=oid, sscc=f"77{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    with w.db.connect() as c:
        tasks = c.all(f"SELECT t.id, a.qty FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id "
                      "WHERE t.outbound_order_id = %(o)s AND a.status = 'open'", {"o": oid})
    for t in tasks:
        w.do("pick", task_id=t.id, qty=t.qty, parcel_id=pid)
    before = w.stock(w.a2, w.x)[0]
    _cancels(w, "wms")
    try:
        url = f"/web/orders/{oid}"
        assert _post(ac, url, action="cancel", reason="zákazník").status_code == 303
        assert _status(w, "outbound_order", oid) == "cancel_pending"
        with w.db.connect() as c:
            code = c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": w.a2})
        assert 'value="unpick"' in ac.get(url).text
        back = dict(action="unpick", parcel_id=pid, item_id=w.x)
        assert _post(ac, url, qty="3", place="NIE-JE", **back).status_code == 409
        assert _post(ac, url, qty="x", place=code, **back).status_code == 409
        assert _post(ac, url, qty="1", place=code.lower(), **back).status_code == 303
        assert _status(w, "outbound_order", oid) == "cancel_pending"
        assert _post(ac, url, qty="2,0", place=code, **back).status_code == 303
        assert (_status(w, "outbound_order", oid), w.stock(w.a2, w.x)[0]) == ("cancelled", before + 3)
    finally:
        _cancels(w, "erp")


def _receipt(w, no):
    return w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=no, erp_doc_no=no, lines=[("1", "Y200", 5)])


def test_a_receipt_where_nothing_came_goes_back_to_the_erp(limited):
    w = limited
    ac, oid = _office(w), _receipt(w, "WC-R1")["order_id"]
    with pytest.raises(DomainError) as e:                           # not by a slip on the scanner
        w.do("close_receipt", order_id=oid, confirm_discrepancies=True)
    assert e.value.code == "forbidden"
    assert _post(ac, f"/web/receipts/{oid}", action="close").status_code == 409                       # the difference first
    assert _post(ac, f"/web/receipts/{oid}", action="close", confirm="1").status_code == 303
    assert _status(w, "inbound_order", oid) == "closed"
    kind, p = _sent(w, oid, "inbound_order")[-1]
    assert kind == "receipt.closed" and [float(x["received"]) for x in p["lines"]] == [0]
    assert _post(ac, f"/web/receipts/{oid}", action="reopen", reason="prišlo").status_code == 303    # the truck came after all


def _rejected(w, kind):
    with w.db.connect() as c:
        return c.one(f"SELECT id, idempotency_key FROM {S}.outbox_message WHERE message_type = %(k)s AND status = 'rejected' "
                     "ORDER BY id DESC", {"k": kind})


def test_a_rejected_message_is_settled_only_by_its_key(limited):
    w = limited
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status <> 'resolved'")
    o = _receipt(w, "WC-R2")
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=2, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE message_type = 'order.ack'")
    m, = outbox.fetch(w.db, w.erp)["messages"]
    outbox.nack(w.db, w.erp, m["id"], "x", lease_token=m["lease_token"], retry=False, ctx=w.clerk_ctx)
    assert _status(w, "receipt_part", part) == "rejected"
    who = dict(user_id=w.clerk_ctx.user_id, ctx=w.clerk_ctx)
    for key, code in (("of another message", "not_found"), (None, "bad_state")):
        with pytest.raises(DomainError) as e:
            outbox.settle(w.db, w.erp, m["id"], "done in the ERP", key=key, **who)
        assert e.value.code == code and _rejected(w, "receipt.progress").id == m["id"]
    outbox.settle(w.db, w.erp, m["id"], "done in the ERP", key=m["idempotency_key"], **who)
    assert _status(w, "receipt_part", part) == "queued" and _rejected(w, "receipt.progress") is None
    assert w.do("ack_receipt_part", ctx=w.clerk_ctx, part_id=part)["status"] == "confirmed"


def test_documents_the_adapter_cannot_take_over_are_told(limited):
    w = limited
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status <> 'resolved'")
        u = insert(c, "app_user", dict(login="wc_adapter", display_name="Adapter"))
        insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
    register_device(w.db, "WC-ERP", "integration")
    with w.db.connect() as c:
        code = c.scalar(f"SELECT code FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
    h = {"Authorization": f"Bearer {issue_token(w.db, 'WC-ERP', 'wc_adapter', erp_code=code)}"}
    now = datetime.now(timezone.utc)

    def report(**body):
        return w.api.client.post("/v1/inbox/waiting", headers=h, json=body)

    def told():
        with w.db.connect() as c:
            return [text for kind, k, text in alerts.due(c, w.wh, now) if k.startswith("erp_not_taken")]
    assert report(count=2).status_code == 422                       # since when
    assert report(count=2, since=(now - timedelta(minutes=5)).isoformat(), note="x").status_code == 200 and told() == []
    assert report(count=2, since=(now - timedelta(hours=5)).isoformat(), note="OBJ-1: W9 does not exist").status_code == 200
    assert len(told()) == 1 and "OBJ-1: W9" in told()[0]
    assert f'id="erp-not-taken-{w.erp}"' in _office(w).get("/web/picking").text
    assert report(count=0).status_code == 200 and told() == []
    assert w.api.client.post("/v1/inbox/waiting", headers={"Authorization": f"Bearer {w.anna}"}, json={"count": 0}).status_code == 403
