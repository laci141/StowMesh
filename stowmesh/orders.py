"""Documents from the ERP: receipt and outbound order (R6, Z9, Z11) and a new version of an order (R2, Z28)."""
import json
from decimal import Decimal

from .core import (CONTESTING_REPLAN, DBNOW, D, S, DomainError, Msg, cancel_replans, emit, in_list, insert, lock, lock_ids,
                   lock_open, lock_stock, new_status, normalize_code, quantity, set_status, sets, shrink_allocation,
                   change_allocated, update)
from .outbound import _allocate_lines, _candidates, _order_progress, _settle_line, plan_candidates, plan_ids, refill_short
from .tasks import settle

COMMANDS = ("create_inbound_order", "create_outbound_order", "change_outbound_order", "set_order_priority")

PRIORITY_OPEN = ("new", "allocated", "short", "released", "picking")      # while it is being picked, the order makes sense


def set_order_priority(c, ctx, *, order_id, priority=None):
    """P9.1, P9.6: a person changes the priority of an order (0–100, usual 50); who and when is written and such a priority
    wins over the priority from a later version of the document from the ERP (change_outbound_order). priority=None cancels
    the manual priority: the priority from the ERP applies again (erp_priority, without it the usual 50) and from its later
    versions too. Every change and cancellation goes to event_log (order_priority) with who made it."""
    if priority is not None and (isinstance(priority, bool) or not isinstance(priority, int)
                                 or not 0 <= priority <= 100):
        raise DomainError("bad_payload", "The priority is a whole number 0–100 (usual 50)")
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status not in PRIORITY_OPEN:
        raise DomainError("bad_state", "Order {doc} is {status} — the priority no longer changes", doc=order.erp_doc_no,
                          status=order.status)
    manual = priority is not None
    if not manual:
        priority = 50 if order.erp_priority is None else order.erp_priority
    update(c, "outbound_order", order.id, {"priority": priority, "priority_set_by": ctx.user_id if manual else None,
                                           "priority_set_at": DBNOW if manual else None})
    insert(c, "event_log", dict(event_type="order_priority", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id,
                                payload=json.dumps({"order_id": order.id, "priority": priority, "manual": manual})),
           returning=False)
    return {"order_id": order.id, "priority": priority, "manual": manual}

# a new version applies only before the end of picking; after that the ERP already got pick.confirmed
VERSION_OPEN = ("new", "allocated", "short", "released", "picking")


def map_item(c, erp_system_id, erp_code):
    """R6: code from the ERP -> item; an unknown or ambiguous code stops only the line (Z9)."""
    sql = f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(erp)s AND erp_code = %(code)s"
    p = {"erp": erp_system_id, "code": erp_code}
    ids = c.column(sql, p)
    if not ids:
        # M5: the code binding is created by upsert_item under the lock of the ERP system — here we wait for an upsert in
        # progress and read the code again; otherwise the line would stay error and nobody would start its remapping
        lock(c, "erp_system", erp_system_id, Msg("ERP system"))
        ids = c.column(sql, p)
    if len(ids) == 1:
        return ids[0], None
    return None, (f"Unknown item code {erp_code}" if not ids else f"Code {erp_code} belongs to {len(ids)} items")


def _doc_lines(lines, zero=False):
    """Lines of a document from the ERP: (erp_line_id, code, quantity); erp_line_id is unique in the document (K2)."""
    out, seen = [], set()
    for ln in lines:
        lid, code, qty = ln
        lid = str(lid).strip()
        if not lid or lid in seen:
            raise DomainError("bad_payload", "ERP line {id} is empty or repeats in the document", id=repr(lid))
        seen.add(lid)
        out.append((lid, normalize_code(code), quantity(qty, zero=zero)))
    return out


REMAP = {"inbound_order": ("expected", "receiving", "received"), "outbound_order": ("new", "allocated", "short")}


