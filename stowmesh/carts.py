"""Collecting onto a cart and sorting in batch picking (docs/behaviour.md 3.5).

Collecting: a stop of a run = place × item with the sum over the orders of the run. The picker at the stop scans the
place (or the tag) and takes the sum; the goods go onto the cart with the allocations of the single tasks
(outbound.to_cart).
When they take less, the tasks are filled in the order of the run and the rest stays at the stop ("Not found" for a
specific task is pick_short as before).

Sorting at the sorting place: a scan of an item from the cart → sort_targets says the order, the slot and the parcel;
a scan of the parcel → sort_item = a pick from the cart into the parcel (only here qty_picked goes up and the ERP gets
the confirmation). A piece
missing on the cart is a shortage on the cart: pick_short of the task with the cart's location_id (a recount of the
cart, the rest is allocated
elsewhere) — the same as a shortage on a location.

Areas in parallel + merge (split_mode merge): each part collects into its own crate (cart), the picker hands it over
at the merge place (drop_cart — the run is no longer their work in progress, "Next work" gives them a new one) and
merge_order at the merge place moves the goods of the order from all its crates into the parcel. The order is done
only after the merge; while some part is not collected and handed over, the merge refuses (parts_missing).
"""
from decimal import Decimal

from . import shipments
from .core import DBNOW, S, DomainError, Msg, effective, find_tag, lock, one, parse_tag, quantity, signal, update
from .outbound import _require_tag, cart_run, pick, to_cart

COMMANDS = ("collect_stop", "sort_item", "drop_cart", "merge_order")


def _stop_rows(c, run_id, src, item_id, cart):
    return c.all(f"""
SELECT a.*, s.location_id, a.qty - a.picked_qty - a.short_qty AS rest, t.stop_seq, t.slot_no
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.item_id = %(i)s AND s.location_id = %(l)s AND s.location_id <> %(cart)s
   AND a.qty > a.picked_qty + a.short_qty
 ORDER BY t.stop_seq, t.id, a.id""", {"r": run_id, "i": item_id, "l": src, "cart": cart})


def collect_stop(c, ctx, *, run_id, item_id, qty, location_id=None, tag_code=None, entry_method="scan"):
    """Collects the sum of an item from a place onto the cart of the run for all its tasks on this place."""
    q = quantity(qty)
    run = cart_run(c, ctx, run_id, Msg("Run {id} is not your run in progress", id=run_id))
    if tag_code:
        code = parse_tag(c, tag_code, lookup=True)
        tag = find_tag(c, code)
        if tag is None:
            raise DomainError("unknown_tag", "Tag {code} is not in the system", code=code)
        if tag.tag_item_id != item_id:
            raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code)
        src = tag.id
    elif location_id is not None:
        src = location_id
    else:
        raise DomainError("location_required", "Scan the place of the stop")
    rows = _stop_rows(c, run.id, src, item_id, run.cart_location_id)
    if not rows:
        raise DomainError("nothing_here", "The run does not collect this item at this place",
                          data={"run_id": run.id, "location_id": src})
    _require_tag(c, rows[0], tag_code, effective(c, src))
    total = sum((r.rest for r in rows), Decimal(0))
    if q > total:
        raise DomainError("over_pick", "The stop has {total} to collect, not {q}", total=total, q=q,
                          data={"stop_qty": str(total)})

    plan, left = [], q                      # tasks in the order of the run; the others wait
    for r in rows:
        if left <= 0:
            break
        x = min(r.rest, left)
        plan.append((r, x))
        left -= x
    # locks in the order of order ids, so that two runs do not block each other
    for oid in sorted({r.order_id for r, _ in plan}):
        lock(c, "outbound_order", oid, Msg("Order"))
    moves, ask = [], None
    for r, x in sorted(plan, key=lambda p: (p[0].order_id, p[0].id)):
        out = to_cart(c, ctx, r.task_id, r, x, run.cart_location_id, entry_method)
        ask = out.get("ask")                # after the last move the state of the place counts
        moves.append({"task_id": r.task_id, "order_id": r.order_id, "slot_no": r.slot_no, "qty": x,
                      "allocation_id": out["allocation_id"], "task_left": out["task_left"]})
    if entry_method == "manual":
        signal(c, ctx, run.warehouse_id, effective(c, src).effective_id, item_id, "manual_entry", note="collect_stop")
    res = {"run_id": run.id, "qty": q, "stop_left": total - q, "cart_location_id": run.cart_location_id,
           "moves": sorted(moves, key=lambda m: (m["slot_no"] or 0, m["task_id"]))}
    if ask:
        res["ask"] = ask
    return res


def _cart_rows(c, run, item_id, order_id=None, shipment_id=None):
    p = {"r": run.id, "i": item_id, "cart": run.cart_location_id}
    and_order = ""
    if order_id is not None:
        and_order, p["o"] = "AND t.outbound_order_id = %(o)s", order_id
    elif shipment_id is not None:
        and_order, p["sh"] = (f"AND t.outbound_order_id IN (SELECT id FROM {S}.outbound_order "
                              "WHERE shipment_id = %(sh)s)"), shipment_id
    return c.all(f"""
SELECT a.id, a.task_id, a.order_id, a.qty - a.picked_qty - a.short_qty AS rest, t.slot_no
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.item_id = %(i)s AND s.location_id = %(cart)s AND a.qty > a.picked_qty + a.short_qty {and_order}
 ORDER BY t.slot_no, t.id, a.id""", p)


def _sort_run(c, run_id):
    run = one(c, f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id}, Msg("Run {id}", id=run_id))
    if run.status not in ("assigned", "in_progress"):
        raise DomainError("bad_state", "Run {id} is {status}", id=run_id, status=run.status)
    if run.cart_location_id is None:
        raise DomainError("cart_required", "Run {id} has no cart", id=run_id)
    return run


