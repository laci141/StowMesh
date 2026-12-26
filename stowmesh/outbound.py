"""Allocation, picking, "Not found", "Later" and replanning (4.4, 4.5; Z17, Z22, Z25, Z31, Z36, Z38)."""
import json
import random
from datetime import timedelta
from decimal import Decimal

from . import parts, route, runs, shipments, waves
from .db import Row
from .core import (CONTESTING_REPLAN, DBNOW, PICKABLE, S, D, DomainError, Msg, Retry, Replan, Signal, add_replan, add_stock, change_allocated,
                   effective, emit, expired_lot, find_stock, find_tag, finish_replans, fresh_from, in_list, insert, location, lock, lock_ids, lock_stock, move, new_status, normalize_code, one,
                   open_writeoff, parse_tag, quantity, receipt_location_id, repoint_allocation, set_status, setting, shrink_allocation, signal, take_stock,
                   update, j)
from .counting import _new_count_location, ensure_recount
from .printing import label_order
from .signals import suspicion_at
from .tasks import line_task, picked, settle, task_allocation, task_state

COMMANDS = ("allocate", "release", "open_parcel", "pick", "move_allocated", "pick_short", "pick_later", "answer_check",
            "process_replan", "upsert_short_reason")

LIVE_LINE = ("open", "allocated", "short")


# ------------------------------------------------------------------ allocation

def _candidates(c, wh, items, exclude_eff=(), extra_free=None):
    """Free stock for allocation: a location (a tag too, through its parent) that is picked from, without a hold,
    a lot confirmed by the ERP (Z35), a location without an open "Not found" (Z22). FEFO (P1): first the lot that
    expires sooner (lots without a use-by date at the end), expired or shorter than pick_min_life_days is skipped; then FIFO.
    st.qty > 0 enables the partial index stock_item — without it PostgreSQL went through all locations of the warehouse.
    extra_free {stock_id: quantity}: allocations the caller releases later in the same transaction (T2)."""
    if not items:
        return {}
    p = {"wh": wh}
    extra = {sid: q for sid, q in (extra_free or {}).items() if q > 0}
    own = f"OR st.id IN ({in_list('e', sorted(extra), p)})" if extra else ""
    # review v19 #2 A5: goods on the receipt location (a shelf place too) wait for the move — not allocated
    exclude_eff = set(exclude_eff) | ({receipt_location_id(c, wh)} - {None})
    excl = f"AND le.effective_id NOT IN ({in_list('x', sorted(exclude_eff), p)})" if exclude_eff else ""
    fresh = fresh_from(c, wh, setting(c, wh, "pick_min_life_days"))
    rows = c.all(f"""
SELECT st.id, st.item_id, st.qty - st.allocated_qty AS free, lt.fifo_date, st.location_id, lt.best_before
  FROM {S}.stock st
  JOIN {S}.lot lt ON lt.id = st.lot_id
  JOIN {S}.location_effective le ON le.id = st.location_id
 WHERE st.item_id IN ({in_list('i', items, p)}) AND st.warehouse_id = %(wh)s AND st.hold_code IS NULL
   AND st.qty > 0 AND (st.qty > st.allocated_qty {own}) AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1
   AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
   AND (lt.best_before IS NULL OR lt.best_before >= {fresh})
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.status = 'open' AND sc.reason = 'not_found')
   {excl}
 ORDER BY CASE WHEN lt.best_before IS NULL THEN 1 ELSE 0 END, lt.best_before, lt.fifo_date, le.walk_seq, st.id""", p)
    if extra:
        rows = [Row({**r, "free": r.free + extra.get(r.id, 0)}) for r in rows]
    free = _free_after_writeoff(c, rows)
    out = {}
    for r in rows:
        if free[r.id] > 0:
            out.setdefault(r.item_id, []).append((r.id, free[r.id], r.fifo_date, r.location_id, r.best_before))
    return out


def _free_after_writeoff(c, rows):
    """K14: free quantity {stock_id: free} without the shortage that a count admitted and that waits for a write-off
    (count_shortage) — that is not for allocation. rows: id, item_id, location_id, free; the location's write-off is subtracted from its rows in order."""
    items = sorted({r.item_id for r in rows})
    pending = {}
    if items:
        p = {}
        pending = {(r.location_id, r.item_id): D(r.q) for r in c.all(
            f"SELECT location_id, item_id, SUM(writeoff_qty) AS q FROM {S}.replan_request WHERE status = 'open' "
            f"AND writeoff_qty > 0 AND item_id IN ({in_list('i', items, p)}) GROUP BY location_id, item_id", p)}
    out = {}
    for r in rows:
        key = (r.location_id, r.item_id)
        x = min(r.free, pending.get(key, 0))
        if x > 0:
            pending[key] -= x
        out[r.id] = r.free - max(x, 0)
    return out


def _near_first(c, wh, cand_free, item_need, order_id, leaving=None):
    """docs/behaviour.md 3.5 (setting pick_alloc = distance): of the lots at most pick_alloc_days newer than the
    oldest remaining one, the one nearest to the stops the order already has is taken (including those chosen just now).
    Stops without a choice (an item whose first window is in one place) count from the start for all items;
    items go from the smallest choice (number of places in the first window), then by id — the result does not depend
    on the order in which the items were created. Without a space model or without a stop it stays FIFO.
    leaving {stock_id: quantity}: allocations the caller releases in the same transaction — they are not a stop (H5)."""
    m = route.model(c, wh)
    if m is None:
        return cand_free
    days = timedelta(days=int(setting(c, wh, "pick_alloc_days")))
    held = {}
    for r in c.all(f"SELECT st.location_id, a.stock_id, a.qty - a.picked_qty - a.short_qty AS rest "
                     f"FROM {S}.allocation a JOIN {S}.stock st ON st.id = a.stock_id "
                     "WHERE a.order_id = %(o)s AND a.status = 'open'", {"o": order_id}) if order_id else ():
        held[r.stock_id] = (r.location_id, held.get(r.stock_id, (None, Decimal(0)))[1] + D(r.rest))
    leaving = leaving or {}                 # J3: outside leaving every open allocation is a stop (as before H5)
    near = sorted({loc for sid, (loc, rest) in held.items() if sid not in leaving or rest > leaving[sid]})
    locs = route.locations(c, {r[3] for rows in cand_free.values() for r in rows} | set(near))
    modes = route.modes_of(m, None)
    anchors = [locs[x] for x in sorted(set(near)) if x in locs]

    def dist(loc_id):
        d = [m.cost(a, locs[loc_id], modes) for a in anchors]
        return min((x[0] for x in d if x is not None), default=float("inf"))

    def in_window(r, first):                # expiry wins over metres (P1): only the same use-by date
        return r[4] == first[4] and r[2] <= first[2] + days

    choice = {}
    for item, rows in cand_free.items():
        places = {r[3] for r in rows if in_window(r, rows[0])}
        choice[item] = len(places)
        if len(places) == 1 and locs[rows[0][3]] not in anchors:
            anchors.append(locs[rows[0][3]])

    out = {}
    for item in sorted(cand_free, key=lambda i: (choice[i], i)):
        rest, got, covered = list(cand_free[item]), [], Decimal(0)
        while rest and covered < item_need[item]:
            window = [r for r in rest if in_window(r, rest[0])]
            best = min(window, key=lambda r: (dist(r[3]), window.index(r))) if anchors else window[0]
            rest.remove(best)
            got.append(best)
            covered += best[1]
            anchors.append(locs[best[3]])
        out[item] = got + rest
    return {i: out[i] for i in sorted(out)}


def plan_candidates(c, wh, item_need, exclude_eff=(), order_id=None, extra_free=None, leaving=None):
    """Stock candidates (without a lock) in FIFO order (or by distance to the stops of order order_id, if the
    warehouse set it) — only as many rows as cover the need {item_id: qty} according to the state read.
    Returns (cand {item_id: [stock_id]}, rest = items with further candidates left, planned need);
    a larger real need at allocation = Retry. extra_free: see _candidates; leaving: see _near_first."""
    cand_free = _candidates(c, wh, sorted(i for i, q in item_need.items() if q > 0), exclude_eff, extra_free)
    if cand_free and setting(c, wh, "pick_alloc") == "distance":
        cand_free = _near_first(c, wh, cand_free, item_need, order_id, leaving)
    cand, rest = {}, set()
    for item, rows in cand_free.items():
        covered = Decimal(0)
        for sid, f, *_ in rows:
            if covered >= item_need[item]:
                rest.add(item)
                break
            cand.setdefault(item, []).append(sid)
            covered += f
    return cand, rest, dict(item_need)


