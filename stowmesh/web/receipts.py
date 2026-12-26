"""Receipts on the web (review v19 #2 B3.2): the list, the detail with its lines against the document and its parts sent
to the ERP, closing a receipt with its differences confirmed, sending the open part now, and the parts the ERP has not
confirmed. An unconfirmed part holds its goods: they lie on the shelf but are not allocated until the ERP confirms
the part (or the office confirms it when it booked the receipt in the ERP manually).

Writing goes only through the domain commands (close_receipt, close_receipt_part, resend_receipt_part,
ack_receipt_part) with the permissions of the API; every form has its own step ID (orders.py).
"""
import json
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.documents import INBOUND, INBOUND_JOIN, INBOUND_SUMS
from ..api.reads import LIMIT, TOP
from ..core import S
from ..db import Row
from ..i18n import Msg
from ..receipt import _discrepancies
from . import csrf_ok, current_user, env, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .reports import _int, own, warehouses, wh_where, zone_of

LIST_MAX = 500
RECEIPT_STATUS = {"expected": Msg("Expected"), "receiving": Msg("Being received"), "received": Msg("Received"),
                  "closed": Msg("Closed"), "cancelled": Msg("Cancelled")}
RECEIPT_KIND = {"purchase": Msg("Purchase"), "customer_return": Msg("Customer return"),
                "transfer_in": Msg("Transfer in")}
RECEIPT_LINE = {"open": Msg("line\x04Open"), "partial": Msg("Partly received"), "complete": Msg("Received in full"),
                "error": Msg("Error"), "cancelled": Msg("line\x04Cancelled")}
PART_STATUS = {"open": Msg("Being received"), "queued": Msg("Waiting for the ERP"),
               "confirmed": Msg("Confirmed by the ERP"), "rejected": Msg("Rejected by the ERP")}
MESSAGE_STATUS = {"pending": Msg("Waiting to be sent"), "sent": Msg("Handed to the ERP"), "acked": Msg("Processed"),
                  "rejected": Msg("outbox\x04rejected"), "dead": Msg("Given up"), "resolved": Msg("Resolved manually")}
VIEWS = {"open": Msg("Open"), "unconfirmed": Msg("With parts not confirmed by the ERP"),
         "closed": Msg("Closed and cancelled"), "all": Msg("All")}
DONE = {"closed": Msg("The receipt is closed — its differences went to the ERP."),
        "reopened": Msg("The receipt is open again — receive the rest and close it."),
        "part": Msg("The part is sent to the ERP."),
        "resent": Msg("The part is sent to the ERP again with the same part ID."),
        "acked": Msg("The part is confirmed — its goods can be allocated.")}

env.globals.update(receipt_status=RECEIPT_STATUS, receipt_kind=RECEIPT_KIND, receipt_line=RECEIPT_LINE,
                   part_status=PART_STATUS,
                   message_status=MESSAGE_STATUS)

_WAITING = f"(SELECT COUNT(*) FROM {S}.receipt_part rp WHERE rp.order_id = o.id AND rp.status IN ('queued', 'rejected'))"
_REJECTED = f"(SELECT COUNT(*) FROM {S}.receipt_part rp WHERE rp.order_id = o.id AND rp.status = 'rejected')"


def _list(c, me, view, wh, doc):
    p, where = {"limit": LIST_MAX}, []
    if view == "open":
        where.append("o.status IN ('expected', 'receiving', 'received')")
    elif view == "closed":
        where.append("o.status IN ('closed', 'cancelled')")
    elif view == "unconfirmed":
        where.append(f"{_WAITING} > 0")
    if cond := wh_where(me, "o.warehouse_id", wh, p):
        where.append(cond)
    if doc:
        where.append("UPPER(o.erp_doc_no) LIKE %(doc)s")
        p["doc"] = f"%{doc.upper()}%"
    return c.all(f"""
SELECT {TOP[c.dialect]} {INBOUND}, {INBOUND_SUMS}, {_WAITING} AS parts_waiting, {_REJECTED} AS parts_rejected
  FROM {S}.inbound_order o {INBOUND_JOIN}
 {'WHERE ' + ' AND '.join(where) if where else ''}
 ORDER BY o.id DESC {LIMIT[c.dialect]}""", p)


@router.get("/receipts")
def receipts_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    view = q.get("view") if q.get("view") in VIEWS else "open"
    doc = (q.get("doc") or "").strip()[:40]
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        wh = _int(q.get("warehouse"))
        wh = wh if wh in {w.id for w in whs} else None
        rows = _list(c, me, view, wh, doc)
    return render(request, "receipts.html", me=me, whs=whs, wh=wh, rows=rows, view=view, views=VIEWS, doc=doc,
                  tz=zone_of(whs, wh), cut=LIST_MAX if len(rows) == LIST_MAX else 0)


