"""Receiving (4.1): scans into a lot of the open part, partial receipts to the ERP, confirmation, scan correction (Z12, Z35)."""
import json
import uuid
from datetime import timedelta

from .core import (S, D, NOW, DomainError, DBNOW, Msg, add_stock, effective, emit, find_tag, goods_target, insert, location, lock,
                   locked, move, new_status, no_erp, one, parse_tag, quantity, receipt_place, refuse_waiting_tag, require_role,
                   set_status, setting, take_stock, update)
from .db import Row

CONDITIONS = ("sellable", "damaged")

COMMANDS = ("receive", "correct_receipt", "close_receipt_part", "ack_receipt_part", "reject_receipt_part",
            "resend_receipt_part", "close_receipt", "reopen_receipt")


def _open_part(c, ctx, order_id):
    """The open part of a receipt (the receipt is locked by the caller); if there is none, the next one is created."""
    pid = c.scalar(f"SELECT id FROM {S}.receipt_part WHERE order_id = %(o)s AND status = 'open'", {"o": order_id})
    if pid is None:
        no = c.scalar(f"SELECT COALESCE(MAX(part_no), 0) + 1 FROM {S}.receipt_part WHERE order_id = %(o)s",
                      {"o": order_id})
        pid = insert(c, "receipt_part", dict(order_id=order_id, part_no=no))
        new_status(c, ctx, "receipt_part", pid, "open")
    return pid


def _line_status(line, received):
    if received <= 0:
        return "open"
    return "complete" if line.qty_expected == 0 or received >= line.qty_expected else "partial"


def _lock_order_line(c, inbound_line_id):
    order_id = one(c, f"SELECT order_id FROM {S}.inbound_line WHERE id = %(id)s", {"id": inbound_line_id},
                   Msg("Receipt line {id}", id=inbound_line_id)).order_id
    order = lock(c, "inbound_order", order_id, Msg("Receipt"))
    line = lock(c, "inbound_line", inbound_line_id, Msg("Receipt line"))
    return order, line


def damaged_hold(c, wh, name, label):
    """The hold code of damaged goods from the warehouse setting; if it is not in the code list yet, it is created."""
    code = setting(c, wh, name)
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code}):
        insert(c, "hold_code", dict(code=code, name=label), returning=False)
    return code


def require_quarantine(c, location_id):
    eff = effective(c, location_id)
    if eff.effective_kind != "quarantine":
        raise DomainError("quarantine_required", "Damaged goods belong in quarantine, not on {code}", code=eff.code)


def receive(c, ctx, *, inbound_line_id, qty, location_id=None, fifo_date=None, best_before=None, tag_code=None,
            condition="sellable", adopt=False):
    """A receiving scan onto a location (or into a tag on it). Lot = line × open part (Z35); until the ERP
    confirms the part, the stock is not allocated. A hold only if the receipt asks for it (N21). Damaged goods (Z67)
    are received only into quarantine, held, as their own lot; the ERP learns the number of damaged ones.
    Without location_id onto the receipt location of the warehouse (Z92)."""
    q = quantity(qty)
    if condition not in CONDITIONS:
        raise DomainError("bad_condition", "The goods condition is {allowed}, not {condition}",
                          allowed=" or ".join(CONDITIONS), condition=condition)
    order, line = _lock_order_line(c, inbound_line_id)
    if order.kind == "customer_return":
        raise DomainError("return_details_required",
                          "Return {doc} is received with a reason and the goods condition (receive_return)", doc=order.erp_doc_no)
    hold, damaged = order.hold_on_receipt, condition == "damaged"
    if damaged:
        hold = damaged_hold(c, order.warehouse_id, "receipt_damaged_hold", "Damaged goods at receipt")
    r = receive_line(c, ctx, order, line, q, location_id, fifo_date=fifo_date, best_before=best_before,
                     tag_code=tag_code, hold=hold, damaged=damaged, adopt=bool(adopt))
    return {**r, "condition": condition}