def plan_ids(plan):
    return [sid for ids in plan[0].values() for sid in ids]


def _allocate_lines(c, ctx, order, lines, plan=None, limit=None):
    """Allocates the rest of the lines (locked by the caller). Returns {line_id: (got, missing)}.
    Without plan it locks the candidates itself (locks by id, D3). A caller that also holds its own stock (replanning)
    plans the candidates beforehand (plan_candidates) and locks them together with its stock in one statement (R5) —
    a second batch of locks would break the order by id and lead to deadlocks. If the locked stock no longer covers the
    need and further candidates stayed unlocked, the transaction is repeated. limit {item_id: qty}: at most this many new
    allocations of the item together — the free state is read after the caller's changes in the same transaction (X1)."""
    need = {ln.id: ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short for ln in lines}
    budget = dict(limit or {})
    item_need = {}
    for ln in lines:
        if need[ln.id] > 0:
            item_need[ln.item_id] = item_need.get(ln.item_id, 0) + need[ln.id]
    item_need = {i: min(q, budget.get(i, q)) for i, q in item_need.items()}
    if plan is None:
        cand, rest, _ = plan = plan_candidates(c, order.warehouse_id, item_need, order_id=order.id)
        got = lock_stock(c, plan_ids(plan))
        places = sorted({r.location_id for r in got.values() if r.location_id})
        for k in range(0, len(places), 1000):      # its tag was carried away between the plan and the lock
            p = {}
            if c.scalar(f"SELECT COUNT(*) FROM {S}.location_effective WHERE id IN ({in_list('l', places[k:k + 1000], p)}) "
                        "AND effective_kind NOT IN ('storage', 'pick')", p):
                raise Retry()
        free = _free_after_writeoff(c, [Row({**r, "free": r.qty - r.allocated_qty}) for r in got.values()])
    else:
        cand, rest, planned = plan          # locked by the caller; the state may have changed since in the same transaction
        rest = rest | {i for i, q in item_need.items() if q > planned.get(i, 0)}
        ids = plan_ids(plan)
        p = {}
        free = _free_after_writeoff(c, c.all(
            f"SELECT id, item_id, location_id, qty - allocated_qty AS free FROM {S}.stock "
            f"WHERE id IN ({in_list('s', ids, p)}) ORDER BY id", p)) if ids else {}
    if any(sum(free.get(sid, 0) for sid in cand.get(item, [])) < item_need.get(item, 0) for item in rest):
        raise Retry()
    out = {}
    for ln in lines:
        got, task_id = Decimal(0), None
        for sid in cand.get(ln.item_id, []):
            take = min(free.get(sid, 0), need[ln.id] - got, budget.get(ln.item_id, need[ln.id]))
            if take <= 0:
                continue
            if ln.item_id in budget:
                budget[ln.item_id] -= take
            task_id = task_id or line_task(c, ctx, order, ln)
            aid = insert(c, "allocation", dict(outbound_line_id=ln.id, order_id=order.id, stock_id=sid,
                                               item_id=ln.item_id, warehouse_id=order.warehouse_id, task_id=task_id,
                                               qty=take, created_by=ctx.user_id))
            new_status(c, ctx, "allocation", aid, "open")
            change_allocated(c, sid, take)
            free[sid] -= take
            got += take
            if got == need[ln.id]:
                break
        if got:
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated + %(q)s WHERE id = %(id)s",
                      {"q": got, "id": ln.id})
        out[ln.id] = (got, need[ln.id] - got)
    return out


def _settle_line(c, ctx, order, line_id):
    """State of a line from its quantities. Z36: after the order is released the uncovered rest is written as
    permanently undelivered. The task of a line without an open allocation is closed."""
    ln = one(c, f"SELECT * FROM {S}.outbound_line WHERE id = %(id)s", {"id": line_id}, Msg("Order line"))
    if ln.status in ("error", "cancelled"):
        settle(c, ctx, ln.id, f"line {ln.status}")
        return ln.status
    need = ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short
    if need > 0 and order.status in ("released", "picking"):
        c.execute(f"UPDATE {S}.outbound_line SET qty_short = qty_short + %(q)s WHERE id = %(id)s",
                  {"q": need, "id": ln.id})
        ln = Row({**ln, "qty_short": ln.qty_short + need})
        need = 0
    if ln.qty_allocated == 0 and need == 0:
        to = "short" if ln.qty_short > 0 else "picked"
    elif need > 0:
        to = "short"
    else:
        to = "allocated"
    set_status(c, ctx, "outbound_line", ln.id, ln.status, to)
    settle(c, ctx, ln.id, f"line {to}")
    return to


def _order_progress(c, ctx, order):
    """State of the header from the lines. An order in picking is done when nothing is allocated or open
    and none of its allocations waits for a replan (Z36, reviewer 1). Then pick.confirmed."""
    p = {"o": order.id}
    if order.status in ("released", "picking"):
        left = c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_line WHERE order_id = %(o)s "
                        "AND (status IN ('open', 'allocated') OR qty_allocated > 0)", p)
        pending = c.scalar(f"SELECT COUNT(*) FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id "
                           "WHERE a.order_id = %(o)s AND r.status = 'open' AND a.status = 'open'", p)   # K9
        if left or pending:
            return order.status
        if order.status == "released":
            set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
        set_status(c, ctx, "outbound_order", order.id, "picking", "picked")
        runs.order_moved(c, order)
        done = c.all(f"SELECT erp_line_id, erp_item_code, qty_picked, qty_short, status, error_text "
                     f"FROM {S}.outbound_line WHERE order_id = %(o)s ORDER BY line_no", p)
        emit(c, order.erp_system_id, "pick.confirmed", "outbound_order", order.id,     # without the internal item_id (K25)
             {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version,
              "lines": [{"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code,
                         "picked": r.qty_picked, "short": r.qty_short}
                        if r.status != "error" else
                        {"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code, "picked": Decimal(0),
                         "short": Decimal(0), "error": r.error_text} for r in done]},
             stock_effect=[(r.erp_item_code, -r.qty_picked) for r in done if r.status != "error"])
        return "picked"
    if order.status in ("new", "allocated", "short"):
        open_lines = c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_line WHERE order_id = %(o)s "
                              "AND status IN ('open', 'short')", p)
        to = "short" if open_lines else "allocated"
        set_status(c, ctx, "outbound_order", order.id, order.status, to)
        return to
    return order.status


