"""Review v19 #2 B3.2–3: receipts on the office web (list, detail, closing with differences, the parts the ERP has not
confirmed) and the queue to the ERP (a rejected or given-up message back into the queue or resolved manually)."""
import re

import pytest

from stowmesh import outbox
from tests.test_review_v6 import _item
from tests.test_web import Web
from tests.test_web_office import _form, _supervisor

S = "stowmesh"


@pytest.fixture(scope="module")
def ow(world):
    w = world
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def _drain(w):
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        outbox.ack(w.db, w.erp, f)


def _refuse(w, order_id, message_type, error="chýba cena"):
    """The ERP picks up the queue: the message of the receipt is rejected, the others are processed."""
    found = None
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        mine = [m for m in f if m["aggregate_kind"] == "inbound_order" and m["aggregate_id"] == order_id
                and m["message_type"] == message_type]
        for m in mine:
            outbox.nack(w.db, w.erp, m["id"], error, lease_token=m["lease_token"], retry=False, ctx=w.clerk_ctx)
            found = m["id"]
        outbox.ack(w.db, w.erp, [m for m in f if m not in mine])
        if found:
            return found
    raise AssertionError(f"no {message_type} of receipt {order_id}")


def _one(w, sql, **p):
    with w.db.connect() as c:
        return c.one(sql, p)


def _receipt(w, code, expected, received):
    _item(w, code)
    doc = w.next_doc("WRC")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, expected)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=received, location_id=w.dock)
    return doc, o["order_id"]


def _part(w, order_id):
    return _one(w, f"SELECT id, status, send_no FROM {S}.receipt_part WHERE order_id = %(o)s ORDER BY part_no DESC",
                o=order_id)