def check_receivable(order, line=None):
    if order.status not in ("expected", "receiving", "received"):
        raise DomainError("bad_state", "Receipt {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    if line is not None and line.status not in ("open", "partial", "complete"):
        raise DomainError("bad_state", "Line {no} is {status}: {error}", no=line.line_no, status=line.status,
                          error=line.error_text or "")


def receive_line(c, ctx, order, line, q, location_id, *, fifo_date, tag_code, hold, loc=None, best_before=None,
                 damaged=False, confirm=True, adopt=False):
    """Receiving q onto a line (receipt and line locked by the caller) with the given hold. confirm=False: the part of
    a warehouse without an ERP is confirmed by the caller itself after the last line (Z70). adopt = a foreign code
    confirmed as a new label (A3)."""
    check_receivable(order, line)
    loc = loc or location(c, receipt_place(c, order.warehouse_id, location_id))
    if loc.kind == "tag":
        raise DomainError("bad_location", "Location {code} is a tag — goods are received onto a location (with a tag)",
                          code=loc.code)
    goods_target(c, loc, order.warehouse_id)
    target = loc.id
    tag_id = None
    tag = None
    if tag_code:
        code = parse_tag(c, tag_code, ctx, order.warehouse_id, adopt=adopt)
        tag = find_tag(c, code)
    if damaged:     # Z67: quarantine where the goods really end up — an existing tag may lie on the ramp
        require_quarantine(c, tag.id if tag is not None else loc.id)
    if tag_code:
        if tag is None:
            refuse_waiting_tag(c, code)
            tag_id = insert(c, "location", dict(warehouse_id=order.warehouse_id, code=code, kind="tag",
                                                parent_id=loc.id, parent_kind=loc.kind, tag_item_id=line.item_id))
        else:
            if tag.tag_item_id != line.item_id:
                raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code)
            goods_target(c, tag, order.warehouse_id)   # U15: the tag lies elsewhere than the scanned location
            tag_id = tag.id
        target = tag_id

    set_status(c, ctx, "inbound_order", order.id, order.status, "receiving")
    part_id = _open_part(c, ctx, order.id)
    # lot = line × part × use-by date (P1) × damaged (Z67): another date on the package in the same delivery
    # is another lot, damaged pieces too
    lot_id = c.scalar(f"SELECT id FROM {S}.lot WHERE inbound_line_id = %(l)s AND receipt_part_id = %(p)s "
                      "AND (best_before = %(bb)s OR (best_before IS NULL AND %(bb)s IS NULL)) AND damaged = %(d)s",
                      {"l": line.id, "p": part_id, "bb": best_before, "d": damaged})
    if lot_id is None:
        vals = dict(item_id=line.item_id, inbound_line_id=line.id, receipt_part_id=part_id, best_before=best_before,
                    damaged=damaged)
        if fifo_date is not None:
            vals["fifo_date"] = fifo_date
        lot_id = insert(c, "lot", vals)
    stock_id = add_stock(c, ctx, order.warehouse_id, line.item_id, lot_id, q, location_id=target, hold=hold)
    received = line.qty_received + q
    update(c, "inbound_line", line.id, {"qty_received": received})
    to = _line_status(line, received)
    set_status(c, ctx, "inbound_line", line.id, line.status, to)
    move(c, ctx, "receipt", order.warehouse_id, line.item_id, lot_id, q, to_location_id=target, to_hold=hold,
         inbound_line_id=line.id, receipt_part_id=part_id, stock_to_id=stock_id)
    if confirm:
        confirm_now(c, ctx, order, part_id)
    return {"stock_id": stock_id, "lot_id": lot_id, "part_id": part_id, "tag_id": tag_id, "qty_received": received,
            "line_status": to, "hold": hold}