def allocate(c, ctx, *, order_id):
    """Allocates stock for all live lines of the order. A line with an error (unknown item) is ignored (Z9)."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status not in ("new", "short", "allocated"):
        raise DomainError("bad_state", "Order {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    return _allocate_order(c, ctx, order)


def _allocate_order(c, ctx, order, item_ids=None):
    """allocate of a locked order; item_ids = only the lines of these items (T3: re-allocation does not take items
    that a replan request competes for — it checks those only for the items it re-allocates)."""
    lines = list(lock_ids(c, "outbound_line", c.column(
        f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s AND status IN ('open', 'short', 'allocated')",
        {"o": order.id})).values())
    if item_ids is not None:
        lines = [ln for ln in lines if ln.item_id in item_ids]
    res = _allocate_lines(c, ctx, order, lines)
    result = []
    for ln in lines:
        got, missing = res[ln.id]
        if got or missing or ln.status == "open":
            _settle_line(c, ctx, order, ln.id)
        result.append({"line_id": ln.id, "allocated": got, "missing": missing})
    to = _order_progress(c, ctx, order)
    return {"order_id": order.id, "status": to, "lines": result}


def refill_short(c, ctx, wh, item_ids):
    """Re-allocation (docs/behaviour.md 3.3): new usable stock of items (a confirmed receipt, goods returned to a location) is offered
    to the orders that lacked it — unreleased orders in state short, in the order priority, due date, creation. Each goes
    through the usual allocate. An item that still lacks something after that is exhausted and further orders no longer look for it.
    Undelivered after release (Z36) is permanent, those are not re-allocated.
    M7: the command only remembers it — run() re-allocates after the main step is committed, U1: each order in its own
    transaction (refill_order); what fails is re-allocated by the scheduler (wave_tick, refill_sweep_items)."""
    pending = getattr(c, "refills", None)
    if pending is not None:
        pending.setdefault(wh, set()).update(item_ids)
        return []
    return refill(c, ctx, warehouse_id=wh, item_ids=item_ids)["refilled"]


def refill_candidates(c, wh, item_ids):
    """Orders short that lack one of the items (line short, or open after the item arrived from the ERP), in the order priority, due date, creation: [(order_id, {item_id})].
    Q1: an item with an open replan request in the warehouse waits — a released order whose allocation
    lost its cover goes before re-allocating unreleased orders. S1: only a request that competes for the goods
    (CONTESTING_REPLAN); refill_items processes them before the choice regardless of age."""
    items = sorted(set(item_ids))
    out = {}
    for k in range(0, len(items), 1000):                 # SQL Server: at most 2,100 parameters in a statement
        p = {"wh": wh}
        for r in c.all(f"SELECT o.id, o.priority, o.due_at, l.item_id FROM {S}.outbound_order o "
                       f"JOIN {S}.outbound_line l ON l.order_id = o.id WHERE o.warehouse_id = %(wh)s "
                       f"AND o.status = 'short' AND l.status IN ('open', 'short') "
                       f"AND l.item_id IN ({in_list('i', items[k:k + 1000], p)}) "
                       f"AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.warehouse_id = o.warehouse_id "
                       f"AND r.item_id = l.item_id AND {CONTESTING_REPLAN})", p):
            out.setdefault((-r.priority, r.due_at is None, r.due_at or 0, r.id), set()).add(r.item_id)
    return [(key[3], its) for key, its in sorted(out.items())]


def refill_order(c, ctx, *, order_id, item_ids):
    """Re-allocation of one short order (U1: its own transaction; U8: the order lock before stock).
    Returns refilled (the order, if it got something) and exhausted = items that still lack something — further
    orders no longer look for them."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "short":
        return {"refilled": None, "exhausted": []}   # meanwhile it was cancelled or allocated
    items = set(item_ids)
    res = _allocate_order(c, ctx, order, items)
    by_line = {r["line_id"]: r for r in res["lines"]}
    exhausted = {ln.item_id for ln in c.all(f"SELECT id, item_id FROM {S}.outbound_line WHERE order_id = %(o)s",
                                            {"o": order_id})
                 if ln.item_id in items and by_line.get(ln.id, {}).get("missing", 0) > 0}
    got = any(r["allocated"] for r in res["lines"])
    return {"refilled": {"order_id": order_id, "status": res["status"]} if got else None,
            "exhausted": sorted(exhausted)}


def refill(c, ctx, *, warehouse_id, item_ids):
    """Re-allocation in one transaction (callers outside run(), e.g. bulk tools). U8: all candidate
    orders are locked by id before the first stock is locked."""
    items = set(item_ids)
    cands = refill_candidates(c, warehouse_id, items) if items else []
    lock_ids(c, "outbound_order", sorted(oid for oid, _ in cands))
    done = []
    for oid, its in cands:
        if not items & its:
            continue
        res = refill_order(c, ctx, order_id=oid, item_ids=sorted(items & its))
        items -= set(res["exhausted"])
        if res["refilled"]:
            done.append(res["refilled"])
    return {"refilled": done}


INTERNAL = ("refill_order",)         # re-allocation after a step and in the scheduler (run), not in the API


def release(c, ctx, *, order_id):
    """Releases one order = a wave with this order (docs/behaviour.md 3.5, manual release): runs by the rules."""
    from .waves import release_orders, short_ok
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "allocated" and not (order.status == "short" and short_ok(c, order.warehouse_id) is not None):
        raise DomainError("bad_state", "Only an allocated order can be released (it is {status})", status=order.status)
    if order.wave_id is not None:
        raise DomainError("bad_state", "Order {doc} is in wave {wave} — release the wave", doc=order.erp_doc_no,
                          wave=order.wave_id)
    res = release_orders(c, ctx, order.warehouse_id, [order.id])
    status = c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": order.id})
    return {"order_id": order.id, "status": status, "wave_id": res["wave_id"], "runs": res["runs"],
            "shortened": res["shortened"].get(order.id, []), "labels": res["labels"].get(order.id, [])}


def open_parcel(c, ctx, *, sscc, order_id=None, shipment_id=None, parcel_type_code=None, close_open=None,
                pick_area=None):
    """The parcel code is checked beforehand: a concurrent creation of the same code ends in a unique violation, run()
    repeats the step and the second attempt returns an understandable error (not a raw database error after 6 attempts).
    shipment_id instead of order_id = a common parcel of a shipment with parcel merging (docs/behaviour.md 3.5).

    V-B3 (scanner in picking): an order has at most one open parcel — with close_open=False a
    new label with an open parcel is refused (parcel_still_open), with close_open=True the open parcel is first
    closed (an empty one cancelled). Without close_open (None) the rule does not apply: packing may have more open. V-B5: the label
    of a cancelled (empty) parcel can be used again — the parcel is opened for this order. V-D3: pick_area (the area
    of a part from the scanner list) — for a split order the parcel belongs to the picker's part in that area."""
    sscc = str(sscc).strip()
    if len(sscc) != 18 or not sscc.isascii() or not sscc.isdigit():
        raise DomainError("bad_sscc", "{sscc} is not a parcel code (18 digits)", sscc=sscc)
    if (order_id is None) == (shipment_id is None):
        raise DomainError("invalid_request", "A parcel belongs to an order or a shipment (exactly one of order_id, shipment_id)")
    old = c.one(f"SELECT id, status, warehouse_id FROM {S}.parcel WHERE sscc = %(s)s", {"s": sscc})
    if old is not None and (old.status != "cancelled" or shipment_id is not None):
        raise DomainError("duplicate_sscc", "A parcel with code {sscc} already exists", sscc=sscc)
    if shipment_id is not None:
        return shipments.open_parcel(c, ctx, shipment_id, sscc, parcel_type_code)
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", "A parcel is created for an order in picking (it is {status})", status=order.status)
    owner = label_order(c, sscc)                    # Z88: a label printed for another order (its address is on it)
    if owner is not None and owner != order.id:
        doc = c.scalar(f"SELECT erp_doc_no FROM {S}.outbound_order WHERE id = %(o)s", {"o": owner})
        raise DomainError("label_other_order", "Label {sscc} belongs to order {doc}", sscc=sscc, doc=doc,
                          data={"order_id": owner, "erp_doc_no": doc})
    part = parts.parcel_part(c, ctx, order, pick_area)
    _one_open(c, ctx, order, close_open, part=part)
    if old is not None:
        if old.warehouse_id != order.warehouse_id:
            raise DomainError("duplicate_sscc", "A parcel with code {sscc} is in another warehouse", sscc=sscc)
        p = lock(c, "parcel", old.id, Msg("Parcel"))
        if p.status != "cancelled":
            raise DomainError("duplicate_sscc", "A parcel with code {sscc} already exists", sscc=sscc)
        set_status(c, ctx, "parcel", p.id, "cancelled", "open", "label used again", extra={
            "outbound_order_id": order.id, "parcel_type_code": parcel_type_code, "cancelled_at": None,
            "cancel_reason": None, "order_part_id": part})
        return {"parcel_id": p.id, "reused": True}
    pid = insert(c, "parcel", dict(warehouse_id=order.warehouse_id, sscc=sscc, outbound_order_id=order.id,
                                   parcel_type_code=parcel_type_code, order_part_id=part))
    new_status(c, ctx, "parcel", pid, "open")
    return {"parcel_id": pid}