def remap_error_lines(c, ctx, erp_system_id, code):
    """K7: lines of open documents with a code the warehouse did not know (error) are assigned when the item comes;
    the ERP gets order.ack with the new state of the lines. An order after allocation goes to short — an open line is
    re-allocated by the step after the commit, by a receipt of the item or by the scheduler (Y1)."""
    item_id, err = map_item(c, erp_system_id, code)
    if err:
        return []
    out = []
    for table, states in REMAP.items():
        lt = table.replace("order", "line")
        p = {"e": erp_system_id, "c": code}
        oids = c.column(f"SELECT DISTINCT o.id FROM {S}.{table} o JOIN {S}.{lt} l ON l.order_id = o.id "
                        "WHERE o.erp_system_id = %(e)s AND l.erp_item_code = %(c)s AND l.status = 'error' "
                        f"AND o.status IN ({in_list('s', states, p)}) ORDER BY o.id", p)
        for oid in oids:
            order = lock(c, table, oid, Msg("Document"))
            if order.status not in states:
                continue
            ids = c.column(f"SELECT id FROM {S}.{lt} WHERE order_id = %(o)s AND erp_item_code = %(c)s "
                           "AND status = 'error' ORDER BY id", {"o": oid, "c": code})
            for ln in lock_ids(c, lt, ids).values():
                if ln.status == "error":
                    set_status(c, ctx, lt, ln.id, "error", "open", f"artikel {code} z ERP",
                               extra={"item_id": item_id, "error_text": None})
            if table == "outbound_order" and order.status != "new":
                _order_progress(c, ctx, order)
                refill_short(c, ctx, order.warehouse_id, [item_id])    # Y1: an open line waits for re-allocation
            lines = c.all(f"SELECT id AS line_id, erp_line_id, erp_item_code, status, error_text FROM {S}.{lt} "
                          "WHERE order_id = %(o)s ORDER BY line_no", {"o": oid})
            emit(c, erp_system_id, "order.ack", table, oid, {"erp_doc_id": order.erp_doc_id,
                                                             "erp_version": order.erp_version,
                                                             "lines": [dict(r) for r in lines]})
            out.append({"kind": table, "order_id": oid})
    return out


def _new_doc(c, table, erp_system_id, erp_doc_id):
    """The same ERP document a second time = an understandable error at once (not 6 repetitions and a raw unique error).
    A change of a document is a new version of the same row (R2) — change_outbound_order."""
    v = c.scalar(f"SELECT erp_version FROM {S}.{table} WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s",
                 {"e": erp_system_id, "d": erp_doc_id})
    if v is not None:
        raise DomainError("duplicate_doc", "Document {doc} already exists (version {v})", doc=erp_doc_id, v=v)


def create_inbound_order(c, ctx, *, warehouse_id, erp_system_id, erp_doc_id, erp_doc_no, lines,
                         kind="purchase", hold_on_receipt=None, erp_version=1):
    """lines: [(erp_line_id, erp_item_code, qty_expected), …]"""
    _new_doc(c, "inbound_order", erp_system_id, erp_doc_id)
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id,
                                          erp_doc_id=erp_doc_id, erp_doc_no=erp_doc_no, kind=kind,
                                          hold_on_receipt=hold_on_receipt, erp_version=int(erp_version)))
    new_status(c, ctx, "inbound_order", oid, "expected")
    out = []
    for no, (erp_line_id, code, qty) in enumerate(_doc_lines(lines, zero=True), 1):
        item_id, err = map_item(c, erp_system_id, code)
        status = "error" if err else "open"
        lid = insert(c, "inbound_line", dict(order_id=oid, line_no=no, erp_line_id=erp_line_id, erp_item_code=code,
                                             item_id=item_id, qty_expected=qty, status=status, error_text=err))
        new_status(c, ctx, "inbound_line", lid, status)
        out.append({"line_id": lid, "status": status})
    return {"order_id": oid, "lines": out}


def _outbound_line(c, ctx, order_id, erp_system_id, no, erp_line_id, code, qty, note=None):
    item_id, err = map_item(c, erp_system_id, code)
    status = "error" if err else "open"
    lid = insert(c, "outbound_line", dict(order_id=order_id, line_no=no, erp_line_id=erp_line_id,
                                          erp_item_code=code, item_id=item_id, qty_ordered=qty,
                                          status=status, error_text=err, note=note))
    new_status(c, ctx, "outbound_line", lid, status)
    return lid, status