def test_receipt_list_detail_parts_and_closing_with_differences(ow):
    """The office sees the receipt with its difference; the supervisor sends the open part; the ERP rejects it; the
    office sends it again, the ERP rejects it again, the office books it manually; closing needs the differences
    confirmed."""
    w = ow
    sc = _supervisor(w)
    doc, oid = _receipt(w, "WRC1", 5, 3)
    page = w.c.get(f"/web/receipts?warehouse={w.wh}&doc={doc.lower()}").text
    assert 'href="/web/receipts"' in page and f'id="receipt-{oid}"' in page and "Prijíma sa" in page
    assert f'id="receipt-{oid}"' not in w.c.get(f"/web/receipts?warehouse={w.wh}&view=closed").text

    page = sc.get(f"/web/receipts/{oid}").text
    line = re.search(r'<tr id="line-1".*?</tr>', page, re.S).group(0)
    assert "WRC1" in line and "-2" in line and "bg-rose-50" in line
    part = _part(w, oid)
    assert "Odoslať do ERP teraz" in page
    assert "Odoslať do ERP teraz" not in w.c.get(f"/web/receipts/{oid}").text      # the office does not send a part
    r = sc.post(f"/web/receipts/{oid}", data=_form(sc, page, action="part"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/receipts/{oid}?done=part")
    assert _part(w, oid).status == "queued"
    page = w.c.get(f"/web/receipts/{oid}").text
    row = re.search(rf'<tr id="part-{part.id}".*?</tr>', page, re.S).group(0)
    assert "Čaká na ERP" in row and "Jeho tovar sa nealokuje" in row and "Odoslať znova" not in row
    assert f'id="receipt-{oid}"' in w.c.get(f"/web/receipts?warehouse={w.wh}&view=unconfirmed").text

    _refuse(w, oid, "receipt.progress")
    page = w.c.get(f"/web/receipts/{oid}").text
    row = re.search(rf'<tr id="part-{part.id}".*?</tr>', page, re.S).group(0)
    assert "Odmietnutá v ERP" in row and "chýba cena" in row and "Odoslať znova" in row
    r = w.c.post(f"/web/receipts/{oid}", data=_form(w.c, page, action="resend", part=part.id))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/receipts/{oid}?done=resent")
    assert (_part(w, oid).status, _part(w, oid).send_no) == ("queued", 2)

    _refuse(w, oid, "receipt.progress", "sklad zamknutý")
    page = w.c.get(f"/web/receipts/{oid}").text
    r = w.c.post(f"/web/receipts/{oid}", data=_form(w.c, page, action="ack", part=part.id))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/receipts/{oid}?done=acked")
    assert _part(w, oid).status == "confirmed"
    assert _one(w, f"SELECT COUNT(*) AS n FROM {S}.lot WHERE receipt_part_id = %(p)s AND erp_confirmed_at IS NULL",
                p=part.id).n == 0
    assert f'id="receipt-{oid}"' not in w.c.get(f"/web/receipts?warehouse={w.wh}&view=unconfirmed").text

    page = w.c.get(f"/web/receipts/{oid}").text
    assert "Potvrdzujem rozdiely (riadkov: 1)" in page
    r = w.c.post(f"/web/receipts/{oid}", data=_form(w.c, page, action="close"))
    assert r.status_code == 409 and "rozdielom" in r.text                                  # not confirmed: refused
    assert _one(w, f"SELECT status FROM {S}.inbound_order WHERE id = %(o)s", o=oid).status == "receiving"
    r = w.c.post(f"/web/receipts/{oid}", data=_form(w.c, page, action="close", confirm="1"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/receipts/{oid}?done=closed")
    head = _one(w, f"SELECT status, discrepancies_confirmed_by FROM {S}.inbound_order WHERE id = %(o)s", o=oid)
    assert (head.status, head.discrepancies_confirmed_by) == ("closed", w.web.office)
    page = w.c.get(f"/web/receipts/{oid}?done=closed").text
    assert "Príjemka je uzavretá" in page and "Uzavrieť príjemku" not in page and "receipt.closed" in page
    assert f'id="receipt-{oid}"' in w.c.get(f"/web/receipts?warehouse={w.wh}&view=closed").text
    assert w.c.get("/web/receipts/987654321").status_code == 404


def test_erp_queue_requeue_resolve_and_a_receipt_part_on_its_receipt(ow):
    """A rejected receipt.closed holds nothing back on the receipt, the office puts it back into the queue (a second
    click is the same step) and then resolves it with a note; a given-up receipt part is decided on its receipt."""
    w = ow
    doc, oid = _receipt(w, "WRC2", 2, 2)
    w.do("close_receipt", ctx=w.clerk_ctx, order_id=oid)
    mid = _refuse(w, oid, "receipt.closed")
    page = w.c.get("/web/erp-queue").text
    row = re.search(rf'<tr id="outbox-{mid}".*?</tr>', page, re.S).group(0)
    assert 'href="/web/erp-queue"' in page and doc in row and "chýba cena" in row and "Späť do frontu" in row
    form = _form(w.c, page, message=mid, action="requeue")
    for _ in range(2):                                                   # a reload of the form: the same step
        r = w.c.post("/web/erp-queue", data=form)
        assert (r.status_code, r.headers["location"]) == (303, "/web/erp-queue?done=requeued")
    assert _one(w, f"SELECT status FROM {S}.outbox_message WHERE id = %(m)s", m=mid).status == "pending"
    assert f'id="outbox-{mid}"' in w.c.get("/web/erp-queue?view=waiting").text

    mid = _refuse(w, oid, "receipt.closed", "doklad uzavretý")
    page = w.c.get("/web/erp-queue").text
    r = w.c.post("/web/erp-queue", data=_form(w.c, page, message=mid, action="resolve", note=" "))
    assert r.status_code == 409 and "poznámk" in r.text
    r = w.c.post("/web/erp-queue", data=_form(w.c, page, message=mid, action="resolve", note="zaúčtované ručne"))
    assert (r.status_code, r.headers["location"]) == (303, "/web/erp-queue?done=resolved")
    done = w.c.get("/web/erp-queue?view=resolved").text
    row = re.search(rf'<tr id="outbox-{mid}".*?</tr>', done, re.S).group(0)
    assert "zaúčtované ručne" in row and "Kancelária Webová" in row
    assert f'id="outbox-{mid}"' not in w.c.get("/web/erp-queue").text

    # a receipt part given up after its attempts: decided on its receipt, the office may put it back or book it
    _, oid2 = _receipt(w, "WRC3", 4, 4)
    part = w.do("close_receipt_part", order_id=oid2)["part_id"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'dead', attempts = 8, last_error = 'timeout' "
                  "WHERE aggregate_kind = 'inbound_order' AND aggregate_id = %(o)s AND message_type = 'receipt.progress'",
                  {"o": oid2})
        dead = c.scalar(f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                        "AND aggregate_id = %(o)s AND message_type = 'receipt.progress'", {"o": oid2})
    page = w.c.get("/web/erp-queue").text
    row = re.search(rf'<tr id="outbox-{dead}".*?</tr>', page, re.S).group(0)
    assert f'href="/web/receipts/{oid2}#parts"' in row and "Späť do frontu" in row and "Vyriešené ručne" not in row
    rpage = w.c.get(f"/web/receipts/{oid2}").text
    prow = re.search(rf'<tr id="part-{part}".*?</tr>', rpage, re.S).group(0)
    assert "Vzdané" in prow and "Zaúčtované v ERP ručne" in prow
    r = w.c.post(f"/web/receipts/{oid2}", data=_form(w.c, rpage, action="ack", part=part))
    assert r.status_code == 303
    assert _one(w, f"SELECT status FROM {S}.outbox_message WHERE id = %(m)s", m=dead).status == "resolved"
    _drain(w)