def _one_open(c, ctx, order, close_open, keep=None, part=None):
    """Open parcels of the order except keep: close_open=False refusal, True closes them (an empty one cancelled),
    None nothing (the rule of one open parcel is requested by the scanner). part: for a split order only parcels
    of the same part (V-D3) — another part has its own open parcel."""
    from .dispatch import close_parcel
    if close_open is None:
        return
    still = [p for p in c.all(f"SELECT id, sscc, order_part_id FROM {S}.parcel WHERE outbound_order_id = %(o)s "
                              "AND status = 'open' ORDER BY id", {"o": order.id})
             if p.id != keep and p.order_part_id == part]
    if still and not close_open:
        raise DomainError("parcel_still_open", "Parcel {sscc} of order {doc} is still open", sscc=still[0].sscc,
                          doc=order.erp_doc_no,
                          data={"parcel_id": still[0].id, "sscc": still[0].sscc})
    for p in still:
        close_parcel(c, ctx, parcel_id=p.id)


# ------------------------------------------------------------------ vychystanie

def _usable_rows(c, wh, location_id, item_id):
    """Stock rows on the scanned place that may be picked from — the same filter as _candidates
    (K16: not from quarantine, returns or an inactive location; M23: pick_min_life_days too)."""
    return c.column(f"SELECT st.id FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id "
                    f"JOIN {S}.location_effective le ON le.id = st.location_id "
                    "WHERE st.location_id = %(l)s AND st.item_id = %(i)s AND st.hold_code IS NULL AND st.qty > 0 "
                    "AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1 "
                    "AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL) "
                    f"AND (lt.best_before IS NULL OR lt.best_before >= "
                    f"{fresh_from(c, wh, setting(c, wh, 'pick_min_life_days'))}) ORDER BY st.id",
                    {"l": location_id, "i": item_id})


def _refuse_expired(c, a, src, eff_id):
    """P1: an expired lot is not issued — the step is refused and the allocation is replanned to a fresh lot."""
    if expired_lot(c, a.warehouse_id, src.lot_id):
        raise DomainError("expired", "The lot at this place is past its use-by date — it is not issued, the allocation "
                          "will be replanned", replans=[Replan(a.warehouse_id, eff_id, a.item_id, a.id, "expired")],
                          data={"allocation_id": a.id, "lot_id": src.lot_id})


def _scan_target(c, a0, tag_code, location_id):
    """The location the picker really takes from (Layer 1: a scan of a tag / location)."""
    alloc_loc = c.scalar(f"SELECT location_id FROM {S}.stock WHERE id = %(s)s", {"s": a0.stock_id})
    if tag_code:
        code = parse_tag(c, tag_code, wh=a0.warehouse_id, lookup=True)
        tag = find_tag(c, code)
        eff = effective(c, alloc_loc).effective_id
        if tag is None:
            raise DomainError("unknown_tag", "Tag {code} is not in the system", code=code,
                              signals=[Signal(a0.warehouse_id, eff, a0.item_id, "found_here", note=code)])
        if tag.tag_item_id != a0.item_id:
            raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code,
                              signals=[Signal(a0.warehouse_id, effective(c, tag.id).effective_id, a0.item_id,
                                              "wrong_item_scan", note=code)])
        if not c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE location_id = %(t)s", {"t": tag.id}):
            raise DomainError("empty_tag", "Tag {code} is empty according to the system — recount", code=code,
                              signals=[Signal(a0.warehouse_id, effective(c, tag.id).effective_id, a0.item_id,
                                              "inactive_tag_scan", note=code)])
        return alloc_loc, tag.id
    return alloc_loc, (location_id if location_id is not None else alloc_loc)


def _require_tag(c, a0, tag_code, eff_scan):
    item = one(c, f"SELECT tag_tracked FROM {S}.item WHERE id = %(i)s", {"i": a0.item_id}, Msg("Item"))
    if (not tag_code and item.tag_tracked and setting(c, a0.warehouse_id, "tags_enabled") == "1"
            and c.scalar(f"SELECT COUNT(*) FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id "
                         "WHERE l.parent_id = %(p)s AND s.item_id = %(i)s AND s.qty > 0",
                         {"p": eff_scan.effective_id, "i": a0.item_id})):
        raise DomainError("tag_required", "The item is marked with tags — scan the tag")


def _ask(c, src, out):
    """Layer 2 (Z30): when a location is emptied / has a small remainder, the scanner asks."""
    left = D(c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                      {"l": src.location_id, "i": src.item_id}))
    if left == 0:
        out["ask"] = {"question": "empty", "location_id": src.location_id, "item_id": src.item_id}
    elif left <= D(setting(c, src.warehouse_id, "low_qty_confirm")):
        out["ask"] = {"question": "remaining", "location_id": src.location_id, "item_id": src.item_id, "qty": left}


def pick(c, ctx, *, task_id, qty, parcel_id, location_id=None, tag_code=None, entry_method="scan"):
    """Pick scan of a task: from the allocated stock into the parcel (05, part 7). location_id / tag_code = where
    the picker really takes from (without them the first place of the task in route order). The picker may take from elsewhere too:
    the same shelf location, another tag -> swap of allocations without locking the other order (Z31);
    another location with free goods -> move of the own allocation (Z17); otherwise it waits for a replan (Z38).
    U5: on a location where the task has more allocations (two lots, swaps), one scan is split among them."""
    q = quantity(qty)
    parts = _split_at_location(c, task_id, q, location_id) if location_id is not None and tag_code is None else []
    if len(parts) < 2:
        return _pick_one(c, ctx, task_id=task_id, q=q, parcel_id=parcel_id, location_id=location_id,
                         tag_code=tag_code, entry_method=entry_method)
    out, ids = None, []
    for i, part in enumerate(parts):     # Y11: signal of manual entry and recount once per physical scan (at the last)
        out = _pick_one(c, ctx, task_id=task_id, q=part, parcel_id=parcel_id, location_id=location_id,
                        tag_code=None, entry_method=entry_method, once=i == len(parts) - 1)
        ids.append(out["allocation_id"])
    return {**out, "allocation_ids": ids}


def _split_at_location(c, task_id, q, location_id):
    """U5: quantities by the task's allocations on the scanned location, when none covers it alone but together they do
    (otherwise [] — a usual step with one allocation, or a swap or move)."""
    rest = [r.rest for r in c.all(
        f"SELECT a.qty - a.picked_qty - a.short_qty AS rest FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
        "WHERE a.task_id = %(t)s AND a.status = 'open' AND s.location_id = %(l)s ORDER BY a.id",
        {"t": task_id, "l": location_id})]
    if not rest or max(rest) >= q or sum(rest) < q:
        return []
    parts, left = [], q
    for r in sorted(rest, reverse=True):
        if left <= 0:
            break
        parts.append(min(r, left))
        left -= parts[-1]
    return parts