def _can_reopen(head, messages):
    """The same rule as receipt.reopen_receipt (which decides): closed and the ERP has not taken receipt.closed."""
    if head.status != "closed" or (head.origin == "wms" and head.kind == "purchase"):
        return False
    last = next((m for m in reversed(messages) if m.message_type == "receipt.closed"), None)
    return last is None or (last.status == "pending" and last.handed_at is None)


def _detail(request, me, order_id, status=200, errors=None):
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {INBOUND}, {INBOUND_SUMS} FROM {S}.inbound_order o {INBOUND_JOIN} WHERE o.id = %(o)s",
                     {"o": order_id})
        if head is None or not own(me, head.warehouse_id):
            return render(request, "notfound.html", 404, me=me, what=Msg("Receipt {id} does not exist.", id=order_id))
        lines = c.all(f"""
SELECT l.id, l.line_no, l.erp_item_code, l.item_id, i.sku, i.name AS item_name, i.uom, l.qty_expected, l.qty_received,
       l.status, l.error_text, l.return_reason, l.return_condition
  FROM {S}.inbound_line l LEFT JOIN {S}.item i ON i.id = l.item_id
 WHERE l.order_id = %(o)s ORDER BY l.line_no""", {"o": order_id})
        parts = c.all(f"""
SELECT rp.id, rp.part_no, rp.status, rp.send_no, rp.cancel_reason, rp.created_at, rp.queued_at, rp.confirmed_at,
       COALESCE(q.qty, 0) AS qty
  FROM {S}.receipt_part rp
  LEFT JOIN (SELECT m.receipt_part_id, SUM(CASE WHEN m.kind = 'receipt' THEN m.qty ELSE -m.qty END) AS qty
               FROM {S}.stock_movement m JOIN {S}.receipt_part x ON x.id = m.receipt_part_id
              WHERE x.order_id = %(o)s AND m.kind IN ('receipt', 'unreceive')
              GROUP BY m.receipt_part_id) q ON q.receipt_part_id = rp.id
 WHERE rp.order_id = %(o)s ORDER BY rp.part_no""", {"o": order_id})
        messages = c.all(f"""
SELECT m.id, m.message_type, m.seq, m.status, m.attempts, m.last_error, m.created_at, m.handed_at, m.payload, m.resolved_note
  FROM {S}.outbox_message m
 WHERE m.aggregate_kind = 'inbound_order' AND m.aggregate_id = %(o)s ORDER BY m.seq""", {"o": order_id})
        whs = warehouses(c, me)
    diff = {ln.id for ln in _discrepancies(head, lines)}
    by_part = {}
    for m in messages:
        payload = m.payload if isinstance(m.payload, dict) else json.loads(m.payload)
        if m.message_type == "receipt.progress":
            by_part[payload.get("part_id")] = m           # the latest sending of the part (one message per part)
    parts = [Row(r, message=by_part.get(r.id)) for r in parts]
    return render(request, "receipt.html", status, me=me, o=head, lines=lines, diff=diff, parts=parts,
                  messages=messages, tz=zone_of(whs, head.warehouse_id), errors=errors or [],
                  step=str(uuid.uuid4()), untouched=head.status == "expected" and head.origin != "wms",
                  open_=head.status in ("receiving", "received") or (head.status == "expected" and head.origin != "wms"),
                  can_reopen=can(me, "reopen_receipt") and _can_reopen(head, messages),
                  can_close=can(me, "close_receipt"), can_part=can(me, "close_receipt_part"),
                  can_resend=can(me, "resend_receipt_part"), can_ack=can(me, "ack_receipt_part"),
                  done=DONE.get(request.query_params.get("done")))


@router.get("/receipts/{order_id}")
def receipt_page(order_id: int, request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _detail(request, me, order_id)


def _act(request, me, order_id, form):
    step, action, part = form.get("step"), form.get("action"), _int(form.get("part")) or 0
    if action == "close":
        _, err = do(request, me, "close_receipt", step, order_id=order_id,
                    confirm_discrepancies=form.get("confirm") == "1")
        done = "closed"
    elif action == "reopen":
        _, err = do(request, me, "reopen_receipt", step, order_id=order_id, reason=form.get("reason") or "")
        done = "reopened"
    elif action == "part":
        _, err = do(request, me, "close_receipt_part", step, order_id=order_id)
        done = "part"
    elif action == "resend":
        _, err = do(request, me, "resend_receipt_part", step, part_id=part)
        done = "resent"
    elif action == "ack":
        _, err = do(request, me, "ack_receipt_part", step, part_id=part)
        done = "acked"
    else:
        err, done = Msg("Unknown step."), None
    if err:
        return _detail(request, me, order_id, 409, [err])
    return back(f"/web/receipts/{order_id}", done)


@router.post("/receipts/{order_id}")
async def receipt_action(order_id: int, request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_detail, request, me, order_id, 400, [EXPIRED])
    return await run_in_threadpool(_act, request, me, order_id, form)