def _note(v, n, what):
    """A note from the ERP (P1.2, P1.4): the text as it came, empty = none; longer than the column is an error of the document."""
    v = str(v).strip()
    if len(v) > n:
        raise DomainError("bad_payload", "{what} has at most {n} characters", what=what, n=n)
    return v or None


def _line_notes(line_notes, lines):
    """{erp_line_id: note} for the lines of a document; a line that is not in the document is an error of the adapter."""
    ids = {lid for lid, _, _ in lines}
    out = {}
    for lid, v in (line_notes or {}).items():
        lid = str(lid).strip()
        if lid not in ids:
            raise DomainError("bad_payload", "A note for line {id}, which is not in the document", id=repr(lid))
        out[lid] = None if v is None else _note(v, 1000, Msg("Note of line {id}", id=lid))
    return out


def _header(customer_ref=None, ship_to=None, carrier_code=None, channel=None, due_at=None, attrs=None, note=None):
    """Fields of the order header supplied by the ERP adapter (docs/behaviour.md 3.5): the warehouse does not guess them."""
    out = {} if note is None else {"note": _note(note, 4000, Msg("Note of the order"))}
    for name, v, n in (("customer_ref", customer_ref, 100), ("carrier_code", carrier_code, 20), ("channel", channel, 40)):
        if v is not None:
            v = str(v).strip()
            if len(v) > n:
                raise DomainError("bad_payload", "{what} has at most {n} characters", what=name, n=n)
            out[name] = v or None
    for name, v in (("ship_to", ship_to), ("attrs", attrs)):
        if v is not None:
            if not isinstance(v, dict):
                raise DomainError("bad_payload", "{name} must be an object", name=name)
            out[name] = json.dumps(v, sort_keys=True, ensure_ascii=False)
    if due_at is not None:
        out["due_at"] = due_at
    return out


def create_outbound_order(c, ctx, *, warehouse_id, erp_system_id, erp_doc_id, erp_doc_no, lines, kind="sale",
                          priority=50, erp_version=1, customer_ref=None, ship_to=None, carrier_code=None,
                          channel=None, due_at=None, attrs=None, note=None, line_notes=None):
    """lines: [(erp_line_id, erp_item_code, qty_ordered), …]. customer_ref, ship_to, carrier_code, channel, due_at
    (dispatch time) and attrs (any fields from the ERP) are the basis for the picking rules and merging of shipments.
    note = note of the order, line_notes = {erp_line_id: note of the line} — the picker sees them on the scanner (P1.2, P1.4)."""
    _new_doc(c, "outbound_order", erp_system_id, erp_doc_id)
    doc = _doc_lines(lines)
    notes = _line_notes(line_notes, doc)
    oid = insert(c, "outbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id,
                                           erp_doc_id=erp_doc_id, erp_doc_no=erp_doc_no, kind=kind,
                                           priority=priority, erp_priority=priority, erp_version=int(erp_version),
                                           **_header(customer_ref, ship_to, carrier_code, channel, due_at, attrs,
                                                     note)))
    new_status(c, ctx, "outbound_order", oid, "new")
    out = []
    for no, (erp_line_id, code, qty) in enumerate(doc, 1):
        lid, status = _outbound_line(c, ctx, oid, erp_system_id, no, erp_line_id, code, qty, notes.get(erp_line_id))
        out.append({"line_id": lid, "status": status})
    return {"order_id": oid, "lines": out}


# ------------------------------------------------------------------ new version of an order

def release_allocations(c, ctx, allocs, reason, cancel=True):
    """Cancels the open rest of allocations (locked by the caller together with their stock and lines); tasks without
    an open allocation are closed. Returns {line_id: released}. cancel=False: replan requests are cancelled by
    the caller at once for all lines (T4)."""
    freed = {}
    for a in sorted(allocs, key=lambda x: x.id):
        rest = a.qty - a.picked_qty - a.short_qty
        if a.status != "open" or rest <= 0:
            continue
        shrink_allocation(c, ctx, a, rest, reason)
        change_allocated(c, a.stock_id, -rest)
        freed[a.outbound_line_id] = freed.get(a.outbound_line_id, Decimal(0)) + rest
    for line_id, q in sorted(freed.items()):
        c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                  {"q": q, "id": line_id})
        settle(c, ctx, line_id, reason)
    if cancel:
        cancel_replans(c, ctx, [a.id for a in allocs], f"Allocation released ({reason})")
    return freed


