"""End of an order (docs/behaviour.md 3.6, 3.7): closing and cancelling a parcel, packing with a confirmation to the ERP,
dispatch, cancelling an order and returning goods from a parcel to a location.

Lock order as everywhere (core): order -> lines -> allocations -> stock on a location -> stock in a parcel -> parcel.
"""
import re
from decimal import Decimal

from . import runs, shipments
from .core import (DBNOW, S, DomainError, Msg, Retry, add_stock, emit, find_stock, goods_target, in_list, insert, location,
                   lock, lock_ids, lock_open, lock_stock, move, new_status, one, quantity, set_status, take_stock)
from .orders import release_allocations
from .parcel_checks import require_checked

COMMANDS = ("close_parcel", "reopen_parcel", "cancel_parcel", "pack_order", "ship_order", "cancel_order", "unpick")

PARCEL_WORK = ("released", "picking", "picked")     # parcels change until the order is handed over to the ERP
TRACKING_MAX = 64                                   # parcel.tracking_no


_PARCEL_KEY = re.compile(r"[1-9][0-9]{0,18}")


def tracking_numbers(tracking):
    """tracking = {parcel_id: tracking number} (from JSON also with the key as text). Y2: a bad shape is invalid_value (422).
    Q4: a key is a positive whole number without a sign, spaces and leading zeros (otherwise "05" and "5" would silently be the same
    parcel and "1_0" parcel 10); two keys of the same parcel are an error. A tracking number has only printable characters in the BMP
    (ide do dokladov prepravcu)."""
    if tracking is None:
        return {}
    if not isinstance(tracking, dict):
        raise DomainError("invalid_value", "Tracking numbers are sent as an object parcel: number")
    out = {}
    for k, v in tracking.items():
        if isinstance(k, int) and not isinstance(k, bool) and 0 < k < 10 ** 19:
            pid = k
        elif isinstance(k, str) and _PARCEL_KEY.fullmatch(k):
            pid = int(k)
        else:
            raise DomainError("invalid_value", "Parcel {key} is not a positive whole number", key=repr(k))
        if pid in out:
            raise DomainError("invalid_value", "Parcel {id} is twice in the tracking numbers", id=pid)
        no = v.strip() if isinstance(v, str) else ""
        if not 1 <= len(no) <= TRACKING_MAX:
            raise DomainError("invalid_value", "The tracking number of parcel {id} has 1–{max} characters", id=pid,
                              max=TRACKING_MAX)
        if not no.isprintable() or any(ord(ch) > 0xFFFF for ch in no):
            raise DomainError("invalid_value", "The tracking number of parcel {id} has a non-printable character", id=pid)
        out[pid] = no
    return out


def _parcel_orders(c, parcel_id, states, what):
    """Orders of a parcel locked by id: an own parcel = its order; a common parcel of a shipment (docs/behaviour.md 3.5) =
    the orders whose goods are in it. Each must be in one of the states states."""
    p0 = one(c, f"SELECT outbound_order_id FROM {S}.parcel WHERE id = %(id)s", {"id": parcel_id},
             Msg("Parcel {id}", id=parcel_id))
    oids = [p0.outbound_order_id] if p0.outbound_order_id is not None else c.column(
        f"SELECT DISTINCT outbound_order_id FROM {S}.stock WHERE parcel_id = %(p)s AND qty > 0", {"p": parcel_id})
    orders = list(lock_ids(c, "outbound_order", oids).values())
    for order in orders:
        if order.status not in states:
            raise DomainError("bad_state", "Order {doc} is {status} — {what}", doc=order.erp_doc_no,
                              status=order.status, what=what)
    return orders


def _units(c, parcel_id):
    return Decimal(c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE parcel_id = %(p)s",
                            {"p": parcel_id}))


