"""Shipments (docs/behaviour.md 3.5): orders with the same key pick_group_key when merging at pick and higher.

- pick: the orders of a shipment are picked together (one run / wave), parcels and dispatch are per order;
- handling_unit: separate parcels, but the shipment leaves all at once (one pallet / pickup, a carrier document);
- parcel: pieces of more orders in a common parcel of the shipment (parcel.shipment_id). A stock row in it carries
  the order (stock.outbound_order_id), so that the ERP confirmation, returning and cancellation know what belongs to whom.

A shipment is created when a wave is released (waves.build_runs). There is at most one open shipment with the same key;
orders of further waves with the same key are added to it. A shipment is shipped when all its orders are
shipped or cancelled (at least one shipped), cancelled when all are cancelled.

Lock order: orders (by id) -> shipment -> stock -> parcels.
"""
import hashlib
import json

from .core import DBNOW, S, DomainError, Msg, Retry, insert, lock, lock_ids, locked, new_status, one, set_status

COMMANDS = ("ship_shipment",)

LEVELS = ("pick", "handling_unit", "parcel")
TOGETHER = ("handling_unit", "parcel")          # the shipment leaves all at once


def group_hash(level, key):
    return hashlib.sha256(json.dumps([level, list(key)], ensure_ascii=False).encode("utf-8")).hexdigest()


def assign(c, ctx, wh, level, units):
    """Shipments for the orders of a released wave (the orders are locked). units = [(key, [order_id], carrier)];
    level = the merge level of the rule (none = an order without a shipment). Returns {order_id: shipment_id}."""
    out, left = {}, set()
    for key, oids, carrier in units:
        sid = None
        if level != "none":
            gk = group_hash(level, key)
            rows = locked(c, "shipment", "warehouse_id = %(w)s AND group_key = %(k)s AND status = 'open'",
                          {"w": wh, "k": gk})
            if rows:
                sid = rows[0].id
            else:
                sid = insert(c, "shipment", dict(warehouse_id=wh, group_key=gk, merge_level=level,
                                                 carrier_code=carrier))
                new_status(c, ctx, "shipment", sid, "open")
        for o in oids:
            old = c.scalar(f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": o})
            if old != sid:
                c.execute(f"UPDATE {S}.outbound_order SET shipment_id = %(s)s WHERE id = %(o)s", {"s": sid, "o": o})
                if old is not None:
                    left.add(old)
            out[o] = sid
    for old in sorted(left):
        settle(c, ctx, old)
    return out


def settle(c, ctx, shipment_id):
    """After an order is shipped, cancelled or moved: a shipment without a live order is closed."""
    if shipment_id is None:
        return None
    s = lock(c, "shipment", shipment_id, Msg("Shipment"))
    if s.status != "open":
        return s.status
    states = c.column(f"SELECT status FROM {S}.outbound_order WHERE shipment_id = %(s)s", {"s": s.id})
    if any(x not in ("shipped", "cancelled") for x in states):
        return s.status
    for p in lock_ids(c, "parcel", c.column(f"SELECT id FROM {S}.parcel WHERE shipment_id = %(s)s "
                                            "AND status IN ('open', 'closed')", {"s": s.id})).values():
        if shared_units(c, p.id):
            return s.status                         # there are still goods in a common parcel (waiting to be returned)
        set_status(c, ctx, "parcel", p.id, p.status, "cancelled", "shipment without goods",
                   extra={"cancelled_at": DBNOW, "closed_at": None})
    if "shipped" in states:
        set_status(c, ctx, "shipment", s.id, "open", "shipped", extra={"shipped_at": DBNOW})
        return "shipped"
    set_status(c, ctx, "shipment", s.id, "open", "cancelled", "all orders of the shipment are cancelled")
    return "cancelled"


def shared_units(c, parcel_id, order_id=None):
    p = {"p": parcel_id}
    and_order = ""
    if order_id is not None:
        and_order, p["o"] = " AND outbound_order_id = %(o)s", order_id
    return c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE parcel_id = %(p)s{and_order}", p)


def parcel_for(c, parcel_id, order_id):
    """The parcel the goods of an order may go into: its own, or a common parcel of its shipment.
    Returns (parcel row, order on the stock row) — the order is filled only for a common parcel."""
    p = one(c, f"SELECT id, status, outbound_order_id, shipment_id, order_part_id FROM {S}.parcel WHERE id = %(p)s",
            {"p": parcel_id}, Msg("Parcel {id}", id=parcel_id))
    if p.outbound_order_id is not None:
        if p.outbound_order_id != order_id:
            raise DomainError("bad_parcel", "The parcel is not an open parcel of this order")
        return p, None
    sid = c.scalar(f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id})
    if sid != p.shipment_id:
        raise DomainError("bad_parcel", "The parcel is not a parcel of the shipment of this order")
    return p, order_id