def _pick_one(c, ctx, *, task_id, q, parcel_id, location_id, tag_code, entry_method, once=True):
    task, a0 = task_allocation(c, task_id, qty=q, location_id=location_id, tag_code=tag_code)
    own_run(c, ctx, task, a0.warehouse_id)
    p0, stock_order = shipments.parcel_for(c, parcel_id, a0.order_id)
    if p0.status != "open":
        raise DomainError("bad_parcel", "The parcel is not an open parcel of this order")
    alloc_loc, scan_loc = _scan_target(c, a0, tag_code, location_id)
    parts.check_parcel(c, p0, alloc_loc)                # V-D3: a parcel of another part of the order
    eff_alloc = effective(c, alloc_loc)
    eff_scan = effective(c, scan_loc)
    _require_tag(c, a0, tag_code, eff_scan)

    swap_rows, others = [], []
    if scan_loc != alloc_loc:
        if (eff_scan.effective_kind not in PICKABLE or not eff_scan.is_active               # K16; #2 A5: not put away
                or eff_scan.effective_id == receipt_location_id(c, a0.warehouse_id)):
            raise DomainError("not_pickable", "This place is not picked from (quarantine, returns or an inactive "
                              "place) — take the goods from the place in the task", data={"location_id": scan_loc})
        swap_rows = _usable_rows(c, a0.warehouse_id, scan_loc, a0.item_id)
        if not swap_rows:
            raise DomainError("insufficient_stock", "The system does not record this item at the scanned place",
                              signals=[Signal(a0.warehouse_id, eff_scan.effective_id, a0.item_id, "found_here")])
        p = {}
        others = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' AND id <> %(own)s "
                          f"AND stock_id IN ({in_list('s', swap_rows, p)}) ORDER BY id", {**p, "own": a0.id})
        if eff_scan.effective_id != eff_alloc.effective_id:
            others_for_swap = []                    # between shelf locations only the own allocation (Z17)
        else:
            others_for_swap = others

    # locks: order -> line -> allocations (by id) -> stock (by id) -> stock in the parcel -> parcel
    order = lock(c, "outbound_order", a0.order_id, Msg("Order"))
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", "Order {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    line = lock(c, "outbound_line", a0.outbound_line_id, Msg("Order line"))
    allocs = lock_ids(c, "allocation", [a0.id] + (others_for_swap if swap_rows else []))
    a = allocs[a0.id]
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # a concurrent swap/replan changed the allocation — again from the start
    if a.status != "open":
        raise DomainError("over_pick", "This task changed meanwhile — continue by the new list")
    if q > rest:                            # pilot 16.12.: a text for the picker, not an allocation number
        raise DomainError("over_pick", "Take at most {rest} from this place, not {q}", rest=rest, q=q,
                          data={"rest": j(rest)})
    stocks = lock_stock(c, [a.stock_id] + swap_rows)

    if swap_rows:
        target = _relocate_for_pick(c, ctx, a, allocs, stocks, swap_rows, q,
                                    same_parent=eff_scan.effective_id == eff_alloc.effective_id)
        if target is None:
            raise DomainError("reserved_by_other", "The goods at this place are allocated to another order — "
                              "it will be replanned and the step repeated",
                              replans=_swap_replans(c, a, others, q, eff_scan.effective_id),
                              signals=[Signal(a.warehouse_id, eff_alloc.effective_id, a.item_id,
                                              "other_location_pick")],
                              data={"task_id": task.id, "allocation_id": a.id})
        if eff_scan.effective_id != eff_alloc.effective_id:
            signal(c, ctx, a.warehouse_id, eff_alloc.effective_id, a.item_id, "other_location_pick")
            ensure_recount(c, ctx, a.warehouse_id, eff_alloc.effective_id, a.item_id)
        a = one(c, f"SELECT * FROM {S}.allocation WHERE id = %(id)s", {"id": target}, Msg("Allocation"))
    src = stocks.get(a.stock_id) or lock_stock(c, [a.stock_id])[a.stock_id]
    if eff_scan.effective_kind in PICKABLE:             # from a shelf; from a cart it passed the check at collecting
        _refuse_expired(c, a, src, eff_scan.effective_id)

    picker = parts.touch(c, ctx, order, alloc_loc)      # V-D2: for a split order the part, not the whole order
    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": picker})
        order = Row({**order, "status": "picking"})
    if c.execute(f"UPDATE {S}.allocation SET picked_qty = picked_qty + %(q)s "
                 "WHERE id = %(id)s AND status = 'open' AND picked_qty + short_qty + %(q)s <= qty",
                 {"q": q, "id": a.id}) != 1:
        raise DomainError("over_pick", "Allocation {id} changed meanwhile", id=a.id)
    done_qty = a.picked_qty + q
    if done_qty + a.short_qty == a.qty:
        set_status(c, ctx, "allocation", a.id, "open", "done")
        finish_replans(c, a.id)
    c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s, qty_picked = qty_picked + %(q)s "
              "WHERE id = %(id)s", {"q": q, "id": line.id})
    picked(c, ctx, task.id, q)
    _settle_line(c, ctx, order, line.id)
    take_stock(c, src.id, q, allocated=True)
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, parcel_id=parcel_id, order_id=stock_order)
    if lock(c, "parcel", parcel_id, Msg("Parcel")).status != "open":
        raise DomainError("bad_parcel", "The parcel was closed meanwhile")
    move(c, ctx, "pick", src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_parcel_id=parcel_id, allocation_id=a.id, outbound_line_id=line.id, task_id=task.id, stock_from_id=src.id,
         stock_to_id=to_id, entry_method=entry_method)
    if entry_method == "manual" and once:
        signal(c, ctx, src.warehouse_id, eff_scan.effective_id, src.item_id, "manual_entry", note="pick")
    order_status = _order_progress(c, ctx, order)

    out = {**task_state(c, task.id), "allocation_id": a.id, "picked": done_qty, "parcel_stock_id": to_id,
           "order_status": order_status}
    if eff_scan.effective_kind == "cart":         # from the cart into the parcel (4.1): the cart is not counted or confirmed
        return out
    _ask(c, src, out)
    # Z30: continuous counting during picking on the location where the picker stands
    pct = D(setting(c, src.warehouse_id, "pick_count_pct"))
    # R11: chance from the step ID — the same step (even repeated) decides the same and synth with the same seed
    # gives the same run; a step without an ID (outside the scanner) draws
    roll = ctx.client_step_id.int % 100 if ctx.client_step_id is not None else random.random() * 100
    if once and pct > 0 and roll < pct:
        task = _pick_count(c, ctx, src.warehouse_id, eff_scan.effective_id)
        if task:
            out["count_task"] = task
    return out


def move_allocated(c, ctx, *, task_id, qty, location_id=None, tag_code=None, entry_method="scan"):
    """docs/behaviour.md 3.5: collecting onto the cart of a run (batch, merge). Allocated goods go from the shelf onto the cart
    with the allocation — both stock and allocation are on a new stock row on the cart (the cart is a location), the task is
    in_progress, the order line does not change: qty_picked goes up only with the pick step from the cart into the parcel, so the ERP
    gets the confirmation as today. "Not found" on the shelf is pick_short as in usual picking."""
    q = quantity(qty)
    t = one(c, f"SELECT pick_run_id FROM {S}.task WHERE id = %(t)s AND kind = 'pick'", {"t": task_id},
            Msg("Task {id}", id=task_id))
    cart = cart_run(c, ctx, t.pick_run_id, Msg("Task {id} is not in your run", id=task_id)).cart_location_id
    task, a0 = task_allocation(c, task_id, qty=q, location_id=location_id, tag_code=tag_code, skip_location_id=cart)
    alloc_loc, scan_loc = _scan_target(c, a0, tag_code, location_id)
    if scan_loc != alloc_loc:
        raise DomainError("wrong_location", "The goods of the task are allocated at another place",
                          data={"task_id": task.id, "location_id": alloc_loc})
    _require_tag(c, a0, tag_code, effective(c, scan_loc))
    out = to_cart(c, ctx, task.id, a0, q, cart, entry_method)
    if entry_method == "manual":
        signal(c, ctx, a0.warehouse_id, effective(c, scan_loc).effective_id, a0.item_id, "manual_entry",
               note="move_allocated")
    return out


def own_run(c, ctx, task, wh):
    """pick_assign=push (review v19): the run is picked only by the picker the supervisor assigned it to
    (assign_run also hands it over); with pull the first scan takes a free run (runs.flush)."""
    if task.pick_run_id is None or setting(c, wh, "pick_assign") != "push":
        return
    r = c.one(f"SELECT status, assigned_to FROM {S}.pick_run WHERE id = %(r)s", {"r": task.pick_run_id})
    if r.status not in ("assigned", "in_progress") or r.assigned_to != ctx.user_id:
        raise DomainError("not_your_run", "Task {id} is not in your run", id=task.id,
                          data={"task_id": task.id, "run_id": task.pick_run_id})


def cart_run(c, ctx, run_id, msg):
    """A picker's run with collecting onto the cart: it must be their run in progress and the cart must be scanned.
    A run the scheduler took back as abandoned (tick_abandoned) returns to its picker with their next step, if nobody took
    it meanwhile: the picker worked without the network and the goods are on the cart (review v20)."""
    sql = f"SELECT * FROM {S}.pick_run WHERE id = %(r)s"
    run = run_id and c.one(sql, {"r": run_id})
    if run and run.status == "open" and ctx.user_id == c.scalar(
            f"SELECT sub_id FROM {S}.status_history WHERE id = (SELECT MAX(id) FROM {S}.status_history "
            "WHERE entity = 'pick_run' AND entity_id = %(r)s)", {"r": run_id}):
        from .waves import _claim
        if _claim(c, ctx, run_id, ctx.user_id):
            run = c.one(sql, {"r": run_id})
    if not run or run.status not in ("assigned", "in_progress") or run.assigned_to != ctx.user_id:
        raise DomainError("bad_state", msg)
    if run.cart_location_id is None:
        raise DomainError("cart_required", "Collecting onto a cart: scan the cart first")
    if run.cart_dropped_at is not None:
        raise DomainError("bad_state", "The cart of the run is already handed over at the sorting/merge place")
    return run


