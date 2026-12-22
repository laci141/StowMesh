"""Receiving without a document in a warehouse without an ERP (Z70, G2) and receiving by pieces (G4).

A warehouse without an ERP (adapter none) has nobody to send a receipt: the office or a warehouse worker writes what came, and a
receipt created in the warehouse is made (origin wms, kind purchase), at once received, confirmed and closed. A line by pieces
gives every piece its own tag TG… with quantity 1 (the codes are returned for printing); an item tracked by tags is
received by pieces by default.
"""
from uuid import uuid4

from .core import (LOCAL_DOCS, S, DomainError, Msg, in_list, insert, location, lock, new_status, no_erp, one, quantity,
                   receipt_place, require_role, update)
from .receipt import close_receipt, confirm_now, receive_line
from .stockops import print_tags

COMMANDS = ("receive_free",)
ROLES = ("receiver", "supervisor", "office")
MAX_PIECES = 1000                 # at most this many tags at once (like print_tags)


def _text(v, n):
    v = None if v is None else str(v).strip()
    return v[:n] if v else None


def _erp_of(c, item_ids, erp_system_id):
    """The system without an ERP that all items of the receipt belong to; without erp_system_id the only such system of the items."""
    p = {}
    rows = c.all(f"SELECT DISTINCT r.erp_system_id FROM {S}.erp_item_ref r JOIN {S}.erp_system e "
                 f"ON e.id = r.erp_system_id WHERE {LOCAL_DOCS} AND r.item_id IN ({in_list('i', item_ids, p)})", p)
    systems = sorted(r.erp_system_id for r in rows)
    if erp_system_id is None:
        if len(systems) != 1:
            raise DomainError("erp_owner", "Receiving without a document is only for items of a warehouse without an ERP"
                              if not systems else "The items belong to different warehouses without an ERP — the system must be given")
        erp_system_id = systems[0]
    elif not no_erp(c, erp_system_id):
        raise DomainError("erp_owner", "Receiving without a document is only in a warehouse without an ERP — receipts come from the ERP")
    codes = {}
    for i in item_ids:
        codes[i] = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                            "AND item_id = %(i)s", {"e": erp_system_id, "i": i})
        if codes[i] is None:
            raise DomainError("not_found", "Item {id} does not belong to the warehouse without an ERP {erp}", id=i, erp=erp_system_id)
    return erp_system_id, codes


def receive_free(c, ctx, *, warehouse_id, receipt_lines, supplier=None, delivery_note=None, note=None,
                 erp_system_id=None):
    """receipt_lines = [{item_id, qty, location_id?, per_piece?, tag_code?, adopt?, best_before?}] (at most 100); without
    location_id onto the receipt location of the warehouse (Z92).
    per_piece None = by the item (tracked by tags = by pieces); by pieces the quantity must be a whole number.
    tag_code = the whole line into one (printed) tag. Everything, or nothing."""
    require_role(c, ctx, *ROLES)
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    if not receipt_lines:
        raise DomainError("bad_payload", "A receipt needs at least one line")
    lines = []
    for ln in receipt_lines:
        ln = dict(ln)
        q = quantity(ln.get("qty"))
        item = one(c, f"SELECT id, tag_tracked FROM {S}.item WHERE id = %(i)s", {"i": ln.get("item_id")},
                   Msg("Item {id}", id=ln.get("item_id")))
        per_piece = bool(item.tag_tracked) if ln.get("per_piece") is None else bool(ln["per_piece"])
        if per_piece and q != q.to_integral_value():
            raise DomainError("bad_qty", "By pieces a whole number of pieces is received, not {q}", q=q)
        if per_piece and ln.get("tag_code"):
            raise DomainError("bad_payload", "A line by pieces gets new tags — without tag_code")
        lines.append(dict(item_id=item.id, qty=q, location_id=ln.get("location_id"), per_piece=per_piece,
                          tag_code=ln.get("tag_code"), best_before=ln.get("best_before"), adopt=bool(ln.get("adopt"))))
    pieces = sum(int(ln["qty"]) for ln in lines if ln["per_piece"])
    if pieces > MAX_PIECES:
        raise DomainError("bad_qty", "By pieces at most {max} pieces at once, not {n}", max=MAX_PIECES, n=pieces)
    erp, codes = _erp_of(c, sorted({ln["item_id"] for ln in lines}), erp_system_id)

    tmp = uuid4().hex
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp, erp_doc_id=tmp, erp_doc_no=tmp,
                                          kind="purchase", origin="wms", supplier_ref=_text(supplier, 100),
                                          orig_doc_no=_text(delivery_note, 40), note=_text(note, 500)))
    no = f"PR{oid}"
    update(c, "inbound_order", oid, {"erp_doc_id": f"WMS-{no}", "erp_doc_no": no})
    new_status(c, ctx, "inbound_order", oid, "expected")
    tags = iter(print_tags(c, ctx, warehouse_id=warehouse_id, count=pieces)["codes"]) if pieces else iter(())
    out, part_id = [], None
    for n, ln in enumerate(lines, 1):
        lid = insert(c, "inbound_line", dict(order_id=oid, line_no=n, erp_line_id=str(n),
                                             erp_item_code=codes[ln["item_id"]], item_id=ln["item_id"],
                                             qty_expected=ln["qty"]))
        new_status(c, ctx, "inbound_line", lid, "open")
        loc = location(c, receipt_place(c, warehouse_id, ln["location_id"]))
        got = []
        for q, tag in ([(1, next(tags)) for _ in range(int(ln["qty"]))] if ln["per_piece"]
                       else [(ln["qty"], ln["tag_code"])]):
            order = lock(c, "inbound_order", oid, Msg("Receipt"))
            line = lock(c, "inbound_line", lid, Msg("Receipt line"))
            r = receive_line(c, ctx, order, line, quantity(q), loc.id, fifo_date=None, tag_code=tag, hold=None,
                             loc=loc, best_before=ln["best_before"], confirm=False, adopt=ln["adopt"])
            part_id = r["part_id"]
            got.append({"stock_id": r["stock_id"], "tag_code": tag, "qty": quantity(q)})
        out.append({"line_id": lid, "item_id": ln["item_id"], "location_id": loc.id, "qty": ln["qty"],
                    "per_piece": ln["per_piece"], "stock": got})
    confirm_now(c, ctx, lock(c, "inbound_order", oid, Msg("Receipt")), part_id)
    close_receipt(c, ctx, order_id=oid)
    return {"order_id": oid, "erp_doc_no": no, "erp_system_id": erp, "lines": out,
            "tags": [g["tag_code"] for ln in out if ln["per_piece"] for g in ln["stock"]]}