def open_parcel(c, ctx, shipment_id, sscc, parcel_type_code):
    """A common parcel of a shipment with parcel merging (called by outbound.open_parcel after the code check)."""
    s = lock(c, "shipment", shipment_id, Msg("Shipment"))
    if s.status != "open" or s.merge_level != "parcel":
        raise DomainError("bad_state", "A common parcel is created for an open shipment with parcel merging "
                          "(shipment {id} is {status}, {level})", id=s.id, status=s.status, level=s.merge_level)
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_order WHERE shipment_id = %(s)s "
                    "AND status IN ('released', 'picking')", {"s": s.id}):
        raise DomainError("bad_state", "The shipment has no order in picking")
    pid = insert(c, "parcel", dict(warehouse_id=s.warehouse_id, sscc=sscc, shipment_id=s.id,
                                   parcel_type_code=parcel_type_code))
    new_status(c, ctx, "parcel", pid, "open")
    return {"parcel_id": pid, "shipment_id": s.id}


def order_parcels(c, order_id):
    """Parcels of an order: own ones and common parcels of the shipment in which it has goods (units = only its pieces)."""
    own = c.all(f"SELECT parcel_id, sscc, status, units, weight_kg, shipment_id FROM {S}.parcel_summary "
                "WHERE outbound_order_id = %(o)s ORDER BY parcel_id", {"o": order_id})
    shared = c.all(f"""
SELECT ps.parcel_id, ps.sscc, ps.status, x.units, ps.weight_kg, ps.shipment_id
  FROM {S}.parcel_summary ps
  JOIN (SELECT parcel_id, SUM(qty) AS units FROM {S}.stock WHERE outbound_order_id = %(o)s AND qty > 0
         GROUP BY parcel_id) x ON x.parcel_id = ps.parcel_id
 ORDER BY ps.parcel_id""", {"o": order_id})
    return list(own) + list(shared)


def ship_shipment(c, ctx, *, shipment_id, tracking=None, carrier_doc_no=None):
    """The shipment leaves all at once (handling_unit, parcel; possible with pick too): all its orders must be
    handed over to the ERP (or cancelled). The goods leave the warehouse from the own parcels of the orders and from the common parcels
    of the shipment; carrier_doc_no = the carrier's document, tracking = {parcel_id: tracking number}."""
    from .dispatch import ship_parcels, tracking_numbers
    tracking = tracking_numbers(tracking)
    one(c, f"SELECT id FROM {S}.shipment WHERE id = %(s)s", {"s": shipment_id}, Msg("Shipment {id}", id=shipment_id))
    oids = c.column(f"SELECT id FROM {S}.outbound_order WHERE shipment_id = %(s)s ORDER BY id", {"s": shipment_id})
    orders = lock_ids(c, "outbound_order", oids)
    s = lock(c, "shipment", shipment_id, Msg("Shipment"))
    if c.column(f"SELECT id FROM {S}.outbound_order WHERE shipment_id = %(s)s ORDER BY id", {"s": s.id}) != oids:
        raise Retry()                                   # an order was added meanwhile (wave release)
    if s.status != "open":
        raise DomainError("bad_state", "Shipment {id} is {status}", id=s.id, status=s.status)
    pending = [o for o in orders.values() if o.status not in ("confirmed", "shipped", "cancelled")]
    if pending:
        raise DomainError("shipment_incomplete", "Some orders of the shipment are not handed over to the ERP yet",
                          data={"orders": [{"order_id": o.id, "erp_doc_no": o.erp_doc_no, "status": o.status}
                                           for o in pending]})
    ready = [o for o in orders.values() if o.status == "confirmed"]
    if not ready:
        raise DomainError("bad_state", "Shipment {id} has no order to ship", id=s.id)
    shared = c.all(f"SELECT id, sscc, status FROM {S}.parcel WHERE shipment_id = %(s)s "
                   "AND status IN ('open', 'closed') ORDER BY id", {"s": s.id})
    still_open = [p.sscc for p in shared if p.status == "open" and shared_units(c, p.id)]
    if still_open:
        raise DomainError("parcel_open", "Open common parcels: {codes} — close them", codes=", ".join(still_open))
    pids = [p.parcel_id for o in ready for p in order_parcels(c, o.id)
            if p.status == "closed" and p.shipment_id is None]
    pids += [p.id for p in shared if p.status == "closed" and shared_units(c, p.id)]
    unknown = set(tracking) - set(pids)
    if unknown:
        raise DomainError("bad_parcel", "Parcels {ids} are not parcels of this shipment to ship", ids=sorted(unknown))
    empty = [p.id for p in shared if not shared_units(c, p.id)]
    moved = ship_parcels(c, ctx, pids, tracking)
    for o in ready:
        set_status(c, ctx, "outbound_order", o.id, "confirmed", "shipped")
    for p in lock_ids(c, "parcel", empty).values():
        set_status(c, ctx, "parcel", p.id, p.status, "cancelled", "empty when the shipment was shipped",
                   extra={"cancelled_at": DBNOW, "closed_at": None})
    extra = {"shipped_at": DBNOW}
    if carrier_doc_no:
        extra["carrier_doc_no"] = str(carrier_doc_no)[:64]
    set_status(c, ctx, "shipment", s.id, "open", "shipped", extra=extra)
    return {"shipment_id": s.id, "status": "shipped", "orders": [o.id for o in ready], "parcels": len(pids),
            "units": moved}