def to_cart(c, ctx, task_id, a0, q, cart, entry_method):
    """Move of q from allocation a0 (an allocation row + location_id of the stock) onto the cart; the caller checked the scan."""
    alloc_loc = a0.location_id
    # locks: order -> line -> allocation -> stock (by id)
    order = lock(c, "outbound_order", a0.order_id, Msg("Order"))
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", "Order {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    lock(c, "outbound_line", a0.outbound_line_id, Msg("Order line"))
    task = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s", {"t": task_id}, Msg("Task {id}", id=task_id))
    lot = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE id = %(s)s", {"s": a0.stock_id})
    tgt = find_stock(c, lot, cart, None, None)
    # on the cart one allocation of the task per stock row — another piece is added to it (pick from the cart at once)
    own = tgt and c.scalar(f"SELECT id FROM {S}.allocation WHERE task_id = %(t)s AND stock_id = %(s)s "
                           "AND status = 'open'", {"t": task.id, "s": tgt})
    allocs = lock_ids(c, "allocation", [a0.id] + ([own] if own else []))
    a = allocs[a0.id]
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # a concurrent change of the allocation — again from the start
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open":
        raise DomainError("over_pick", "This task changed meanwhile — continue by the new list")
    if q > rest:
        raise DomainError("over_pick", "Take at most {rest} from this place, not {q}", rest=rest, q=q,
                          data={"rest": j(rest)})
    if own and allocs[own].status != "open":
        raise Retry()
    src = lock_stock(c, [a.stock_id] + ([tgt] if tgt else []))[a.stock_id]
    if src.location_id != alloc_loc:
        raise Retry()                       # the allocation's stock was moved meanwhile
    _refuse_expired(c, a, src, effective(c, alloc_loc).effective_id)

    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, location_id=cart)
    if own:
        shrink_allocation(c, ctx, a, q, "to_cart")
        change_allocated(c, a.stock_id, -q)
        c.execute(f"UPDATE {S}.allocation SET qty = qty + %(q)s WHERE id = %(id)s", {"q": q, "id": own})
        change_allocated(c, to_id, q)
        nid = own
    else:
        nid = repoint_allocation(c, ctx, a, to_id, q, reason="to_cart")
    take_stock(c, src.id, q)
    if task.status in ("open", "assigned"):
        set_status(c, ctx, "task", task.id, task.status, "in_progress", extra={"assigned_to": ctx.user_id})
    runs.task_picked(c, ctx, task)
    move(c, ctx, "move", src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_location_id=cart, allocation_id=nid, outbound_line_id=a.outbound_line_id, task_id=task.id,
         stock_from_id=src.id, stock_to_id=to_id, entry_method=entry_method)
    out = {**task_state(c, task.id), "allocation_id": nid, "cart_location_id": cart, "cart_stock_id": to_id}
    _ask(c, src, out)
    return out


def _pick_count(c, ctx, wh, loc_id):
    """A suspicious item on a location → its recount. Otherwise the whole location, if nobody counted it for
    pick_count_cooldown_days: a backtest on the history of the real warehouse showed that 59 % of the differences of the summer 2026 count were goods
    the system did not expect there — only counting the whole location finds them, not a recount of the picked item."""
    best = suspicion_at(c, wh, loc_id)
    if best is not None:
        cl = ensure_recount(c, ctx, wh, loc_id, best, kind="pick_count", only_if_free=True)
        return cl and {"count_location_id": cl, "location_id": loc_id, "item_id": best, "scope": "item"}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE location_id = %(l)s AND parent_id IS NULL "
                "AND status IN ('pending', 'counting')", {"l": loc_id}):
        return None
    since = {"postgresql": "now() - make_interval(days => %(d)s)",
             "mariadb": "NOW(6) - INTERVAL %(d)s DAY"}.get(c.dialect, "DATEADD(day, -%(d)s, SYSDATETIMEOFFSET())")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.location_last_count WHERE location_id = %(l)s "
                f"AND last_counted_at >= {since}",
                {"l": loc_id, "d": int(setting(c, wh, "pick_count_cooldown_days"))}):
        return None
    doc = insert(c, "count_doc", dict(warehouse_id=wh, kind="pick_count", created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    cl = _new_count_location(c, ctx, doc, wh, location(c, loc_id))
    return {"count_location_id": cl, "location_id": loc_id, "item_id": None, "scope": "full"}


def _swap_replans(c, a, others, q, location_id):
    """K8: other allocations on the scanned place are replanned only in the quantity q the requester needs —
    process_replan swaps it for the same quantity from the requester's allocation (elsewhere in the warehouse)."""
    p = {}
    rows = c.all(f"SELECT id, qty - picked_qty - short_qty AS rest FROM {S}.allocation "
                 f"WHERE id IN ({in_list('o', others, p)}) AND status = 'open' ORDER BY id", p) if others else []
    out, need = [], q
    for r in rows:
        x = min(need, r.rest)
        if x > 0:
            out.append(Replan(a.warehouse_id, location_id, a.item_id, r.id, "reserved_by_other", qty=x,
                              for_allocation_id=a.id))
            need -= x
    return out


def _relocate_for_pick(c, ctx, a, allocs, stocks, swap_rows, q, *, same_parent):
    """Moves q from the own allocation to the scanned place. Returns the id of the allocation to pick from,
    or None if another allocation must be replanned (another shelf location without free goods)."""
    usable = {}                                             # M2: a pending shortage write-off is not free goods
    for sid in swap_rows:
        st = stocks[sid]
        key = (st.location_id, st.item_id)
        usable[key] = usable.get(key, Decimal(0)) + st.qty - st.allocated_qty
    for key in usable:
        usable[key] -= open_writeoff(c, *key)
    for sid in swap_rows:                                   # free goods: only the own allocation
        st = stocks[sid]
        if st.qty - st.allocated_qty >= q and usable[(st.location_id, st.item_id)] >= q:
            return repoint_allocation(c, ctx, a, sid, q)
    if not same_parent:
        return None
    # K26: other allocations were read without a lock; the stock is locked now, so the set does not change any more
    p = {}
    now = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' AND id <> %(own)s "
                   f"AND stock_id IN ({in_list('s', swap_rows, p)}) ORDER BY id", {**p, "own": a.id})
    if now != sorted(x.id for x in allocs.values() if x.id != a.id and x.status == "open"):
        raise Retry()
    # the same shelf location: a swap — the other allocation gets another tag, its picker notices nothing (Z31)
    for sid in swap_rows:
        st = stocks[sid]
        if st.qty < q:
            continue
        need_swap = q - (st.qty - st.allocated_qty)
        theirs = [x for x in allocs.values() if x.id != a.id and x.stock_id == sid and x.status == "open"]
        if sum(x.qty - x.picked_qty - x.short_qty for x in theirs) < need_swap:
            continue
        shrink_allocation(c, ctx, a, q, "relocated")
        change_allocated(c, a.stock_id, -q)
        for b in theirs:
            if need_swap <= 0:
                break
            x = min(need_swap, b.qty - b.picked_qty - b.short_qty)
            repoint_allocation(c, ctx, b, a.stock_id, x, reason="swapped")
            need_swap -= x
        nid = insert(c, "allocation", dict(outbound_line_id=a.outbound_line_id, order_id=a.order_id, stock_id=sid,
                                           item_id=a.item_id, warehouse_id=a.warehouse_id, task_id=a.task_id, qty=q,
                                           created_by=ctx.user_id))
        new_status(c, ctx, "allocation", nid, "open")
        change_allocated(c, sid, q)
        return nid
    raise DomainError("insufficient_stock", "The scanned tag does not have that many pieces")


def upsert_short_reason(c, ctx, *, code, name, is_active=True):
    """P4.2: a shortage reason in the code list (creates, renames, deactivates). An inactive one the scanner neither offers nor accepts."""
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_reason", "A shortage reason needs a code (1–20 characters) and a name")
    vals = {"c": code, "n": name[:200], "a": bool(is_active)}
    if c.execute(f"UPDATE {S}.short_reason SET name = %(n)s, is_active = %(a)s WHERE code = %(c)s", vals):
        return {"code": code, "created": False}
    insert(c, "short_reason", dict(code=code, name=name[:200], is_active=bool(is_active)), returning=False)
    return {"code": code, "created": True}


def pick_short(c, ctx, *, task_id, location_id=None, reason="not_found", short_reason=None):
    """"Not found" (Z22) / shortening at the place of the task (location_id, without it the first place in route order):
    nothing is written off, (location, item) is no longer allocated, a recount is created; other allocations there are
    replanned; the rest of the line is tried elsewhere in the same task, otherwise undelivered (Z36).
    short_reason (P4.2): an optional reason from the code list on top of the kind — written to the line and to the place's signal."""
    if reason not in ("not_found", "short"):
        raise DomainError("bad_reason", "The reason is not_found or short")
    if short_reason is not None:
        short_reason = normalize_code(short_reason)
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.short_reason WHERE code = %(r)s AND is_active = %(a)s",
                        {"r": short_reason, "a": True}):
            raise DomainError("bad_reason", "Shortage reason {reason} is not in the code list", reason=short_reason)
    task, a0 = task_allocation(c, task_id, location_id=location_id, exact=True)
    own_run(c, ctx, task, a0.warehouse_id)
    order = lock(c, "outbound_order", a0.order_id, Msg("Order"))
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", "Order {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    picker = parts.touch(c, ctx, order, c.scalar(f"SELECT location_id FROM {S}.stock WHERE id = %(s)s",
                                                 {"s": a0.stock_id}))
    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": picker})
        order = Row({**order, "status": "picking"})
    line = lock(c, "outbound_line", a0.outbound_line_id, Msg("Order line"))
    a = lock(c, "allocation", a0.id, Msg("Allocation"))
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # the task's allocation was replanned meanwhile — again from the start
    if a.status != "open" or rest <= 0:
        raise DomainError("bad_state", "Task {id} has nothing to shorten", id=task.id)
    eff = a0.effective_id
    plan = plan_candidates(c, order.warehouse_id,
                           {a.item_id: line.qty_ordered - line.qty_allocated - line.qty_picked - line.qty_short + rest},
                           exclude_eff={eff}, order_id=order.id)
    st = lock_stock(c, [a.stock_id] + plan_ids(plan))[a.stock_id]
    if a.stock_id != a0.stock_id or effective(c, st.location_id).effective_id != eff:
        raise Retry()                       # the allocation's stock was moved meanwhile — the candidates are from another place
    shrink_allocation(c, ctx, a, rest, reason)
    change_allocated(c, st.id, -rest)
    c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s"
              f"{', short_reason = %(r)s' if short_reason else ''} WHERE id = %(id)s",
              {"q": rest, "id": line.id, "r": short_reason})
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                    "AND reason = 'not_found' AND status = 'open'", {"l": eff, "i": a.item_id}):
        insert(c, "stock_check", dict(warehouse_id=a.warehouse_id, location_id=eff, item_id=a.item_id,
                                      reason="not_found", opened_by=ctx.user_id))
    signal(c, ctx, a.warehouse_id, eff, a.item_id, "not_found" if reason == "not_found" else "pick_short",
           note=short_reason)
    cl = ensure_recount(c, ctx, a.warehouse_id, eff, a.item_id)
    replans = []
    for b in c.all(f"SELECT a.id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                   f"JOIN {S}.location_effective le ON le.id = s.location_id "
                   "WHERE le.effective_id = %(l)s AND a.item_id = %(i)s AND a.status = 'open' ORDER BY a.id",
                   {"l": eff, "i": a.item_id}):
        rid = add_replan(c, ctx, Replan(a.warehouse_id, eff, a.item_id, b.id, "not_found"))
        if rid:
            replans.append(rid)
    line = lock(c, "outbound_line", line.id, Msg("Order line"))
    got, missing = _allocate_lines(c, ctx, order, [line], plan=plan)[line.id]
    line_status = _settle_line(c, ctx, order, line.id)
    order_status = _order_progress(c, ctx, order)
    if task.pick_run_id is not None and got:
        waves.resequence_run(c, task.pick_run_id, eff)          # the rest is taken elsewhere — the route from this place
    return {**task_state(c, task.id), "allocation_id": a.id, "released": rest, "reallocated": got,
            "short": missing, "line_status": line_status, "order_status": order_status, "count_location_id": cl,
            "replans": replans}