def correct_receipt(c, ctx, *, stock_id, qty, reason):
    """E9: correcting a typo at receiving while the receipt is open — a negative movement, goes into the next part."""
    q = quantity(qty)
    if not reason:
        raise DomainError("reason_required", "A receiving correction needs a reason")
    st = one(c, f"SELECT s.*, l.inbound_line_id FROM {S}.stock s JOIN {S}.lot l ON l.id = s.lot_id "
                "WHERE s.id = %(id)s", {"id": stock_id}, Msg("Stock {id}", id=stock_id))
    if st.inbound_line_id is None or st.location_id is None:
        raise DomainError("bad_source", "The stock does not come from receiving or is not on a location")
    order, line = _lock_order_line(c, st.inbound_line_id)
    if order.status not in ("receiving", "received"):
        raise DomainError("bad_state", "Receipt {doc} is {status} — a correction only by a count", doc=order.erp_doc_no,
                          status=order.status)
    if q > line.qty_received:
        raise DomainError("bad_qty", "The line has {qty} received", qty=line.qty_received)
    part_id = _open_part(c, ctx, order.id)
    take_stock(c, st.id, q)
    received = line.qty_received - q
    update(c, "inbound_line", line.id, {"qty_received": received})
    set_status(c, ctx, "inbound_line", line.id, line.status, _line_status(line, received))
    move(c, ctx, "unreceive", order.warehouse_id, st.item_id, st.lot_id, q, from_location_id=st.location_id,
         from_hold=st.hold_code, inbound_line_id=line.id, receipt_part_id=part_id, stock_from_id=st.id,
         reason_code=str(reason)[:20])
    confirm_now(c, ctx, order, part_id)
    return {"part_id": part_id, "qty_received": received}


def confirm_now(c, ctx, order, part_id):
    """Z70: a warehouse without an ERP (adapter none) has nobody to confirm a part — a scan is a confirmed part at once and the goods
    can be allocated and issued at once."""
    if no_erp(c, order.erp_system_id):
        _queue_part(c, ctx, order, part_id)
        ack_receipt_part(c, ctx, part_id=part_id)


_SIGNED = "CASE WHEN m.kind = 'receipt' THEN m.qty ELSE -m.qty END"
_DAMAGED = f"SUM(CASE WHEN lt.damaged = %(yes)s THEN {_SIGNED} ELSE 0 END)"


def _part_lines(c, part_id):
    return c.all(f"""
SELECT l.line_no, l.erp_line_id, l.erp_item_code, l.return_reason, l.return_condition,
       SUM({_SIGNED}) AS qty, {_DAMAGED} AS damaged
  FROM {S}.stock_movement m JOIN {S}.inbound_line l ON l.id = m.inbound_line_id JOIN {S}.lot lt ON lt.id = m.lot_id
 WHERE m.receipt_part_id = %(p)s AND m.kind IN ('receipt', 'unreceive')
 GROUP BY l.erp_line_id, l.erp_item_code, l.line_no, l.return_reason, l.return_condition
 ORDER BY l.line_no""", {"p": part_id, "yes": True})


def _damaged_by_line(c, order_id):
    """Z67: damaged pieces received onto the lines of a receipt (after scan corrections)."""
    return {r.id: D(r.damaged) for r in c.all(f"""
SELECT l.id, {_DAMAGED} AS damaged
  FROM {S}.stock_movement m JOIN {S}.inbound_line l ON l.id = m.inbound_line_id JOIN {S}.lot lt ON lt.id = m.lot_id
 WHERE l.order_id = %(o)s AND m.kind IN ('receipt', 'unreceive')
 GROUP BY l.id""", {"o": order_id, "yes": True})}


def _doc_head(order):
    """Header of a receiving message; a return also carries the origin of the document (Z40: origin wms = the ERP does not know the document)."""
    head = {"erp_doc_id": order.erp_doc_id}
    if order.kind == "customer_return":
        head.update(kind=order.kind, origin=order.origin, erp_doc_no=order.erp_doc_no, orig_doc_no=order.orig_doc_no)
    return head