def close_parcel(c, ctx, *, parcel_id):
    """A full parcel is closed (the weight is computed from the content, B8); an empty one is not closed, it is cancelled.

    Closing cancels an empty parcel right away: when the whole document ends as "not found", the picker on the scanner
    taps "Close parcel" and only a packer may cancel parcels — that was a dead end (video from the pilot 11. 12. 2026).
    """
    _parcel_orders(c, parcel_id, PARCEL_WORK, Msg("the parcel no longer changes"))
    p = lock(c, "parcel", parcel_id, Msg("Parcel"))
    if p.status != "open":
        raise DomainError("bad_state", "Parcel {sscc} is {status}", sscc=p.sscc, status=p.status)
    if _units(c, p.id) == 0:
        _cancel_parcel_row(c, ctx, p, "empty when closed")
        return {"parcel_id": p.id, "status": "cancelled", "units": "0", "weight_kg": "0"}
    set_status(c, ctx, "parcel", p.id, "open", "closed", extra={"closed_at": DBNOW})
    s = c.one(f"SELECT units, weight_kg FROM {S}.parcel_summary WHERE parcel_id = %(p)s", {"p": p.id})
    return {"parcel_id": p.id, "status": "closed", "units": s.units, "weight_kg": s.weight_kg}


def reopen_parcel(c, ctx, *, parcel_id, close_open=None):
    """A parcel closed by mistake, while the order is not packed (V-B6 — a picker may too). close_open as
    in open_parcel (V-B3): False refuses when another parcel of the order is open, True closes it, None nothing."""
    from .outbound import _one_open
    orders = _parcel_orders(c, parcel_id, PARCEL_WORK, Msg("the parcel no longer changes"))
    p = lock(c, "parcel", parcel_id, Msg("Parcel"))
    if p.status != "closed":
        raise DomainError("bad_state", "Parcel {sscc} is {status}", sscc=p.sscc, status=p.status)
    if p.order_part_id is not None:                     # V-D3: a picker with an own part does not open another's
        part = c.one(f"SELECT pick_area, picker_id FROM {S}.order_part WHERE id = %(p)s", {"p": p.order_part_id})
        if part.picker_id != ctx.user_id and c.scalar(
                f"SELECT COUNT(*) FROM {S}.order_part WHERE outbound_order_id = %(o)s AND picker_id = %(u)s",
                {"o": p.outbound_order_id, "u": ctx.user_id}):
            raise DomainError("parcel_other_part", "Parcel {sscc} belongs to another part of the order (area {area})",
                              sscc=p.sscc, area=part.pick_area or Msg("main"), data={"pick_area": part.pick_area})
    if p.outbound_order_id is not None:
        _one_open(c, ctx, orders[0], close_open, keep=p.id, part=p.order_part_id)
    set_status(c, ctx, "parcel", p.id, "closed", "open", extra={"closed_at": None})
    return {"parcel_id": p.id, "status": "open"}


def _cancel_parcel_row(c, ctx, p, reason):
    set_status(c, ctx, "parcel", p.id, p.status, "cancelled", reason,
               extra={"cancelled_at": DBNOW, "closed_at": None})


def cancel_parcel(c, ctx, *, parcel_id, reason):
    """Only an empty parcel can be cancelled (goods from it back first: a cancelled order -> unpick)."""
    _parcel_orders(c, parcel_id, PARCEL_WORK + ("cancel_pending",), Msg("the parcel no longer changes"))
    p = lock(c, "parcel", parcel_id, Msg("Parcel"))
    if p.status not in ("open", "closed"):
        raise DomainError("bad_state", "Parcel {sscc} is {status}", sscc=p.sscc, status=p.status)
    if _units(c, p.id):
        raise DomainError("parcel_not_empty", "There are goods in parcel {sscc}", sscc=p.sscc)
    _cancel_parcel_row(c, ctx, p, reason)
    return {"parcel_id": p.id, "status": "cancelled"}