def _payload(v):
    return v if isinstance(v, dict) else json.loads(v)       # PG jsonb comes as a dict, MSSQL as text


def pick_later(c, ctx, *, task_id, location_id=None):
    """"Later" at the place of the task: the task goes to the end of the list (later_at) without a flag; from N different people in 24 h
    = a signal and a recount (Z22)."""
    task, a = task_allocation(c, task_id, location_id=location_id, exact=True)
    own_run(c, ctx, task, a.warehouse_id)
    eff = a.effective_id
    update(c, "task", task.id, {"later_at": DBNOW})
    if task.pick_run_id is not None:
        waves.resequence_run(c, task.pick_run_id, eff)
    insert(c, "event_log", dict(event_type="pick_later", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id,
                                payload=json.dumps({"location_id": eff, "item_id": a.item_id, "allocation_id": a.id})),
           returning=False)
    since = c.scalar({"postgresql": "SELECT now() - interval '24 hours'",
                      "mariadb": "SELECT NOW(6) - INTERVAL 24 HOUR"}.get(
        c.dialect, "SELECT DATEADD(hour, -24, SYSDATETIMEOFFSET())"))
    users = len({r.user_id for r in c.all(f"SELECT user_id, payload FROM {S}.event_log WHERE event_type = 'pick_later' "
                                          "AND occurred_at >= %(since)s", {"since": since})
                 if _payload(r.payload).get("location_id") == eff
                 and _payload(r.payload).get("item_id") == a.item_id})
    flagged = users >= int(setting(c, a.warehouse_id, "later_limit"))
    cl = None
    if flagged:
        signal(c, ctx, a.warehouse_id, eff, a.item_id, "later_repeated", note=f"{users} people")
        cl = ensure_recount(c, ctx, a.warehouse_id, eff, a.item_id)
    return {"task_id": task.id, "allocation_id": a.id, "later_by": users, "recount": cl}


def answer_check(c, ctx, *, location_id, item_id, question, ok, seen_qty=None):
    """The picker's answer to "is it empty now?" / "are X left?" — disagreement is a signal (Z30), the state does not change."""
    loc = effective(c, location_id)
    if ok:
        return {"signal": None}
    kind = "empty_denied" if question == "empty" else "low_qty_mismatch"
    note = None if seen_qty is None else f"videl {format(quantity(seen_qty, zero=True, what='seen_qty').normalize(), 'f')}"
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, kind, note=note)
    cl = ensure_recount(c, ctx, loc.warehouse_id, loc.effective_id, item_id)
    return {"signal": kind, "count_location_id": cl}


# ------------------------------------------------------------------ replanning (Z25)