def _line_out(order, r, damaged=0, **values):
    out = {"erp_line_id": r.erp_line_id, **values}
    if damaged:                         # Z67: only when something came damaged on the line
        out["damaged"] = D(damaged)
    if order.kind == "customer_return":
        out.update(line_no=r.line_no, erp_item_code=r.erp_item_code, return_reason=r.return_reason,
                   return_condition=r.return_condition)
    return out


def _key(part_id, send_no):
    """The key of a sending; the random end keeps it unique after a restore from a backup (core.emit, review v20 B4)."""
    return f"receipt_part:{part_id}:{send_no}:{uuid.uuid4().hex[:12]}"


def _is_key(key, part_id, send_no):
    start = f"receipt_part:{part_id}:{send_no}"
    return key is not None and (key == start or key.startswith(start + ":"))         # without the end: written before B4


def _part_message(c, part):
    """The locked message receipt.progress of the current sending of a part (lock order: receipt, part, message)."""
    mid = next((r.id for r in c.all(f"SELECT id, idempotency_key FROM {S}.outbox_message WHERE aggregate_kind = "
                                    "'inbound_order' AND aggregate_id = %(o)s AND message_type = 'receipt.progress'",
                                    {"o": part.order_id}) if _is_key(r.idempotency_key, part.id, part.send_no)), None)
    return None if mid is None else lock(c, "outbox_message", mid, Msg("Message"))


def _reject_message(c, part, reason):
    """A rejected part = a rejected message that blocks further messages of the receipt and receipt.closed (O2, K5, K18)."""
    m = _part_message(c, part)
    if m is not None and m.status != "rejected":
        update(c, "outbox_message", m.id, {"status": "rejected", "last_error": str(reason)[:2000], "lease_token": None})


def _emit_part(c, order, part_id, send_no, **extra):
    """receipt.progress: the stock in the ERP goes up by the received quantity (a scan correction is negative). The message belongs to the
    receipt, not the part, so receipt.closed does not overtake the last part (K18). send_no = number of the sending: the ERP confirms the
    part with it (version of the message receipt_part/ack|nack) and recognizes a repeat by the key receipt_part:<id>:<send_no>:<random> (K6, K25)."""
    lines = _part_lines(c, part_id)
    emit(c, order.erp_system_id, "receipt.progress", "inbound_order", order.id,
         {**_doc_head(order), "part_id": part_id, "send_no": send_no, **extra,
          "lines": [_line_out(order, r, r.damaged, erp_item_code=r.erp_item_code, qty=D(r.qty)) for r in lines]},
         stock_effect=[(r.erp_item_code, r.qty) for r in lines],
         idempotency_key=_key(part_id, send_no))


def _queue_part(c, ctx, order, part_id):
    set_status(c, ctx, "receipt_part", part_id, "open", "queued", extra={"queued_at": DBNOW})
    _emit_part(c, order, part_id, 1)


def close_receipt_part(c, ctx, *, order_id):
    """Z35: at the set interval (receipt_part_min, the scheduler) or by hand — everything received since the previous part goes to the ERP as one message."""
    order = lock(c, "inbound_order", order_id, Msg("Receipt"))
    rows = locked(c, "receipt_part", "order_id = %(o)s AND status = 'open'", {"o": order.id})
    if not rows:
        return {"order_id": order.id, "part_id": None}
    _queue_part(c, ctx, order, rows[0].id)
    return {"order_id": order.id, "part_id": rows[0].id}