def pack_order(c, ctx, *, order_id):
    """A picked order with all parcels closed -> packed and in the same transaction handed over to the ERP
    (shipment.confirmed by parcels and lines, docs/erp-protocol.md 3). An open parcel must be closed or cancelled.
    A common parcel of a shipment (shared) has only the pieces of this order in the message; the weight is of the whole parcel."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "picked":
        raise DomainError("bad_state", "Only a picked order can be packed (it is {status})", status=order.status)
    parcels = shipments.order_parcels(c, order.id)
    still_open = [p.sscc for p in parcels if p.status == "open"]
    if still_open:
        raise DomainError("parcel_open", "Open parcels: {codes} — close or cancel them", codes=", ".join(still_open))
    closed = [p for p in parcels if p.status == "closed"]
    require_checked(c, [p.parcel_id for p in closed])                 # V-C1: a difference at the parcel check
    content = {}
    for r in c.all(f"SELECT m.to_parcel_id, l.erp_line_id, l.erp_item_code, SUM(m.qty) AS qty "
                   f"FROM {S}.outbound_line l JOIN {S}.stock_movement m ON m.outbound_line_id = l.id "
                   "WHERE l.order_id = %(o)s AND m.kind = 'pick' "
                   "GROUP BY m.to_parcel_id, l.erp_line_id, l.erp_item_code "
                   "ORDER BY m.to_parcel_id, l.erp_line_id", {"o": order.id}):
        content.setdefault(r.to_parcel_id, []).append({"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code,
                                                       "qty": r.qty})       # without the internal item_id (K25)
    set_status(c, ctx, "outbound_order", order.id, "picked", "packed")
    set_status(c, ctx, "outbound_order", order.id, "packed", "confirmed")
    emit(c, order.erp_system_id, "shipment.confirmed", "outbound_order", order.id,
         {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version,
          "parcels": [{"sscc": p.sscc, "units": p.units, "weight_kg": p.weight_kg, "lines": content.get(p.parcel_id, []),
                       **({"shared": True} if p.shipment_id is not None else {})}
                      for p in closed]})
    from .carriers import on_pack                                       # Z89: shipment at the carrier
    rid = on_pack(c, ctx, order, closed)
    return {"order_id": order.id, "status": "confirmed", "parcels": len(closed),
            **({"carrier_request_id": rid} if rid else {})}


def ship_order(c, ctx, *, order_id, tracking=None):
    """The carrier took over the parcels: the goods leave the warehouse (a ship movement from every stock row in the parcel),
    parcels and order are shipped. tracking = {parcel_id: tracking number} (optional). An order of a shipment that leaves
    all at once (handling_unit, parcel) is shipped with the shipment (shipments.ship_shipment)."""
    tracking = tracking_numbers(tracking)
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "confirmed":
        raise DomainError("bad_state", "Only a handed-over order can be shipped (it is {status})", status=order.status)
    if order.shipment_id is not None and c.scalar(
            f"SELECT merge_level FROM {S}.shipment WHERE id = %(s)s", {"s": order.shipment_id}) in shipments.TOGETHER:
        raise DomainError("ship_with_shipment", "Order {doc} leaves with shipment {shipment} — ship the whole shipment",
                          doc=order.erp_doc_no, shipment=order.shipment_id,
                          data={"shipment_id": order.shipment_id})
    pids = [p.parcel_id for p in shipments.order_parcels(c, order.id) if p.status == "closed"]
    unknown = set(tracking) - set(pids)
    if unknown:
        raise DomainError("bad_parcel", "Parcels {ids} are not parcels of this order to ship", ids=sorted(unknown))
    moved = ship_parcels(c, ctx, pids, tracking)
    from .carriers import withdraw                                      # review v18 H1: no shipment after this
    withdraw(c, order.id, pids, f"withdrawn: order {order.erp_doc_no} was shipped")
    set_status(c, ctx, "outbound_order", order.id, "confirmed", "shipped")
    shipments.settle(c, ctx, order.shipment_id)
    return {"order_id": order.id, "status": "shipped", "parcels": len(pids), "units": moved}


def ship_parcels(c, ctx, pids, tracking):
    """The goods from closed parcels leave the warehouse; the parcels are shipped. Returns the number of pieces."""
    require_checked(c, pids)
    p = {}
    sids = c.column(f"SELECT id FROM {S}.stock WHERE qty > 0 AND parcel_id IN ({in_list('p', pids, p)})", p) \
        if pids else []
    moved = Decimal(0)
    for st in lock_stock(c, sids).values():
        take_stock(c, st.id, st.qty)
        move(c, ctx, "ship", st.warehouse_id, st.item_id, st.lot_id, st.qty, from_parcel_id=st.parcel_id,
             stock_from_id=st.id)
        moved += st.qty
    for pr in lock_ids(c, "parcel", pids).values():
        extra = {"shipped_at": DBNOW}
        if pr.id in tracking:
            extra["tracking_no"] = tracking[pr.id]
        set_status(c, ctx, "parcel", pr.id, "closed", "shipped", extra=extra)
    return moved


# ------------------------------------------------------------------ cancellation (R9, B15)

def _finish_cancel(c, ctx, order, reason):
    """The goods are no longer in any parcel: parcels, lines and order are cancelled; the ERP gets the result of the cancellation."""
    for p in lock_ids(c, "parcel", c.column(f"SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s "
                                            "AND status IN ('open', 'closed')", {"o": order.id})).values():
        _cancel_parcel_row(c, ctx, p, reason)
    for ln in c.all(f"SELECT id, status FROM {S}.outbound_line WHERE order_id = %(o)s AND status <> 'cancelled' "
                    "ORDER BY id", {"o": order.id}):
        set_status(c, ctx, "outbound_line", ln.id, ln.status, "cancelled", reason)
    set_status(c, ctx, "outbound_order", order.id, order.status, "cancelled", reason)
    returned = None
    if pick_confirmed_sent(c, order.id):
        returned = [(r.erp_item_code, r.qty_picked) for r in c.all(
            f"SELECT erp_item_code, qty_picked FROM {S}.outbound_line WHERE order_id = %(o)s AND qty_picked > 0 "
            "ORDER BY line_no", {"o": order.id})]
    emit(c, order.erp_system_id, "order.cancel.result", "outbound_order", order.id,
         {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version, "cancelled": True},
         stock_effect=returned)
    shipments.settle(c, ctx, order.shipment_id)
    return "cancelled"


def pick_confirmed_sent(c, order_id):
    """The ERP already got the picked quantity (pick.confirmed) and reduced its stock; the cancellation then returns it."""
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                         "AND aggregate_id = %(o)s AND message_type = 'pick.confirmed'", {"o": order_id}))


def _goods_in_parcels(c, order_id):
    """Goods of the order in parcels: in its own and its pieces in common parcels of a shipment."""
    own = c.scalar(f"SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id "
                   "WHERE p.outbound_order_id = %(o)s AND s.qty > 0", {"o": order_id})
    shared = c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE outbound_order_id = %(o)s AND qty > 0",
                      {"o": order_id})
    return Decimal(own) + Decimal(shared)


def cancel_erp_order(c, ctx, *, erp_system_id, erp_doc_id, erp_version, reason, warehouse_id=None):
    """Cancellation from the ERP by document number (inbox). When the order is not in the warehouse yet, a tombstone is written:
    an order row in state cancelled without lines and with the version of the cancellation (M6). The unique key (ERP, document)
    orders the race with creating an older version — that then ends as superseded, never as a live order cancelled in the ERP."""
    p = {"e": erp_system_id, "d": erp_doc_id}
    oid = c.scalar(f"SELECT id FROM {S}.outbound_order WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s", p)
    if oid is not None:
        return {**cancel_order(c, ctx, order_id=oid, reason=reason, erp_version=erp_version), "tombstone": False}
    wh = warehouse_id if warehouse_id is not None else c.scalar(f"SELECT MIN(id) FROM {S}.warehouse")
    oid = insert(c, "outbound_order", dict(warehouse_id=wh, erp_system_id=erp_system_id, erp_doc_id=erp_doc_id,
                                           erp_doc_no=str(erp_doc_id)[:40], erp_version=int(erp_version),
                                           kind="sale"))
    new_status(c, ctx, "outbound_order", oid, "new")
    set_status(c, ctx, "outbound_order", oid, "new", "cancelled", str(reason)[:500])
    emit(c, erp_system_id, "order.cancel.result", "outbound_order", oid,      # U9: as with a usual cancellation
         {"erp_doc_id": erp_doc_id, "erp_version": int(erp_version), "cancelled": True})
    return {"order_id": oid, "status": "cancelled", "tombstone": True,
            "message": f"Order {erp_doc_id} was not in the warehouse; its older versions will not be processed"}


INTERNAL = ("cancel_erp_order",)      # called by the inbox, not the API


def cancel_order(c, ctx, *, order_id, reason, erp_version=None):
    """Cancelling an order (from the ERP or the office): allocations are released at once (R9). While nothing is in a parcel,
    the order is cancelled at once; otherwise it waits (cancel_pending) until the goods from the parcels are returned to a
    location (unpick). A handed-over or shipped order cannot be cancelled — the ERP gets order.cancel.result with a reason."""
    if not reason or not str(reason).strip():
        raise DomainError("reason_required", "Cancelling an order needs a reason")
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if erp_version is not None and int(erp_version) < order.erp_version:
        return {"order_id": order.id, "status": order.status, "stale": True}
    if order.status in ("cancelled", "cancel_pending"):
        return {"order_id": order.id, "status": order.status, "already": True}
    if order.status in ("confirmed", "shipped"):
        emit(c, order.erp_system_id, "order.cancel.result", "outbound_order", order.id,
             {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version, "cancelled": False,
              "reason": f"The order is {'shipped' if order.status == 'shipped' else 'handed over to the ERP'}"})
        return {"order_id": order.id, "status": order.status, "cancelled": False}
    lock_ids(c, "outbound_line", c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s",
                                          {"o": order.id}))
    allocs = lock_open(c, "allocation", "order_id = %(o)s", {"o": order.id})   # K10: a tag swap meanwhile
    lock_stock(c, [a.stock_id for a in allocs])
    freed = release_allocations(c, ctx, allocs, "order_cancelled")
    if erp_version is not None:
        c.execute(f"UPDATE {S}.outbound_order SET erp_version = %(v)s WHERE id = %(id)s",
                  {"v": int(erp_version), "id": order.id})
        order = lock(c, "outbound_order", order.id, Msg("Order"))
    if order.status in ("picking", "picked", "packed"):
        set_status(c, ctx, "outbound_order", order.id, order.status, "cancel_pending", extra={"cancel_reason": reason})
        order = lock(c, "outbound_order", order.id, Msg("Order"))
    left = _goods_in_parcels(c, order.id)
    status = _finish_cancel(c, ctx, order, reason) if left == 0 else order.status
    runs.order_moved(c, order)
    # Q3: released goods are offered at once to short orders by priority (otherwise until the scheduler tick anybody
    # would take them — a new version, a manual allocate)
    from .outbound import refill_short
    items = sorted({a.item_id for a in allocs if a.outbound_line_id in freed})
    refilled = refill_short(c, ctx, order.warehouse_id, items) if items else []
    return {"order_id": order.id, "status": status, "released": sum(freed.values(), Decimal(0)),
            "in_parcels": left, "refilled": refilled}


def unpick(c, ctx, *, parcel_id, item_id, qty, location_id, order_id=None, entry_method="scan"):
    """Returning goods of a cancelled order from a parcel to a location (docs/erp-protocol.md 5). When the order's parcels are
    empty, the order is cancelled. The picked quantity on the line stays as history (returning = an unpick movement).
    From a common parcel of a shipment only the pieces of the cancelled order are returned (order_id, if there are more in it)."""
    q = quantity(qty)
    p0 = one(c, f"SELECT outbound_order_id FROM {S}.parcel WHERE id = %(p)s", {"p": parcel_id}, Msg("Parcel {id}", id=parcel_id))
    stock_order = None
    if p0.outbound_order_id is None:
        if order_id is None:
            cands = c.column(f"SELECT DISTINCT s.outbound_order_id FROM {S}.stock s "
                             f"JOIN {S}.outbound_order o ON o.id = s.outbound_order_id "
                             "WHERE s.parcel_id = %(p)s AND s.item_id = %(i)s AND s.qty > 0 "
                             "AND o.status = 'cancel_pending'", {"p": parcel_id, "i": item_id})
            if len(cands) != 1:
                raise DomainError("order_required", "In a common parcel the cancelled order must be given",
                                  data={"orders": cands})
            order_id = cands[0]
        stock_order = order_id
    elif order_id is not None and order_id != p0.outbound_order_id:
        raise DomainError("bad_parcel", "The parcel is not a parcel of this order")
    order = lock(c, "outbound_order", stock_order or p0.outbound_order_id, Msg("Order"))
    if order.status != "cancel_pending":
        raise DomainError("bad_state", "Order {doc} is {status} — only goods of a cancelled order are returned",
                          doc=order.erp_doc_no, status=order.status)
    loc = location(c, location_id)
    goods_target(c, loc, order.warehouse_id)
    if loc.kind == "tag" and c.scalar(f"SELECT tag_item_id FROM {S}.location WHERE id = %(l)s",
                                      {"l": loc.id}) != item_id:
        raise DomainError("wrong_item", "Tag {code} belongs to another item", code=loc.code)
    line_id = c.scalar(f"SELECT MIN(id) FROM {S}.outbound_line WHERE order_id = %(o)s AND item_id = %(i)s "
                       "AND qty_picked > 0", {"o": order.id, "i": item_id})
    p = {"p": parcel_id, "i": item_id}
    if stock_order is None:
        and_order = "outbound_order_id IS NULL"
    else:
        and_order, p["o"] = "outbound_order_id = %(o)s", stock_order
    rows = c.all(f"SELECT id, lot_id, qty FROM {S}.stock WHERE parcel_id = %(p)s AND item_id = %(i)s AND qty > 0 "
                 f"AND {and_order} ORDER BY id", p)
    if line_id is None or sum((r.qty for r in rows), Decimal(0)) < q:
        raise DomainError("insufficient_stock", "There are not {q} pcs of this item in the parcel", q=q)
    lock(c, "outbound_line", line_id, Msg("Order line"))
    plan, left = [], q
    for r in rows:
        x = min(r.qty, left)
        if x > 0:
            plan.append((r, x))
            left -= x
    # K26: stock in the parcel and on the location with one lock by id (D3); a parcel read without a lock is checked
    existing = [sid for r, _ in plan if (sid := find_stock(c, r.lot_id, loc.id, None, None))]
    locked_rows = lock_stock(c, [r.id for r, _ in plan] + existing)
    if any(r.id not in locked_rows or locked_rows[r.id].qty - locked_rows[r.id].allocated_qty < x for r, x in plan):
        raise Retry()                       # the parcel changed meanwhile — again from the start
    targets = {}
    for r, x in plan:
        targets[r.id] = add_stock(c, ctx, order.warehouse_id, item_id, r.lot_id, x, location_id=loc.id)
    for r, x in plan:
        take_stock(c, r.id, x)
    if lock(c, "parcel", parcel_id, Msg("Parcel")).status not in ("open", "closed"):
        raise DomainError("bad_parcel", "The parcel is neither open nor closed")
    for r, x in plan:
        move(c, ctx, "unpick", order.warehouse_id, item_id, r.lot_id, x, from_parcel_id=parcel_id,
             to_location_id=loc.id, outbound_line_id=line_id, stock_from_id=r.id, stock_to_id=targets[r.id],
             entry_method=entry_method)
    remaining = _goods_in_parcels(c, order.id)
    status = _finish_cancel(c, ctx, order, order.cancel_reason) if remaining == 0 else order.status
    from .outbound import refill_short
    refilled = refill_short(c, ctx, order.warehouse_id, [item_id])
    return {"parcel_id": parcel_id, "returned": q, "in_parcels": remaining, "order_status": status,
            "refilled": refilled}