def process_replan(c, ctx, *, request_id):
    """A separate transaction in the global lock order: orders -> lines -> allocations -> stock.
    count_shortage: writes off the pending shortage (first free, then cancels allocations); others: moves the allocation elsewhere."""
    r0 = one(c, f"SELECT * FROM {S}.replan_request WHERE id = %(id)s", {"id": request_id}, Msg("Replan request"))
    if r0.status != "open":
        return {"request_id": r0.id, "status": r0.status}
    if r0.for_allocation_id is not None:
        return _process_swap(c, ctx, r0)
    if r0.reason == "count_shortage":
        alloc_rows = c.all(f"SELECT a.id, a.order_id, a.outbound_line_id FROM {S}.allocation a "
                           f"JOIN {S}.stock s ON s.id = a.stock_id WHERE s.location_id = %(l)s AND a.item_id = %(i)s "
                           "AND a.status = 'open' ORDER BY a.id", {"l": r0.location_id, "i": r0.item_id})
    else:
        alloc_rows = c.all(f"SELECT id, order_id, outbound_line_id FROM {S}.allocation WHERE id = %(a)s "
                           "AND status = 'open'", {"a": r0.allocation_id})
    own = [] if r0.allocation_id is None else c.column(      # K9: the allocation's order even if it is no longer open
        f"SELECT order_id FROM {S}.allocation WHERE id = %(a)s", {"a": r0.allocation_id})
    orders = lock_ids(c, "outbound_order", [x.order_id for x in alloc_rows] + own)
    lines = lock_ids(c, "outbound_line", [x.outbound_line_id for x in alloc_rows])
    allocs = [x for x in lock_ids(c, "allocation", [x.id for x in alloc_rows]).values() if x.status == "open"]
    req = lock(c, "replan_request", r0.id, Msg("Replan request"))    # S3: after allocations (cancellation releases it in this order)
    if req.status != "open":
        return {"request_id": req.id, "status": req.status}
    stock_ids = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                         {"l": req.location_id, "i": req.item_id}) if req.reason == "count_shortage" else []
    # expired: a fresh lot at the same place is fine, an expired one is excluded by _candidates already
    exclude = set() if req.reason in ("count_shortage", "expired") else {effective(c, req.location_id).effective_id}
    plan_need = {}                          # upper estimate: a line may lose the whole rest of its allocations
    for a in allocs:
        plan_need[a.item_id] = plan_need.get(a.item_id, 0) + a.qty - a.picked_qty - a.short_qty
    for ln in {a.outbound_line_id: lines[a.outbound_line_id] for a in allocs}.values():
        plan_need[ln.item_id] = plan_need.get(ln.item_id, 0) + max(
            ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short, Decimal(0))
    # J3: a move of one allocation looks for a replacement by the stops of its order (allocation by distance) —
    # the moved allocation is not a stop; a count shortage hits more orders, stays FIFO
    one_order = req.reason != "count_shortage" and len({a.order_id for a in allocs}) == 1
    plan = plan_candidates(c, req.warehouse_id, plan_need, exclude,
                           order_id=allocs[0].order_id if one_order else None,
                           leaving={a.stock_id: a.qty - a.picked_qty - a.short_qty for a in allocs})
    stocks = lock_stock(c, stock_ids + [x.stock_id for x in allocs] + plan_ids(plan))
    if req.reason == "count_shortage" and sorted(c.column(     # K14: the set of allocations must not change after the locks
            f"SELECT a.id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id WHERE s.location_id = %(l)s "
            "AND a.item_id = %(i)s AND a.status = 'open'", {"l": req.location_id, "i": req.item_id})) != \
            sorted(a.id for a in allocs):
        raise Retry()
    touched = {}
    written = Decimal(0)
    if req.reason == "count_shortage":
        need = req.writeoff_qty
        for st in sorted((s for s in stocks.values() if s.location_id == req.location_id), key=lambda s: -s.id):
            x = min(st.qty - st.allocated_qty, need)
            if x > 0:
                take_stock(c, st.id, x)
                move(c, ctx, "count", st.warehouse_id, st.item_id, st.lot_id, x, from_location_id=st.location_id,
                     from_hold=st.hold_code, count_id=req.count_id, stock_from_id=st.id)
                need -= x
                written += x
        for a in sorted(allocs, key=lambda x: -x.id):
            if need <= 0:
                break
            x = min(a.qty - a.picked_qty - a.short_qty, need)
            shrink_allocation(c, ctx, a, x, "lost")
            st = stocks[a.stock_id]
            take_stock(c, st.id, x, allocated=True)
            move(c, ctx, "count", st.warehouse_id, st.item_id, st.lot_id, x, from_location_id=st.location_id,
                 from_hold=st.hold_code, count_id=req.count_id, stock_from_id=st.id)
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                      {"q": x, "id": a.outbound_line_id})
            touched[a.outbound_line_id] = a.order_id
            need -= x
            written += x
    else:
        for a in allocs:
            x = a.qty - a.picked_qty - a.short_qty
            shrink_allocation(c, ctx, a, x, "relocated")
            change_allocated(c, a.stock_id, -x)
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                      {"q": x, "id": a.outbound_line_id})
            touched[a.outbound_line_id] = a.order_id
    if req.reason == "count_shortage" and need > 0:
        # review v19 K1: a write-off with no stock left to take is not "done" — the part not written is said
        set_status(c, ctx, "replan_request", req.id, "open", "cancelled", extra={"done_at": DBNOW},
                   reason=f"Written off {written} of {req.writeoff_qty}: {need} had no stock on the place")
    else:
        set_status(c, ctx, "replan_request", req.id, "open", "done", extra={"done_at": DBNOW})
    result_lines = []
    for line_id, order_id in sorted(touched.items()):
        order = orders[order_id]
        ln = lock(c, "outbound_line", line_id, Msg("Order line"))
        got, missing = _allocate_lines(c, ctx, order, [ln], plan=plan)[line_id]
        result_lines.append({"line_id": line_id, "reallocated": got, "short": missing,
                             "line_status": _settle_line(c, ctx, order, line_id)})
    for order in orders.values():
        _order_progress(c, ctx, lock(c, "outbound_order", order.id, Msg("Order")))
    return {"request_id": req.id, "status": "cancelled" if req.reason == "count_shortage" and need > 0 else "done",
            "written_off": written, "lines": result_lines}


def _process_swap(c, ctx, r0):
    """reserved_by_other (K8): another allocation A on the scanned place swaps r0.qty with the requester B —
    A gets B's goods elsewhere, B the goods here; order lines and stock do not change, nobody is undelivered.
    When a swap is no longer possible (A or B picked or cancelled meanwhile), the request lapses."""
    ids = [r0.allocation_id, r0.for_allocation_id]
    rows = c.all(f"SELECT id, order_id, outbound_line_id, stock_id FROM {S}.allocation WHERE id IN (%(a)s, %(b)s)",
                 {"a": ids[0], "b": ids[1]})
    # M19: the allocation to which the swapped quantity is added (a second swap of the same requester at the same
    # place) — otherwise the requester would have two allocations of a piece each and a step with the whole quantity would end in over_pick
    p = {}
    merge = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' "
                     f"AND outbound_line_id IN ({in_list('l', [x.outbound_line_id for x in rows], p)}) "
                     f"AND stock_id IN ({in_list('s', [x.stock_id for x in rows], p)}) "
                     f"AND id NOT IN ({in_list('x', ids, p)})", p) if len(rows) == 2 else []
    orders = lock_ids(c, "outbound_order", [x.order_id for x in rows])
    lock_ids(c, "outbound_line", [x.outbound_line_id for x in rows])
    allocs = lock_ids(c, "allocation", ids + merge)
    req = lock(c, "replan_request", r0.id, Msg("Replan request"))    # S3: after allocations (cancellation releases it in this order)
    if req.status != "open":
        return {"request_id": req.id, "status": req.status}
    a, b = allocs.get(ids[0]), allocs.get(ids[1])
    swapped = Decimal(0)
    if a is not None and b is not None and a.status == b.status == "open" and a.stock_id != b.stock_id \
            and orders[b.order_id].status in ("released", "picking"):
        x = min(req.qty, a.qty - a.picked_qty - a.short_qty, b.qty - b.picked_qty - b.short_qty)
        if x > 0:
            lock_stock(c, [a.stock_id, b.stock_id])
            for old in (a, b):                      # sums of allocated on the stock rows do not change
                shrink_allocation(c, ctx, old, x, "swapped")
            for old, new_stock in ((a, b.stock_id), (b, a.stock_id)):
                same = [m for m in allocs.values() if m.id not in ids and m.status == "open"
                        and m.outbound_line_id == old.outbound_line_id and m.stock_id == new_stock
                        and m.task_id == old.task_id]
                if same:
                    c.execute(f"UPDATE {S}.allocation SET qty = qty + %(q)s WHERE id = %(id)s",
                              {"q": x, "id": same[0].id})
                    continue
                nid = insert(c, "allocation", dict(outbound_line_id=old.outbound_line_id, order_id=old.order_id,
                                                   stock_id=new_stock, item_id=old.item_id,
                                                   warehouse_id=old.warehouse_id, task_id=old.task_id, qty=x,
                                                   created_by=ctx.user_id))
                new_status(c, ctx, "allocation", nid, "open")
            swapped = x
    set_status(c, ctx, "replan_request", req.id, "open", "done", extra={"done_at": DBNOW})
    for order in orders.values():                   # K9: the order moves on even if the request lapsed
        _order_progress(c, ctx, lock(c, "outbound_order", order.id, Msg("Order")))
    return {"request_id": req.id, "status": "done", "swapped": swapped, "lines": []}