def due_parts(c, wh, now):
    """Receipts whose open part waits longer than receipt_part_min (the scheduler sends it); a part whose scans were all
    taken back has nothing to send."""
    minutes = int(setting(c, wh, "receipt_part_min"))
    if minutes == 0:
        return []
    return c.column(f"""
SELECT o.id FROM {S}.receipt_part rp JOIN {S}.inbound_order o ON o.id = rp.order_id
 WHERE rp.status = 'open' AND o.warehouse_id = %(w)s AND o.status IN ('receiving', 'received') AND rp.created_at < %(t)s
   AND EXISTS (SELECT m.inbound_line_id FROM {S}.stock_movement m WHERE m.receipt_part_id = rp.id
                  AND m.kind IN ('receipt', 'unreceive') GROUP BY m.inbound_line_id HAVING SUM({_SIGNED}) <> 0)
 ORDER BY o.id""", {"w": wh, "t": now - timedelta(minutes=minutes)})


def _lock_part(c, part_id):
    order_id = one(c, f"SELECT order_id FROM {S}.receipt_part WHERE id = %(id)s", {"id": part_id},
                   Msg("Receipt part {id}", id=part_id)).order_id
    order = lock(c, "inbound_order", order_id, Msg("Receipt"))
    return order, lock(c, "receipt_part", part_id, Msg("Receipt part"))


def _stale(part, send_no):
    """An answer of the ERP to an older sending of a part (K25) is not applied; to a sending that has not happened yet it is an error."""
    if send_no is None:
        return False
    if int(send_no) > part.send_no:
        raise DomainError("bad_payload", "Receipt part {id} was sent {n}×, not {send_no}×", id=part.id, n=part.send_no,
                          send_no=send_no)
    return int(send_no) < part.send_no


def ack_receipt_part(c, ctx, *, part_id, send_no=None):
    """receipt.progress.ack from the ERP: the lots of the part can be allocated — exactly the confirmed pieces, wherever they lie.
    A repeated confirmation changes nothing. A rejected part is confirmed by the office when it booked the receipt in the ERP manually (O2):
    its rejected message is closed as resolved and releases further messages of the receipt."""
    order, part = _lock_part(c, part_id)
    if _stale(part, send_no):
        return {"part_id": part.id, "status": part.status, "stale": True, "send_no": part.send_no}
    # M8: a rejected and a dead message of the part is closed as resolved — otherwise it would block receipt.closed forever
    # and the only way would be requeue, i.e. a second booking in the ERP
    m = _part_message(c, part) if part.status in ("queued", "rejected", "confirmed") else None
    if m is not None and m.status in ("rejected", "dead"):
        update(c, "outbox_message", m.id, {"status": "resolved", "resolved_by": ctx.user_id, "lease_token": None,
                                           "resolved_note": f"Receipt part confirmed (the message was {m.status})"})
    if part.status == "confirmed":
        return {"part_id": part.id, "status": "confirmed", "already": True}
    set_status(c, ctx, "receipt_part", part.id, part.status, "confirmed", extra={"confirmed_at": DBNOW})
    n = c.execute(f"UPDATE {S}.lot SET erp_confirmed_at = {NOW[c.dialect]} "
                  "WHERE receipt_part_id = %(p)s AND erp_confirmed_at IS NULL", {"p": part.id})
    from .outbound import refill_short
    items = c.column(f"SELECT DISTINCT item_id FROM {S}.lot WHERE receipt_part_id = %(p)s", {"p": part.id})
    refilled = refill_short(c, ctx, order.warehouse_id, items)
    return {"part_id": part.id, "status": "confirmed", "lots": n, "refilled": refilled}


def reject_receipt_part(c, ctx, *, part_id, reason, send_no=None):
    """Rejecting a part (K6): with send_no = the ERP's answer to the current sending the ERP got; without send_no only
    withdrawing a message the ERP has not got yet. Otherwise resend would send the same receipt to the ERP a second time."""
    order, part = _lock_part(c, part_id)
    if _stale(part, send_no):
        return {"part_id": part.id, "status": part.status, "stale": True, "send_no": part.send_no}
    m = _part_message(c, part) if part.status == "queued" else None
    if m is not None:
        seen = m.handed_at is not None or m.status in ("sent", "acked", "dead")
        if send_no is None and seen:
            raise DomainError("bad_state", "The ERP already got receipt part {id} — only the ERP's answer to sending {n} "
                              "can reject it", id=part.id, n=part.send_no)
        if send_no is not None and not seen:
            raise DomainError("bad_state", "The ERP has not got sending {send_no} of receipt part {id} yet", send_no=send_no,
                              id=part.id)
    set_status(c, ctx, "receipt_part", part.id, part.status, "rejected", reason)
    _reject_message(c, part, reason)
    return {"part_id": part.id, "status": "rejected"}