def sort_targets(c, run_id, item_id):
    """Where an item from the cart of a run belongs: orders with the slot, quantity and open parcels (order of slots).
    Quantities are text (as in the answers of commands), so that they can be sent in an error too."""
    run = one(c, f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id}, Msg("Run {id}", id=run_id))
    if run.cart_location_id is None:
        return []
    out = {}
    for r in _cart_rows(c, run, item_id):
        t = out.setdefault(r.order_id, {"order_id": r.order_id, "slot_no": r.slot_no, "qty": Decimal(0)})
        t["qty"] += r.rest
    for t in out.values():
        t["qty"] = str(t["qty"])
        t["parcels"] = c.column(f"SELECT p.id FROM {S}.parcel p JOIN {S}.outbound_order o ON o.id = %(o)s "
                                "WHERE p.status = 'open' AND (p.outbound_order_id = o.id OR p.shipment_id = o.shipment_id) "
                                "ORDER BY p.id", {"o": t["order_id"]})
    return list(out.values())


def sort_item(c, ctx, *, run_id, item_id, parcel_id, qty=1, entry_method="scan"):
    """Sorting: a piece of an item from the cart of a run into a parcel of an order (a pick from the cart). The parcel
    must belong to an order of the run that still has this item on the cart; otherwise the error wrong_parcel with a
    list of where the item belongs."""
    q = quantity(qty)
    run = _sort_run(c, run_id)
    p = one(c, f"SELECT outbound_order_id, shipment_id, status FROM {S}.parcel WHERE id = %(p)s", {"p": parcel_id},
            Msg("Parcel {id}", id=parcel_id))
    rows = _cart_rows(c, run, item_id, p.outbound_order_id, p.shipment_id) if p.status == "open" else []
    if not rows:
        raise DomainError("wrong_parcel", "This item does not belong in this parcel",
                          data={"targets": sort_targets(c, run_id, item_id)})
    total = sum((r.rest for r in rows), Decimal(0))
    if q > total:
        raise DomainError("over_pick", "The order has {total} on the cart to sort, not {q}", total=total, q=q,
                          data={"order_qty": str(total)})
    left, out = q, None
    for r in rows:                          # one order line is almost always enough; two lines of the same item
        if left <= 0:
            break
        x = min(r.rest, left)
        out = pick(c, ctx, task_id=r.task_id, qty=x, parcel_id=parcel_id, location_id=run.cart_location_id,
                   entry_method=entry_method)
        left -= x
    return {"run_id": run.id, "item_id": item_id, "order_id": rows[0].order_id, "slot_no": rows[0].slot_no,
            "parcel_id": parcel_id, "qty": q, "order_left": total - q, "order_status": out["order_status"]}


def _off_cart(c, run_id, cart):
    return c.column(f"""
SELECT DISTINCT t.id FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.qty > a.picked_qty + a.short_qty AND s.location_id <> %(cart)s
 ORDER BY t.id""", {"r": run_id, "cart": cart})


def drop_cart(c, ctx, *, run_id, location_id):
    """The picker hands over the collected crate/cart at the merge (or sorting) place — scans that place.
    Everything from the shelves must be on the cart (or shortened by "Not found")."""
    run = lock(c, "pick_run", run_id, Msg("Run"))
    cart_run(c, ctx, run.id, Msg("Run {id} is not your run in progress", id=run_id))
    place = run.merge_location_id or run.sort_location_id
    if place is None:
        raise DomainError("bad_state", "Run {id} has no merge or sorting place", id=run_id)
    if location_id != place and effective(c, location_id).effective_id != place:
        raise DomainError("wrong_location", "The cart belongs to another place", data={"location_id": place})
    left = _off_cart(c, run.id, run.cart_location_id)
    if left:
        raise DomainError("not_collected", "The run still has goods on the shelves", data={"tasks": left})
    update(c, "pick_run", run.id, {"cart_dropped_at": DBNOW, "last_seen_at": DBNOW})
    return {"run_id": run.id, "cart_location_id": run.cart_location_id, "location_id": place}


def merge_order(c, ctx, *, order_id, parcel_id, entry_method="scan"):
    """Merging the parts of an order at the merge place: all its goods from the crates of the runs into the parcel (a
    pick from the cart). Every part must be collected and its cart handed over (or held by whoever merges)."""
    p = shipments.parcel_for(c, parcel_id, order_id)[0]
    if p.status != "open":
        raise DomainError("bad_parcel", "The parcel is not an open parcel of this order")
    rows = c.all(f"""
SELECT a.id, a.task_id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id, r.id AS run_id,
       r.cart_location_id, r.cart_dropped_at, r.assigned_to
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
  LEFT JOIN {S}.pick_run r ON r.id = t.pick_run_id
 WHERE t.outbound_order_id = %(o)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.qty > a.picked_qty + a.short_qty
 ORDER BY a.id""", {"o": order_id})
    if not rows:
        raise DomainError("nothing_to_merge", "The order has nothing to merge")
    missing = sorted({r.run_id or 0 for r in rows
                      if r.cart_location_id is None or r.location_id != r.cart_location_id
                      or (r.cart_dropped_at is None and r.assigned_to != ctx.user_id)})
    if missing:
        raise DomainError("parts_missing", "Some part of the order is not at the merge place yet",
                          data={"runs": missing})
    total, out = 0, None
    for r in rows:
        out = pick(c, ctx, task_id=r.task_id, qty=r.rest, parcel_id=parcel_id, location_id=r.cart_location_id,
                   entry_method=entry_method)
        total += r.rest
    return {"order_id": order_id, "parcel_id": parcel_id, "qty": total, "order_status": out["order_status"],
            "runs": sorted({r.run_id for r in rows})}