def _newest_cuts(allocs, q):
    """How much to take from which open allocation of the line to release q, from the newest: [(allocation, quantity)]."""
    out, left = [], q
    for a in sorted(allocs, key=lambda x: -x.id):
        if left <= 0:
            break
        x = min(a.qty - a.picked_qty - a.short_qty, left)
        if x > 0:
            out.append((a, x))
            left -= x
    return out


def _shrink_newest(c, ctx, allocs, q, reason):
    """Shrinks the open allocations of the line by q, from the newest (older FIFO allocations stay). Replan
    requests are cancelled by the caller (T4)."""
    cut = Decimal(0)
    for a, x in _newest_cuts(allocs, q):
        shrink_allocation(c, ctx, a, x, reason)
        change_allocated(c, a.stock_id, -x)
        cut += x
    return cut


def _line_cuts(ln, qty):
    """Changed quantity of a line: (how much to take from undelivered, how much from allocations) — a decrease releases undelivered first."""
    excess = ln.qty_allocated + ln.qty_picked + ln.qty_short - qty
    short_cut = min(ln.qty_short, max(excess, Decimal(0)))
    return short_cut, max(excess - short_cut, Decimal(0))


def _version_frees(old, wanted, by_line):
    """T2: stock the new version releases {stock_id: quantity} — the same computation as cancelling a line
    (release_allocations) and a decrease (_shrink_newest). The allocation plan counts it as free, so a new or
    increased line gets the goods the order just let go (a released order would otherwise stay short for good)."""
    out = {}
    for erp_line_id, ln in old.items():
        if ln.status == "cancelled":
            continue
        allocs = by_line.get(ln.id, [])
        if erp_line_id not in wanted:
            cuts = [(a, a.qty - a.picked_qty - a.short_qty) for a in allocs]
        elif wanted[erp_line_id] != ln.qty_ordered:
            cuts = _newest_cuts(allocs, _line_cuts(ln, wanted[erp_line_id])[1])
        else:
            continue
        for a, x in cuts:
            if x > 0:
                out[a.stock_id] = out.get(a.stock_id, Decimal(0)) + x
    return out