def nack_part_message(c, ctx, erp_system_id, message_id, error, lease_token, check_lease):
    """An outbox nack without repeating on receipt.progress = rejecting a part (one channel with the inbox receipt_part/nack)."""
    head = one(c, f"SELECT aggregate_id, payload FROM {S}.outbox_message WHERE id = %(id)s AND erp_system_id = %(e)s",
               {"id": int(message_id), "e": erp_system_id}, Msg("Message {id}", id=message_id))
    lock(c, "inbound_order", head.aggregate_id, Msg("Receipt"))
    payload = head.payload if isinstance(head.payload, dict) else json.loads(head.payload)
    part = lock(c, "receipt_part", payload["part_id"], Msg("Receipt part"))
    m = lock(c, "outbox_message", int(message_id), Msg("Message"))
    check_lease(m, lease_token)
    if _is_key(m.idempotency_key, part.id, part.send_no) and part.status != "rejected":
        reject_receipt_part(c, ctx, part_id=part.id, reason=error, send_no=part.send_no)
    else:
        update(c, "outbox_message", m.id, {"status": "rejected", "last_error": str(error)[:2000], "lease_token": None})
    return {"id": m.id, "status": "rejected", "retry_in_s": None, "part_id": part.id}


def resend_receipt_part(c, ctx, *, part_id):
    """Sending a rejected part again with the same part ID (E9). Only from rejected and only the office/supervisor (K6):
    the ERP has not seen the part in the queue yet, another message would book the receipt again."""
    require_role(c, ctx, "office", "supervisor")
    order, part = _lock_part(c, part_id)
    if part.status != "rejected":
        raise DomainError("bad_state", "Receipt part {id} is {status} — only a rejected one is sent again", id=part.id,
                          status=part.status)
    m = _part_message(c, part)
    send_no = part.send_no + 1
    set_status(c, ctx, "receipt_part", part.id, part.status, "queued", extra={"send_no": send_no})
    if m is None:
        _emit_part(c, order, part.id, send_no, resent=True)
    else:       # the same message (the same seq) goes again — receipt.closed does not overtake it (K18, O2)
        payload = m.payload if isinstance(m.payload, dict) else json.loads(m.payload)
        update(c, "outbox_message", m.id, {"status": "pending", "attempts": 0, "last_error": None, "lease_token": None,
                                           "handed_at": None, "next_attempt_at": DBNOW, "idempotency_key": _key(part.id, send_no),
                                           "payload": json.dumps({**payload, "send_no": send_no, "resent": True})})
    return {"part_id": part.id, "status": "queued", "send_no": send_no}


