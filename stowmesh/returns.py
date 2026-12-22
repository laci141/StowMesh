"""Customer returns (Z40): by a document from the ERP and without one — then the warehouse worker creates the return on the scanner.

Every returned piece has a reason (code list return_reason) and a goods condition (sellable / damaged). A return line has one
reason and one condition: a piece with another reason or in another condition goes to another line of the same item (without a line
in the ERP, expected 0). Damaged goods may go only to a location of kind quarantine and are held (return_damaged_hold),
so they are not allocated. A return without a document can be switched off in the warehouse (returns_unannounced = 0).

The result goes to the ERP like every receipt (receipt.progress, receipt.closed), in addition with the origin of the document, the original
customer document, reason and condition. What becomes of it in the ERP (credit note, receipt, nothing) is decided by the ERP adapter
by what its ERP supports — Stowmesh assumes nothing about the ERP.
"""
from uuid import uuid4

from .core import (S, DomainError, Msg, insert, lock, locked, new_status, normalize_code, quantity, set_status,
                   setting, update)
from .receipt import CONDITIONS, check_receivable, damaged_hold, receive_line, require_quarantine

COMMANDS = ("upsert_return_reason", "create_return", "receive_return", "cancel_return")


def upsert_return_reason(c, ctx, *, code, name):
    """A return reason into the code list (creates or renames)."""
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_reason", "A return reason needs a code (1–20 characters) and a name")
    if c.execute(f"UPDATE {S}.return_reason SET name = %(n)s WHERE code = %(c)s", {"c": code, "n": name[:200]}):
        return {"code": code, "created": False}
    insert(c, "return_reason", dict(code=code, name=name[:200]), returning=False)
    return {"code": code, "created": True}


def _only(c, table, what):
    ids = c.column(f"SELECT id FROM {S}.{table} ORDER BY id")
    if len(ids) != 1:
        raise DomainError(f"{table}_required", "There are more {what} — it must be given which one the return belongs to", what=what)
    return ids[0]


def create_return(c, ctx, *, warehouse_id=None, erp_system_id=None, orig_doc_no=None):
    """A return without an ERP document (the customer brought goods, a parcel without notice). orig_doc_no = the original invoice
    or order, if the worker has it. Without warehouse_id / erp_system_id = the only warehouse / ERP system."""
    warehouse_id = warehouse_id or _only(c, "warehouse", Msg("warehouses"))
    erp_system_id = erp_system_id or _only(c, "erp_system", Msg("ERP systems"))
    if setting(c, warehouse_id, "returns_unannounced") != "1":
        raise DomainError("returns_disabled", "Returns without an ERP document are switched off in this warehouse")
    orig = normalize_code(orig_doc_no)[:40] if orig_doc_no and str(orig_doc_no).strip() else None
    tmp = uuid4().hex
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id, erp_doc_id=tmp,
                                          erp_doc_no=tmp, kind="customer_return", origin="wms", orig_doc_no=orig))
    no = f"VR{oid}"
    update(c, "inbound_order", oid, {"erp_doc_id": f"WMS-{no}", "erp_doc_no": no})
    new_status(c, ctx, "inbound_order", oid, "expected")
    return {"order_id": oid, "erp_doc_no": no, "orig_doc_no": orig}


def cancel_return(c, ctx, *, order_id):
    """Cancelling a return created in the warehouse on which nothing was received (opened by mistake, the customer left).
    The ERP does not know about it, so nothing goes to the outbox. A return from the ERP is cancelled by the ERP, a received one must be closed."""
    order = lock(c, "inbound_order", order_id, Msg("Return"))
    if order.kind != "customer_return" or order.origin != "wms":
        raise DomainError("bad_state", "Document {doc} is not a return created in the warehouse", doc=order.erp_doc_no)
    if order.status != "expected":
        raise DomainError("bad_state", "Goods were already received on return {doc} — it must be closed", doc=order.erp_doc_no)
    set_status(c, ctx, "inbound_order", order.id, "expected", "cancelled", reason="nothing_received")
    return {"order_id": order.id, "status": "cancelled"}


def _damaged_hold(c, wh):
    return damaged_hold(c, wh, "return_damaged_hold", "Damaged goods from a return")


def _return_line(c, ctx, order, item_id, reason, condition):
    """A return line (locked) for an item, reason and condition: first the same one, then a line from the ERP still without a reason
    and condition, otherwise a new line without a line in the ERP."""
    rows = locked(c, "inbound_line", "order_id = %(o)s AND item_id = %(i)s AND status IN ('open', 'partial', 'complete')",
                  {"o": order.id, "i": item_id}, "line_no")
    same = [ln for ln in rows if ln.return_reason == reason and ln.return_condition == condition]
    if same:
        return same[0]
    free = [ln for ln in rows if ln.return_reason in (None, reason) and ln.return_condition in (None, condition)]
    if free:
        update(c, "inbound_line", free[0].id, {"return_reason": reason, "return_condition": condition})
        return free[0]
    code = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                    {"e": order.erp_system_id, "i": item_id})
    if code is None:
        raise DomainError("not_found", "Item {id} has no code in the ERP system of the return", id=item_id)
    no = c.scalar(f"SELECT COALESCE(MAX(line_no), 0) + 1 FROM {S}.inbound_line WHERE order_id = %(o)s",
                  {"o": order.id})
    lid = insert(c, "inbound_line", dict(order_id=order.id, line_no=no, erp_item_code=code, item_id=item_id,
                                         qty_expected=0, return_reason=reason, return_condition=condition))
    new_status(c, ctx, "inbound_line", lid, "open")
    return lock(c, "inbound_line", lid, Msg("Return line"))


def receive_return(c, ctx, *, order_id, item_id, qty, location_id, reason, condition, fifo_date=None,
                   best_before=None, tag_code=None, adopt=False):
    """A scan of returned goods: item, count, reason and condition. Sellable goes to the chosen place, damaged only into
    quarantine and held. Applies to a return from the ERP and one created in the warehouse."""
    q = quantity(qty)
    if condition not in CONDITIONS:
        raise DomainError("bad_condition", "The goods condition is {allowed}, not {condition}",
                          allowed=" or ".join(CONDITIONS), condition=condition)
    reason = normalize_code(reason) if reason else ""
    if not reason:
        raise DomainError("reason_required", "A return needs a return reason")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.return_reason WHERE code = %(r)s", {"r": reason}):
        raise DomainError("bad_reason", "Unknown return reason {reason}", reason=reason)
    order = lock(c, "inbound_order", order_id, Msg("Return"))
    if order.kind != "customer_return":
        raise DomainError("bad_state", "Document {doc} is not a customer return", doc=order.erp_doc_no)
    check_receivable(order)
    if condition == "damaged":
        require_quarantine(c, location_id)
        hold = _damaged_hold(c, order.warehouse_id)
    else:
        hold = order.hold_on_receipt
    line = _return_line(c, ctx, order, item_id, reason, condition)
    r = receive_line(c, ctx, order, line, q, location_id, fifo_date=fifo_date, best_before=best_before, tag_code=tag_code,
                     hold=hold, adopt=bool(adopt))
    return {**r, "line_id": line.id, "reason": reason, "condition": condition}