def _version_limits(c, order, frees, alloc_rows, priority, due_at):
    """How much an unreleased order may take of new allocations in a new version from an item it releases
    {item_id: qty}; an item without a competitor has no limit (J1: it keeps the goods at once in the same transaction). Competitors are
    those that re-allocation serves earlier (H1, A1): every competing replan request (CONTESTING_REPLAN
    — re-allocation processes it first regardless of the order of its order, Q1) — an allocation of another order needs
    its rest, a count shortage (A2) the write-off that the free goods of its location do not cover; then a short order
    with a higher rank (priority, due date, id; rank C by the header of the new version) with an open or undelivered
    line of the item. Limit = free goods of the item including those released − the need of competitors (X1: also goods that already
    lay free on the stock row; X2: only what competitors need is put aside for them)."""
    item_of = {a.stock_id: a.item_id for a in alloc_rows}
    items = sorted({item_of[sid] for sid in frees})
    if not items:
        return {}
    if due_at is None:
        due = "o.due_at IS NOT NULL OR (o.due_at IS NULL AND o.id < %(o)s)"
    else:
        due = "o.due_at < %(d)s OR (o.due_at = %(d)s AND o.id < %(o)s)"
    ahead = f"o.id <> %(o)s AND (o.priority > %(p)s OR (o.priority = %(p)s AND ({due})))"
    need, writeoff = {}, {}
    for k in range(0, len(items), 1000):                 # SQL Server: at most 2,100 parameters in a statement
        p = {"wh": order.warehouse_id, "o": order.id, "p": priority, **({"d": due_at} if due_at is not None else {})}
        cond = f"IN ({in_list('i', items[k:k + 1000], p)})"
        for r in c.all(
                f"SELECT a.item_id, SUM(a.qty - a.picked_qty - a.short_qty) AS q FROM {S}.allocation a "
                f"WHERE a.status = 'open' AND a.item_id {cond} AND a.order_id <> %(o)s "
                f"AND a.id IN (SELECT r.allocation_id FROM {S}.replan_request r WHERE r.warehouse_id = %(wh)s "
                f"AND r.item_id {cond} AND {CONTESTING_REPLAN}) GROUP BY a.item_id", p) + c.all(
                f"SELECT l.item_id, SUM(l.qty_ordered - l.qty_allocated - l.qty_picked - l.qty_short) AS q "
                f"FROM {S}.outbound_order o JOIN {S}.outbound_line l ON l.order_id = o.id "
                "WHERE o.warehouse_id = %(wh)s AND o.status = 'short' "
                f"AND l.status IN ('open', 'short') AND l.item_id {cond} AND {ahead} GROUP BY l.item_id", p):
            if D(r.q) > 0:
                need[r.item_id] = need.get(r.item_id, Decimal(0)) + D(r.q)
        for r in c.all(f"SELECT r.location_id, r.item_id, SUM(r.writeoff_qty) AS q FROM {S}.replan_request r "
                       f"WHERE r.warehouse_id = %(wh)s AND r.item_id {cond} AND r.allocation_id IS NULL "
                       f"AND r.writeoff_qty > 0 AND {CONTESTING_REPLAN} GROUP BY r.location_id, r.item_id", p):
            writeoff[(r.location_id, r.item_id)] = D(r.q)
    if writeoff:                    # A2: the write-off takes the free goods on the location first (released too), the rest allocations
        p = {}
        for st in c.all(f"SELECT id, location_id, item_id, qty - allocated_qty AS free FROM {S}.stock "
                        f"WHERE location_id IN ({in_list('l', sorted({x for x, _ in writeoff}), p)}) "
                        f"AND item_id IN ({in_list('i', sorted({i for _, i in writeoff}), p)})", p):
            key = (st.location_id, st.item_id)
            if key in writeoff:
                writeoff[key] -= D(st.free) + frees.get(st.id, 0)
        for (_, item_id), q in writeoff.items():
            if q > 0:
                need[item_id] = need.get(item_id, Decimal(0)) + q
    if not need:
        return {}
    pool = _candidates(c, order.warehouse_id, sorted(need), extra_free=frees)
    return {i: max(sum((x[1] for x in pool.get(i, [])), Decimal(0)) - q, Decimal(0)) for i, q in need.items()}


def _version_problems(order, old, new):
    """Reasons to reject a version (Z28 order.version.rejected); an empty list = the version can be applied."""
    if order.status not in VERSION_OPEN:
        return [f"The order is {order.status} — the change can no longer be applied"]
    out = []
    seen = set()
    for erp_line_id, code, qty in new:
        if erp_line_id in seen:
            out.append(f"Line {erp_line_id} is in the document twice")
        seen.add(erp_line_id)
        ln = old.get(erp_line_id)
        if ln is None:
            continue
        if ln.status == "cancelled":
            out.append(f"Line {erp_line_id} was cancelled — a new line needs a new ID")
        elif code != ln.erp_item_code:
            out.append(f"Line {erp_line_id}: change of item {ln.erp_item_code} -> {code} — cancel the line and send a new one")
        elif qty < ln.qty_picked:
            out.append(f"Line {erp_line_id}: {qty} is less than the picked {ln.qty_picked}")
        elif qty > ln.qty_ordered and ln.status == "picked":
            out.append(f"Line {erp_line_id} is picked — send an increase as a new line")
    for erp_line_id, ln in old.items():
        if erp_line_id not in seen and ln.status != "cancelled" and ln.qty_picked > 0:
            out.append(f"Line {erp_line_id}: picked {ln.qty_picked}, the line cannot be cancelled")
    return out