def close_receipt(c, ctx, *, order_id, confirm_discrepancies=False):
    """Closing a receipt: sends the last part and receipt.closed with the differences; the differences must be confirmed.
    One where nothing came (the truck did not arrive) is closed by the office or the supervisor: the ERP gets receipt.closed
    with zeros and has its document back (v21)."""
    order = lock(c, "inbound_order", order_id, Msg("Receipt"))
    untouched = order.status == "expected" and order.origin != "wms"
    if untouched:
        require_role(c, ctx, "office", "supervisor")
    elif order.status not in ("receiving", "received"):
        raise DomainError("bad_state", "Receipt {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    lines = c.all(f"SELECT * FROM {S}.inbound_line WHERE order_id = %(o)s ORDER BY line_no", {"o": order.id})
    diff = _discrepancies(order, lines)
    if diff and not confirm_discrepancies:
        raise DomainError("discrepancies", "The receipt has {n} lines with a difference — they must be confirmed", n=len(diff),
                          data={"lines": [{"line_no": ln.line_no, "expected": ln.qty_expected,
                                           "received": ln.qty_received} for ln in diff]})
    rows = locked(c, "receipt_part", "order_id = %(o)s AND status = 'open'", {"o": order.id})
    if rows:
        _queue_part(c, ctx, order, rows[0].id)
    if untouched:
        set_status(c, ctx, "inbound_order", order.id, "expected", "receiving")
        order = Row(order, status="receiving")
    set_status(c, ctx, "inbound_order", order.id, order.status, "received")
    set_status(c, ctx, "inbound_order", order.id, "received", "closed",
               extra={"discrepancies_confirmed_by": ctx.user_id, "discrepancies_confirmed_at": DBNOW}
               if diff else None)
    damaged = _damaged_by_line(c, order.id)
    emit(c, order.erp_system_id, "receipt.closed", "inbound_order", order.id,
         {**_doc_head(order),
          "lines": [_line_out(order, ln, damaged.get(ln.id, 0), expected=ln.qty_expected, received=ln.qty_received,
                              status=ln.status, error=ln.error_text) for ln in lines]})
    return {"order_id": order.id, "status": "closed", "discrepancies": len(diff)}


def reopen_receipt(c, ctx, *, order_id, reason):
    """A receipt closed by mistake is received on again (review v20 A13) while the ERP has not taken receipt.closed: the
    message is taken back and the next closing sends a new one. Parts sent meanwhile stay — their goods did come."""
    require_role(c, ctx, "office", "supervisor")
    reason = str(reason or "").strip()
    if not reason:
        raise DomainError("reason_required", "Write why the receipt is opened again")
    order = lock(c, "inbound_order", order_id, Msg("Receipt"))
    if order.status != "closed":
        raise DomainError("bad_state", "Receipt {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    if order.origin == "wms" and order.kind == "purchase":          # Z71: received and closed in one step
        raise DomainError("bad_state", "Receipt {doc} was received without a document — receive the rest with a new one",
                          doc=order.erp_doc_no)
    mid = c.scalar(f"SELECT MAX(id) FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                   "AND aggregate_id = %(o)s AND message_type = 'receipt.closed'", {"o": order.id})
    if mid is not None:
        m = lock(c, "outbox_message", mid, Msg("Message"))
        if m.status != "pending" or m.handed_at is not None:
            raise DomainError("bad_state", "The ERP already took the closed receipt {doc} — the rest needs a new document "
                              "from the ERP", doc=order.erp_doc_no)
        update(c, "outbox_message", m.id, {"status": "resolved", "resolved_by": ctx.user_id,
                                           "resolved_note": f"Receipt opened again: {reason}"[:500]})
    set_status(c, ctx, "inbound_order", order.id, "closed", "receiving", reason[:500],
               extra={"discrepancies_confirmed_by": None, "discrepancies_confirmed_at": None})
    return {"order_id": order.id, "status": "receiving"}


def _discrepancies(order, lines):
    """Lines with a difference against the document. A return (Z40): a piece in another condition or with another reason is a separate
    line, therefore the sum per item is compared; a return created in the warehouse has nothing to compare with."""
    live = [ln for ln in lines if ln.status not in ("error", "cancelled")]
    if order.kind != "customer_return":
        return [ln for ln in live if ln.qty_received != ln.qty_expected]
    if order.origin == "wms":
        return []
    by_item = {}
    for ln in live:
        e, r = by_item.get(ln.item_id, (0, 0))
        by_item[ln.item_id] = (e + ln.qty_expected, r + ln.qty_received)
    bad = {i for i, (e, r) in by_item.items() if e != r}
    return [ln for ln in live if ln.item_id in bad]