def _version_need(c, order, old, new):
    """Allocation need after applying a new version {item_id: qty} — the candidates must be locked together with the stock
    of the old allocations in one statement (R5). A changed line: new quantity − allocated − picked − undelivered
    (a decrease releases just enough so that the need is 0); a new line with a known item: the whole quantity."""
    out = {}
    for erp_line_id, code, qty in new:
        ln = old.get(erp_line_id)
        if ln is not None:
            if ln.status in ("cancelled", "error") or qty == ln.qty_ordered:
                continue
            item_id, q = ln.item_id, qty - ln.qty_allocated - ln.qty_picked - ln.qty_short
        else:
            item_id, err = map_item(c, order.erp_system_id, code)
            if err:
                continue
            q = qty
        if q > 0:
            out[item_id] = out.get(item_id, 0) + q
    return out


def change_outbound_order(c, ctx, *, order_id, erp_version, lines, priority=None, customer_ref=None, ship_to=None,
                          carrier_code=None, channel=None, due_at=None, attrs=None, note=None, line_notes=None):
    """A new version of an order from the ERP (R2): lines = the whole new document [(erp_line_id, erp_item_code, qty), …].
    line_notes like lines describes the whole new document (a line without a note loses it); None = the adapter does not
    send notes, they stay. note None = the header without a change of the note, empty = delete.
    Lines are paired by erp_line_id: a missing one is cancelled, a new one is added, a changed quantity is re-allocated
    (a decrease releases undelivered first, then the newest allocations). It applies whole or nothing: a decrease below
    picked, a change of the item on a line or an order after picking -> order.version.rejected, nothing changes.
    An older or the same version (repeated delivery) changes nothing."""
    v = int(erp_version)
    erp = c.scalar(f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id})
    codes = sorted({code for _, code, _ in _doc_lines(lines)})
    if erp is not None and codes:
        p = {"e": erp}
        known = set(c.column(f"SELECT erp_code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                             f"AND erp_code IN ({in_list('c', codes, p)})", p))
        if set(codes) - known:
            # U7: map_item locks the ERP system for an unknown code, upsert_item holds it and remapping wants the order —
            # the lock order is therefore the ERP system before the order
            lock(c, "erp_system", erp, Msg("ERP system"))
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if v <= order.erp_version:
        return {"order_id": order.id, "status": "stale" if v < order.erp_version else "already",
                "erp_version": order.erp_version}
    new = _doc_lines(lines)
    notes = None if line_notes is None else _line_notes(line_notes, new)
    old = {ln.erp_line_id: ln for ln in lock_ids(c, "outbound_line", c.column(
        f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s", {"o": order.id})).values()}
    problems = _version_problems(order, old, new)
    if problems:
        emit(c, order.erp_system_id, "order.version.rejected", "outbound_order", order.id,
             {"erp_doc_id": order.erp_doc_id, "erp_version": v, "current_version": order.erp_version,
              "reasons": problems})
        return {"order_id": order.id, "status": "rejected", "erp_version": order.erp_version, "reasons": problems}
    erp_priority = priority                     # P9.6: the priority from the ERP is remembered under a manual one too (applies after cancelling)
    if order.priority_set_by is not None:
        priority = None                         # P9.1: a priority changed by a person wins over the ERP

    reason = f"verzia {v}"
    live = {k: ln for k, ln in old.items() if ln.status not in ("cancelled", "error")}
    p = {}
    alloc_rows = lock_open(c, "allocation", f"outbound_line_id IN ({in_list('l', [ln.id for ln in live.values()], p)})",
                           p) if live else []                       # K10: a tag swap meanwhile
    by_line = {}
    for a in alloc_rows:
        by_line.setdefault(a.outbound_line_id, []).append(a)
    wanted = {lid: qty for lid, _, qty in new}
    plan, limit = None, {}
    if order.status != "new":
        frees = _version_frees(old, wanted, by_line)
        # H1: a released order keeps its own released goods; an unreleased one too for items without a competitor (J1),
        # otherwise it leaves free for competitors with a higher rank as much as they need (Q1, S5, X1–X3). H5: released
        # allocations are not a stop in allocation by distance
        if order.status not in ("released", "picking"):
            limit = _version_limits(c, order, frees, alloc_rows, order.priority if priority is None else priority,
                                    order.due_at if due_at is None else due_at)
        need = {i: min(q, limit.get(i, q)) for i, q in _version_need(c, order, old, new).items()}
        plan = plan_candidates(c, order.warehouse_id, need, order_id=order.id, extra_free=frees, leaving=frees)
    lock_stock(c, [a.stock_id for a in alloc_rows] + (plan_ids(plan) if plan else []))

    touched, changed, removed, added = [], 0, 0, 0
    freed_items = set()
    for erp_line_id, ln in sorted(old.items(), key=lambda kv: kv[1].id):
        if ln.status == "cancelled":
            continue
        if erp_line_id not in wanted:
            if release_allocations(c, ctx, by_line.get(ln.id, []), reason, cancel=False):
                freed_items.add(ln.item_id)
            set_status(c, ctx, "outbound_line", ln.id, ln.status, "cancelled", reason)
            removed += 1
            continue
        qty = wanted[erp_line_id]
        if qty == ln.qty_ordered:
            continue
        short_cut, cut = _line_cuts(ln, qty)
        alloc_cut = _shrink_newest(c, ctx, by_line.get(ln.id, []), cut, reason) if cut > 0 else Decimal(0)
        if alloc_cut > 0:
            freed_items.add(ln.item_id)
        c.execute(f"UPDATE {S}.outbound_line SET qty_ordered = %(q)s, qty_short = qty_short - %(s)s, "
                  "qty_allocated = qty_allocated - %(a)s WHERE id = %(id)s",
                  {"q": qty, "s": short_cut, "a": alloc_cut, "id": ln.id})
        changed += 1
        if ln.status != "error":
            touched.append(ln.id)
    # T4: requests of released allocations at once, locks in the order of id (by lines two versions locked crosswise)
    cancel_replans(c, ctx, [a.id for a in alloc_rows], f"Allocation released ({reason})")
    no = max((ln.line_no for ln in old.values()), default=0)
    for erp_line_id, code, qty in new:
        if erp_line_id in old:
            continue
        no += 1
        lid, status = _outbound_line(c, ctx, order.id, order.erp_system_id, no, erp_line_id, code, qty,
                                     (notes or {}).get(erp_line_id))
        added += 1
        if status == "open":
            touched.append(lid)
    if notes is not None:
        for erp_line_id, _, _ in new:
            ln = old.get(erp_line_id)
            if ln is not None and ln.note != notes.get(erp_line_id):
                c.execute(f"UPDATE {S}.outbound_line SET note = %(n)s WHERE id = %(id)s",
                          {"n": notes.get(erp_line_id), "id": ln.id})
    head = {"erp_version": v, **({"priority": priority} if priority is not None else {}),
            **({"erp_priority": erp_priority} if erp_priority is not None else {}),
            **_header(customer_ref, ship_to, carrier_code, channel, due_at, attrs, note)}
    hp = {"id": order.id}
    c.execute(f"UPDATE {S}.outbound_order SET {sets(c, head, hp)} WHERE id = %(id)s", hp)

    if order.status != "new":                   # an allocated order is re-allocated at once; a new one waits for allocate
        lines_now = list(lock_ids(c, "outbound_line", touched).values())
        _allocate_lines(c, ctx, order, [ln for ln in lines_now if ln.status != "cancelled"], plan=plan, limit=limit)
        for ln in lines_now:
            _settle_line(c, ctx, order, ln.id)
        status = _order_progress(c, ctx, lock(c, "outbound_order", order.id, Msg("Order")))
    else:
        status = "new"
    # S5: released goods are offered to short orders by priority as after a cancellation (Q3)
    refilled = refill_short(c, ctx, order.warehouse_id, sorted(freed_items)) if freed_items else []
    return {"order_id": order.id, "status": status, "erp_version": v, "changed": changed, "added": added,
            "removed": removed, "refilled": refilled}
