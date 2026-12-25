"""Work for the warehouse worker over HTTP: what to pick, what to put away from the ramp, what to count.

Picking goes by tasks (task, Z39): the scanner works with task_id, which survives a replan and
a tag swap; a row of the list = a place of the task (its open allocation). Putaway and counting are composed from
the state: stock on receiving locations and open count rounds. Order: first my work in progress, "Later"
at the end, then priority and due date, finally the route through the warehouse (walk_seq). Empty values always go to the end
(na PG aj MSSQL).
"""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from .. import putaway as putaway_mod
from ..core import S, in_list, receipt_location_id, setting
from ..parts import help_places
from .auth import Principal, staff, user
from .errors import ApiError
from .warehouse_scope import check_asked, check_row, list_filter, mine
from .reads import LIMIT, TOP, out, row_out
from .codes import task_codes

router = APIRouter(prefix="/v1/work", tags=["warehouse work"], dependencies=[Depends(staff)])
MAX = 500
COUNT_ROLES = frozenset(("counter", "supervisor"))   # like the commands count_scan, finish_location, recount_list
NORMAL_PRIORITY = 50   # default priority of an order (schema); higher = priority, on the scanner PRIORITY (V-L4)


def counter(who: Principal = Depends(user)) -> Principal:
    """The recount list reveals suspicious places (signals) — only counting and the supervisor see it (K23)."""
    if not who.roles & COUNT_ROLES:
        raise ApiError(403, "forbidden", "Counting is seen only by the role {roles}", roles=", ".join(sorted(COUNT_ROLES)))
    return who


def _last(col):
    """Sorting with empty values at the end — PG and MSSQL otherwise sort them the opposite way."""
    return f"CASE WHEN {col} IS NULL THEN 1 ELSE 0 END, {col}"


def _pick_rows(c, who, scope, order_id, run_id, limit, pick_area=None, others=False):
    """others (V-D5): orders in progress of other pickers too — candidates for help, filtered by _helpable.
    scope = list_filter of the warehouse (B3.4)."""
    p, where = {"me": who.user_id, "limit": limit, **scope[1]}, [scope[0]]
    other = "OR o.status = 'picking'" if others else ""
    if pick_area is not None:                    # V-D2: only the places of the part ('' = the main area)
        where.append("AND COALESCE(z.pick_area, '') = %(area)s")
        p["area"] = pick_area.strip()
    if order_id is not None:
        where.append("AND a.order_id = %(o)s")
        p["o"] = order_id
    if run_id is not None:                       # only the stops of the run (a part of the order in another zone has another run)
        where.append("AND t.pick_run_id = %(r)s")
        p["r"] = run_id
    return p, c.all(f"""
SELECT {TOP[c.dialect]} t.id AS task_id, t.status AS task_status, t.assigned_to, t.later_at, t.qty_done AS task_done,
       t.pick_run_id AS run_id, t.stop_seq, t.slot_no,
       a.order_id, o.warehouse_id, o.erp_doc_no, o.status AS order_status, o.priority, o.due_at,
       o.picker_id, a.outbound_line_id AS line_id, a.item_id, i.sku, i.name AS item_name, i.uom,
       i.pack_qty, i.critical, ln.note AS line_note, s.location_id, l.code AS location_code, l.kind AS location_kind, COALESCE(pl.code, l.code) AS place_code,
       COALESCE(pl.walk_seq, l.walk_seq) AS walk_seq, a.qty - a.picked_qty - a.short_qty AS qty_to_pick,
       z.pick_area
  FROM {S}.allocation a
  JOIN {S}.task t ON t.id = a.task_id
  JOIN {S}.outbound_order o ON o.id = a.order_id
  JOIN {S}.outbound_line ln ON ln.id = a.outbound_line_id
  JOIN {S}.item i ON i.id = a.item_id
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  LEFT JOIN {S}.zone z ON z.id = COALESCE(l.zone_id, pl.zone_id)
 WHERE a.status = 'open' AND o.status IN ('released', 'picking')
   AND (o.picker_id IS NULL OR o.picker_id = %(me)s {other}
        OR EXISTS (SELECT 1 FROM {S}.order_part op WHERE op.outbound_order_id = o.id AND op.picker_id = %(me)s))
   AND a.qty > a.picked_qty + a.short_qty
   AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.allocation_id = a.id AND r.status = 'open')
   AND (t.pick_run_id IS NULL
        OR NOT EXISTS (SELECT 1 FROM {S}.setting st WHERE st.warehouse_id = o.warehouse_id
                        AND st.name = 'pick_assign' AND st.value = 'push')
        OR EXISTS (SELECT 1 FROM {S}.pick_run pr WHERE pr.id = t.pick_run_id AND pr.assigned_to = %(me)s
                    AND pr.status IN ('assigned', 'in_progress')))
   {' '.join(where)}
 ORDER BY CASE WHEN o.picker_id = %(me)s THEN 0 ELSE 1 END, CASE WHEN t.later_at IS NULL THEN 0 ELSE 1 END,
          t.later_at, o.priority DESC, {_last('o.due_at')}, a.order_id, {_last('t.stop_seq')},
          {_last('COALESCE(pl.walk_seq, l.walk_seq)')}, COALESCE(pl.code, l.code), t.id, a.id {LIMIT[c.dialect]}""", p)


def _parts(c, order_ids):
    """Parts of split orders (V-D2): {order: {area: [picker…]}}."""
    out, ids = {}, sorted(order_ids)
    for k in range(0, len(ids), 500):
        p = {}
        for r in c.all(f"SELECT outbound_order_id, pick_area, picker_id FROM {S}.order_part "
                       f"WHERE outbound_order_id IN ({in_list('o', ids[k:k + 500], p)}) ORDER BY id", p):
            out.setdefault(r.outbound_order_id, {}).setdefault(r.pick_area, []).append(r.picker_id)
    return out


def _not_taken(rows, parts, me):
    """Places without parts taken by another picker (V-D2: a part locks only its places). An order with a helper
    (V-D5) has the picker in the header — the places are not split, _helpable filters it."""
    return [r for r in rows if r.picker_id is not None or me in parts.get(r.order_id, {}).get(r.pick_area, [me])]


def _helpable(c, rows, parts, me):
    """V-D5: an order in progress of another picker (I have no part in it) stays only when it has at least pick_help_places
    open places. Returns (rows, orders to help with)."""
    foreign = {}
    for r in rows:
        if r.picker_id not in (None, me) and not any(me in us for us in parts.get(r.order_id, {}).values()):
            foreign.setdefault(r.order_id, []).append(r)
    limits = {wh: help_places(c, wh) for wh in {rs[0].warehouse_id for rs in foreign.values()}}
    ok = {o for o, rs in foreign.items() if limits[rs[0].warehouse_id] and len(rs) >= limits[rs[0].warehouse_id]}
    return [r for r in rows if r.order_id not in foreign or r.order_id in ok], ok


def _area_sql(pick_area, p):
    if pick_area is None:
        return "", ""
    p["area"] = pick_area.strip()
    return (f"LEFT JOIN {S}.location pl ON pl.id = l.parent_id "
            f"LEFT JOIN {S}.zone z ON z.id = COALESCE(l.zone_id, pl.zone_id)",
            "AND COALESCE(z.pick_area, '') = %(area)s")


@router.get("/pick", summary="What to pick: places of open tasks of released orders in route order")
def pick(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
         order_id: int | None = None, run_id: int | None = None, pick_area: str | None = None,
         limit: int = Query(200, ge=1, le=MAX)):
    """pick_area (V-D2): only the places of the part of a split order in that area ('' = the main area)."""
    with request.app.state.db.connect() as c:
        me = who.user_id
        if order_id is not None:
            check_row(request, who, c.scalar(f"SELECT warehouse_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id}))
        one_order = order_id is not None          # the whole order: a helper needs the end of the route, not the first limit
        scope = list_filter(request, who, warehouse_id, "a.warehouse_id")
        p, rows = _pick_rows(c, who, scope, order_id, run_id, 20000 if one_order else limit, pick_area,
                             others=one_order)
        parts = _parts(c, {r.order_id for r in rows} | ({order_id} if one_order else set()))
        rows, _ = _helpable(c, _not_taken(rows, parts, me), parts, me)
        if one_order and rows and rows[0].picker_id not in (None, me):
            rows = rows[::-1]                     # V-D5: the helper goes from the end of the route, the original picker from the start
        out = {"rows": [row_out(r) for r in rows[:limit]]}
        if order_id is not None or run_id is not None:      # B2: one document — its codes read without the network
            out["codes"] = task_codes(c, {r.item_id for r in rows[:limit]}, {r.location_id for r in rows[:limit]})
        if order_id is not None:
            area = None if pick_area is None else (pick_area.strip() or None)
            mine = c.scalar(f"SELECT MIN(id) FROM {S}.order_part WHERE outbound_order_id = %(o)s AND picker_id = %(u)s "
                            f"AND COALESCE(pick_area, '') = %(a)s", {"o": order_id, "u": me, "a": area or ""}) \
                if order_id in parts else None
            # the open parcel of the order (for a split one the parcel of my part, V-D3): after returning to the document it continues into it
            # a part I do not have yet (area B, help) has no parcel: not a parcel of another part, the scanner would refuse that
            own = "AND order_part_id = %(part)s" if mine is not None else ""
            parcel = None if mine is None and pick_area is not None else c.one(
                f"SELECT {TOP[c.dialect]} id, sscc FROM {S}.parcel WHERE outbound_order_id = %(o)s "
                f"AND status = 'open' {own} ORDER BY id DESC {LIMIT[c.dialect]}",
                {"o": order_id, "limit": 1, "part": mine})
            out["parcel"] = None if parcel is None else {"parcel_id": parcel.id, "sscc": parcel.sscc}
            out["note"] = _notes(c, [order_id]).get(order_id)          # P1.2: shown when the order is opened
            # places of the whole order (runs, parts): the counter does not start from zero after returning to the document
            run = "AND t.pick_run_id = %(r)s" if run_id is not None else ""
            join, area_where = _area_sql(pick_area, p)
            n = c.one(f"""
SELECT COALESCE(SUM(CASE WHEN a.status = 'done' THEN 1 ELSE 0 END), 0) AS done,
       COALESCE(SUM(CASE WHEN a.status <> 'cancelled' THEN 1 ELSE 0 END), 0) AS total
  FROM {S}.allocation a JOIN {S}.task t ON t.id = a.task_id
  JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location l ON l.id = s.location_id {join}
 WHERE a.order_id = %(o)s {run} {area_where}""", p)
            out["places"] = {"done": int(n.done), "total": int(n.total)}
            if order_id in parts or pick_area is not None:
                out["parts"] = _left_parts(c, order_id, parts.get(order_id, {}))
    return out


def _left_parts(c, order_id, taken):
    """V-D4: what is still left of a split order — per area: who works on it and how many places are missing."""
    left = {r.pick_area: int(r.n) for r in c.all(f"""
SELECT z.pick_area, COUNT(*) AS n FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  JOIN {S}.zone z ON z.id = COALESCE(l.zone_id, pl.zone_id)
 WHERE a.order_id = %(o)s AND a.status = 'open' AND a.qty > a.picked_qty + a.short_qty
 GROUP BY z.pick_area""", {"o": order_id})}
    users = {}
    ids = sorted({u for us in taken.values() for u in us})
    if ids:
        p = {}
        users = {r.id: r.display_name for r in c.all(
            f"SELECT id, display_name FROM {S}.app_user WHERE id IN ({in_list('u', ids, p)})", p)}
    return [{"pick_area": a, "pickers": [users.get(u) for u in taken.get(a, [])], "places_left": n}
            for a, n in sorted(left.items(), key=lambda x: (x[0] is not None, x[0] or ""))]


def _customers(c, order_ids):
    """Whom the order goes to, as the worker knows it (paper test 16.12.: the document number tells them nothing): the name from the
    delivery address from the ERP, otherwise the customer reference. The warehouse does not keep customers — only what the ERP adapter sent."""
    out = {}
    ids = sorted(order_ids)
    for k in range(0, len(ids), 500):
        p = {}
        for r in c.all(f"SELECT id, customer_ref, ship_to FROM {S}.outbound_order "
                       f"WHERE id IN ({in_list('o', ids[k:k + 500], p)})", p):
            ship = r.ship_to if isinstance(r.ship_to, dict) else json.loads(r.ship_to or "{}")
            name = ship.get("name") if isinstance(ship, dict) else None
            out[r.id] = (str(name).strip() if name else None) or r.customer_ref
    return out


def _notes(c, order_ids):
    """Notes of orders from the ERP (P1.2): {order_id: text} only for orders that have a note."""
    out = {}
    ids = sorted(order_ids)
    for k in range(0, len(ids), 500):
        p = {}
        for r in c.all(f"SELECT id, note FROM {S}.outbound_order WHERE note IS NOT NULL "
                       f"AND id IN ({in_list('o', ids[k:k + 500], p)})", p):
            out[r.id] = r.note
    return out


def _pickers(c, rows, parts, orders):
    """V-D5: who already works on the order to help with — the picker from the header and the pickers of its parts, by name."""
    ids = {o: [] for o in orders}
    for r in rows:
        if r.order_id in ids and not ids[r.order_id]:
            ids[r.order_id] = [r.picker_id] + [u for us in parts.get(r.order_id, {}).values() for u in us
                                               if u != r.picker_id]
    every = sorted({u for us in ids.values() for u in us})
    if not every:
        return {}
    p = {}
    names = {r.id: r.display_name for r in c.all(
        f"SELECT id, display_name FROM {S}.app_user WHERE id IN ({in_list('u', every, p)})", p)}
    return {o: [names.get(u) for u in us] for o, us in ids.items()}


@router.get("/pick/orders", summary="What to pick by order: one order = one row (the places only inside it)")
def pick_orders(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
                limit: int = Query(200, ge=1, le=MAX)):
    """Pilot 16.12.: with hundreds of rows the list of places is confusing — the worker chooses an order. Order as
    /pick (my work in progress, then priority, due date, route); the first place = where the order starts."""
    me = who.user_id
    with request.app.state.db.connect() as c:
        scope = list_filter(request, who, warehouse_id, "a.warehouse_id")
        _, rows = _pick_rows(c, who, scope, None, None, 20000, others=True)
        parts = _parts(c, {r.order_id for r in rows})
        rows, help_orders = _helpable(c, _not_taken(rows, parts, me), parts, me)
        customers = _customers(c, {r.order_id for r in rows})
        notes = _notes(c, {r.order_id for r in rows})
        pickers = _pickers(c, rows, parts, help_orders)
    areas = {}
    for r in rows:
        areas.setdefault(r.order_id, set()).add(r.pick_area)
    split = {o for o, a in areas.items() if len(a) > 1} | set(parts)      # V-D2: a row per part
    orders = {}
    for r in rows:
        key = (r.order_id, r.pick_area if r.order_id in split else None)
        o = orders.get(key)
        if o is None:
            in_split = r.order_id in split
            o = orders[key] = {
                "order_id": r.order_id, "erp_doc_no": r.erp_doc_no, "customer": customers.get(r.order_id),
                "note": notes.get(r.order_id),
                "priority": r.priority, "urgent": r.priority > NORMAL_PRIORITY, "due_at": out(r.due_at),
                "mine": me in parts.get(r.order_id, {}).get(r.pick_area, []) if in_split else r.picker_id == me,
                "split": in_split, "pick_area": r.pick_area,
                "help": r.order_id in help_orders, "pickers": pickers.get(r.order_id, []),   # V-D5: help
                "first_place": r.place_code, "places": 0, "later": 0, "units": {}}
        o["places"] += 1
        o["later"] += r.later_at is not None
        o["units"][r.uom] = o["units"].get(r.uom, 0) + r.qty_to_pick
    res = sorted(orders.values(), key=lambda o: not o["mine"])[:limit]   # my part in progress on top as an order
    # an order in progress shows its open parcel (V-L3: "in progress · parcel …0100"); a part the parcel of its part
    mine = sorted({o["order_id"] for o in res if o["mine"]})
    open_parcels = {}
    if mine:
        with request.app.state.db.connect() as c:
            for k in range(0, len(mine), 500):
                p = {}
                for r in c.all(f"SELECT pa.outbound_order_id, pa.sscc, op.pick_area, op.picker_id FROM {S}.parcel pa "
                               f"LEFT JOIN {S}.order_part op ON op.id = pa.order_part_id WHERE pa.status = 'open' "
                               f"AND pa.outbound_order_id IN ({in_list('o', mine[k:k + 500], p)}) ORDER BY pa.id", p):
                    if r.picker_id is None:
                        open_parcels[(r.outbound_order_id, None)] = r.sscc
                    elif r.picker_id == me:
                        open_parcels[(r.outbound_order_id, r.pick_area)] = r.sscc
    for o in res:
        o["units"] = [{"uom": u, "qty": out(q)} for u, q in o["units"].items()]
        o["open_parcel"] = open_parcels.get((o["order_id"], o["pick_area"] if o["split"] else None))
        o["done"] = False
    with request.app.state.db.connect() as c:
        res = _done_open(c, me, list_filter(request, who, warehouse_id, "o.warehouse_id"), {(o["order_id"], o["pick_area"] if o["split"] else None) for o in res}) + res
    return {"rows": res[:limit]}


def _done_open(c, me, scope, listed):
    """My picked order (part) whose parcel is still open: it stays on top of the list until I close the parcel —
    otherwise the worker does not return to it (test #70 R2: Back after the last piece, parcel …0155 stayed open)."""
    wh, p = scope[0], {"me": me, **scope[1]}
    rows = c.all(f"""
SELECT pa.outbound_order_id, pa.sscc, pa.order_part_id, op.pick_area, o.erp_doc_no, o.priority, o.due_at
  FROM {S}.parcel pa
  JOIN {S}.outbound_order o ON o.id = pa.outbound_order_id
  LEFT JOIN {S}.order_part op ON op.id = pa.order_part_id
 WHERE pa.status = 'open' AND o.status NOT IN ('cancelled', 'cancel_pending')
   AND (op.picker_id = %(me)s OR (pa.order_part_id IS NULL AND o.picker_id = %(me)s)){wh}
 ORDER BY pa.id""", p)
    found = {}
    for r in rows:
        key = (r.outbound_order_id, r.pick_area if r.order_part_id is not None else None)
        if key not in listed:
            found[key] = r                                  # the last open parcel of the order (part)
    if not found:
        return []
    customers = _customers(c, {o for o, _ in found})
    notes = _notes(c, {o for o, _ in found})
    return [{"order_id": o, "erp_doc_no": r.erp_doc_no, "customer": customers.get(o), "note": notes.get(o),
             "priority": r.priority, "urgent": r.priority > NORMAL_PRIORITY, "due_at": out(r.due_at),
             "mine": True, "split": r.order_part_id is not None, "pick_area": area, "help": False, "pickers": [],
             "first_place": None, "places": 0, "later": 0, "units": [], "open_parcel": r.sscc, "done": True}
            for (o, area), r in found.items()]


@router.get("/parcel-checks", summary="Parcel checks the office assigned to me or to anybody (V-C1)")
def parcel_checks(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None):
    wh, scope = list_filter(request, who, warehouse_id, "k.warehouse_id")
    p = {"u": who.user_id, **scope}
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT k.id AS check_id, k.parcel_id, pa.sscc, pa.status AS parcel_status, k.mode, k.note, k.created_at,
       u.display_name AS created_name, k.assigned_to, pa.outbound_order_id, o.erp_doc_no
  FROM {S}.parcel_check k
  JOIN {S}.parcel pa ON pa.id = k.parcel_id
  JOIN {S}.app_user u ON u.id = k.created_by
  LEFT JOIN {S}.outbound_order o ON o.id = pa.outbound_order_id
 WHERE k.status = 'assigned' AND (k.assigned_to = %(u)s OR k.assigned_to IS NULL){wh}
 ORDER BY {_last('k.assigned_to')}, k.id""", p)
        customers = _customers(c, {r.outbound_order_id for r in rows if r.outbound_order_id is not None})
    return {"rows": [{**row_out(r), "mine": r.assigned_to == who.user_id,
                      "customer": customers.get(r.outbound_order_id)} for r in rows]}


HISTORY_SIGNALS = ("not_found", "pick_short")   # "Not found" and less at the place


def _parcel_goods(c, parcel_ids):
    """Content of parcels: goods in the parcel, a shipped parcel by the shipping movements."""
    goods = {}
    if not parcel_ids:
        return goods
    p = {}
    ids = in_list("p", sorted(parcel_ids), p)
    for r in c.all(f"""
SELECT x.parcel_id, x.item_id, i.sku, i.name AS item_name, i.uom, SUM(x.qty) AS qty
  FROM (SELECT parcel_id, item_id, qty FROM {S}.stock WHERE parcel_id IN ({ids}) AND qty > 0
        UNION ALL
        SELECT from_parcel_id, item_id, qty FROM {S}.stock_movement WHERE kind = 'ship' AND from_parcel_id IN ({ids})) x
  JOIN {S}.item i ON i.id = x.item_id
 GROUP BY x.parcel_id, x.item_id, i.sku, i.name, i.uom
 ORDER BY x.parcel_id, i.sku""", p):
        goods.setdefault(r.parcel_id, []).append({"item_id": r.item_id, "sku": r.sku, "item_name": r.item_name,
                                                  "uom": r.uom, "qty": out(r.qty)})
    return goods


@router.get("/my-history", summary="My history: what the logged-in person did since since (by default today), newest first")
def my_history(request: Request, who: Principal = Depends(user), since: datetime | None = None,
               limit: int = Query(300, ge=1, le=MAX)):
    """Only own operations and only reading (18.12.): movements (picked, receipt, putaway, count, issue,
    loans…), closed parcels with content and "Not found" / less at the place. since = the start of the day on the scanner."""
    if since is None:
        since = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    p = {"u": who.user_id, "since": since, "limit": limit}
    with request.app.state.db.connect() as c:
        moves = c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.occurred_at AS at, m.kind, m.item_id, i.sku, i.name AS item_name, i.uom, m.qty,
       lf.code AS from_location_code, COALESCE(pf.code, lf.code) AS from_place_code,
       lt.code AS to_location_code, COALESCE(pt.code, lt.code) AS to_place_code,
       COALESCE(oo.erp_doc_no, io.erp_doc_no, si.issue_no, ln.loan_no) AS doc_no,
       COALESCE(tp.sscc, fp.sscc) AS sscc, m.reason_code
  FROM {S}.stock_movement m
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id
  LEFT JOIN {S}.location lt ON lt.id = m.to_location_id
  LEFT JOIN {S}.location pf ON pf.id = lf.parent_id
  LEFT JOIN {S}.location pt ON pt.id = lt.parent_id
  LEFT JOIN {S}.outbound_line ol ON ol.id = m.outbound_line_id
  LEFT JOIN {S}.outbound_order oo ON oo.id = ol.order_id
  LEFT JOIN {S}.inbound_line il ON il.id = m.inbound_line_id
  LEFT JOIN {S}.inbound_order io ON io.id = il.order_id
  LEFT JOIN {S}.stock_issue si ON si.id = m.issue_id
  LEFT JOIN {S}.loan ln ON ln.id = m.loan_id
  LEFT JOIN {S}.parcel tp ON tp.id = m.to_parcel_id
  LEFT JOIN {S}.parcel fp ON fp.id = m.from_parcel_id
 WHERE m.user_id = %(u)s AND m.occurred_at >= %(since)s
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", p)
        parcels = c.all(f"""
SELECT h.id, h.changed_at AS at, pa.id AS parcel_id, pa.sscc, pa.status AS parcel_status, o.erp_doc_no AS doc_no
  FROM {S}.status_history h
  JOIN {S}.parcel pa ON pa.id = h.entity_id
  LEFT JOIN {S}.outbound_order o ON o.id = pa.outbound_order_id
 WHERE h.entity = 'parcel' AND h.to_status = 'closed' AND h.user_id = %(u)s AND h.changed_at >= %(since)s""", p)
        goods = _parcel_goods(c, {r.parcel_id for r in parcels})
        q = dict(p)
        signals = c.all(f"""
SELECT s.id, s.occurred_at AS at, s.kind, s.item_id, i.sku, i.name AS item_name, i.uom,
       l.code AS location_code, COALESCE(pl.code, l.code) AS place_code
  FROM {S}.stock_signal s
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  LEFT JOIN {S}.item i ON i.id = s.item_id
 WHERE s.user_id = %(u)s AND s.occurred_at >= %(since)s AND s.kind IN ({in_list('k', HISTORY_SIGNALS, q)})""", q)
    rows = [(r.at, 0, {"type": "move", **row_out(r)}) for r in moves]
    rows += [(r.at, 1, {"type": "parcel", **row_out(r), "goods": goods.get(r.parcel_id, [])}) for r in parcels]
    rows += [(r.at, 0, {"type": "signal", **row_out(r)}) for r in signals]
    rows.sort(key=lambda x: x[:2], reverse=True)   # newest first; closing a parcel above its pieces
    return {"since": out(since), "rows": [x[2] for x in rows], "more": len(moves) == limit}


@router.get("/tasks/{task_id}", summary="Task: its state and places now (after a replan the places change, the ID does not)")
def task(task_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        t = c.one(f"""
SELECT t.id AS task_id, t.kind, t.status, t.cancel_reason, t.warehouse_id, t.item_id, i.sku, i.name AS item_name,
       i.uom, t.outbound_order_id AS order_id, o.erp_doc_no, t.outbound_line_id AS line_id, t.qty_done,
       t.assigned_to, t.later_at, t.created_at, t.done_at
  FROM {S}.task t
  LEFT JOIN {S}.item i ON i.id = t.item_id
  LEFT JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
 WHERE t.id = %(t)s""", {"t": task_id})
        if t is None:
            raise ApiError(404, "not_found", "Task {id} does not exist", id=task_id)
        check_row(request, who, t.warehouse_id, "Task {id} does not exist", id=task_id)
        places = c.all(f"""
SELECT s.location_id, l.code AS location_code, l.kind AS location_kind, COALESCE(pl.code, l.code) AS place_code,
       COALESCE(pl.walk_seq, l.walk_seq) AS walk_seq, a.qty - a.picked_qty - a.short_qty AS qty_to_pick
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE a.task_id = %(t)s AND a.status = 'open'
 ORDER BY {_last('COALESCE(pl.walk_seq, l.walk_seq)')}, COALESCE(pl.code, l.code), a.id""", {"t": task_id})
    return {**row_out(t), "places": [row_out(r) for r in places]}


PUTAWAY_PAGE = 30     # rows of a move list with suggestions (review v19 #2 A4: the shown page, not 200 rows)


def _waiting(c, p, scope, location_id, item_id):
    """The stock waiting to be moved — FROM and WHERE: the ramp (receiving places and the receipt location of a
    warehouse — received without a scanned place) or one source location; the parameters go into p. The source
    locations (the places without a parent and the tags on them) are found first and the stock joined to them by its
    location, not filtered through the view location_effective: an OR over its columns read every stock row of the
    database (A4 on SQL Server: 52 of 55 ms of the list)."""
    if location_id is not None:
        place, p["src"] = "x.id = %(src)s", location_id
    else:
        rl = [x for x in (receipt_location_id(c, w) for w in c.column(f"SELECT id FROM {S}.warehouse")) if x]
        place = f"(x.kind = 'receiving' OR x.id IN ({in_list('rl', rl, p)}))" if rl else "x.kind = 'receiving'"
    src = (f"{S}.stock s JOIN (SELECT x.id FROM {S}.location x WHERE x.parent_id IS NULL AND {place} UNION ALL "
           f"SELECT t.id FROM {S}.location t JOIN {S}.location x ON x.id = t.parent_id WHERE {place}) src "
           f"ON src.id = s.location_id")
    where = "s.qty > 0" + scope[0]
    p.update(scope[1])
    if item_id:
        where += f" AND s.item_id IN ({in_list('it', item_id, p)})"
    return src, where


def _count_waiting(c, waiting, p):
    return c.scalar(f"SELECT COUNT(*) FROM {waiting[0]} WHERE {waiting[1]}", p)


@router.get("/putaway/count", summary="How many stock rows wait to be moved (the home tile): one COUNT, no suggestions "
                                       "(review v19 #2 A4)")
def putaway_count(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
                  location_id: int | None = None):
    p = {}
    with request.app.state.db.connect() as c:
        return {"total": _count_waiting(c, _waiting(c, p, list_filter(request, who, warehouse_id, "s.warehouse_id"), location_id, None), p)}


@router.get("/putaway", summary="What to move: stock on the ramp (or on one source location — a cart, a place) with "
                                 "the suggested place, in the route order of the suggestions (Z91, Z92)")
def putaway(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
            location_id: int | None = None, item_id: list[int] | None = Query(None),
            limit: int = Query(PUTAWAY_PAGE, ge=1, le=MAX)):
    """item_id = only these items: the scanned item is found also on a source with more rows than the limit (the
    receipt location of Dielňa holds 1600 rows of the take-over). Suggestions only for the rows of the answer (review
    v19 #2 A4: 20 workers reading 200 rows each at once took 37 s on SQL Server); the count = GET putaway/count."""
    p = {}
    with request.app.state.db.connect() as c:
        waiting = _waiting(c, p, list_filter(request, who, warehouse_id, "s.warehouse_id"), location_id, item_id)
        p_rows = {**p, "limit": limit}
        # the page is chosen first, the details are read only for its rows (a ramp of 2 000 rows, 20 workers at once)
        rows = c.all(f"""
SELECT s.id AS stock_id, s.warehouse_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id,
       s.location_id, le.code AS location_code, le.kind AS location_kind, le.effective_id AS place_id,
       le.effective_code AS place_code, le.effective_kind AS place_kind, s.hold_code, s.qty, s.allocated_qty,
       CASE WHEN lt.receipt_part_id IS NOT NULL AND lt.erp_confirmed_at IS NULL THEN 1 ELSE 0 END AS erp_pending,
       lt.received_at, il.order_id, io.erp_doc_no
  FROM (SELECT {TOP[c.dialect]} s.id FROM {waiting[0]} JOIN {S}.lot lt ON lt.id = s.lot_id
         WHERE {waiting[1]} ORDER BY lt.received_at, s.id {LIMIT[c.dialect]}) page
  JOIN {S}.stock s ON s.id = page.id
  JOIN {S}.item i ON i.id = s.item_id
  JOIN {S}.lot lt ON lt.id = s.lot_id
  LEFT JOIN {S}.inbound_line il ON il.id = lt.inbound_line_id
  LEFT JOIN {S}.inbound_order io ON io.id = il.order_id
  JOIN {S}.location_effective le ON le.id = s.location_id
 ORDER BY lt.received_at, s.id""", p_rows)
        # all rows waiting, not only the listed ones (Dielňa: 1600 rows on the receipt location)
        total = len(rows) if len(rows) < limit else _count_waiting(c, waiting, p)
        # by the warehouse, the source and the item (review v19 S1: one item on two ramps keeps the place nearest to
        # each); only reads — the place is held when the worker takes the row (POST putaway/hold, review v19 V5)
        sug, walk = {}, {}
        for wh in sorted({r.warehouse_id for r in rows}):
            got = putaway_mod.suggest_from(c, wh, [(r.item_id, r.place_id) for r in rows if r.warehouse_id == wh],
                                           exclude=location_id)
            for (item, src), v in got.items():
                walk[(wh, item, src)] = v.pop("walk")
                sug[(wh, item, src)] = v
        places = {r.location_id for r in rows}
        for v in sug.values():
            places.update(x.get("location_id") for x in [v, *(v.get("others") or [])] if isinstance(x, dict))
        codes = task_codes(c, {r.item_id for r in rows}, places)
    key = lambda r: (r["warehouse_id"], r["item_id"], r["place_id"])   # noqa: E731
    out = [{**row_out(r), "erp_pending": bool(r.erp_pending)} for r in rows]
    for x in out:
        x["suggestion"] = sug[key(x)]
    # the walk order of the suggested places; rows without a suggestion last (in the order of receiving)
    out.sort(key=lambda x: (walk[key(x)] is None, walk[key(x)] or ()))
    return {"rows": out, "total": total, "codes": codes}


class HoldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stock_id: int


@router.post("/putaway/hold", summary="The worker takes a row of a move: its suggestion, an empty place held for the "
                                      "item a while (review v19 V5, M3)")
def putaway_hold(body: HoldRequest, request: Request, who: Principal = Depends(user)):
    """The list (GET putaway) only reads; this short write holds the suggested empty place for the item so another
    worker does not get it for another item. held = false: a place of the item (nothing to hold), holding is off
    (putaway_reserve_min 0), or the place could not be secured — then no empty place is suggested."""
    with request.app.state.db.connect() as c:
        s = c.one(f"""
SELECT s.warehouse_id, s.item_id, le.effective_id AS place_id FROM {S}.stock s
  JOIN {S}.location_effective le ON le.id = s.location_id WHERE s.id = %(s)s AND s.qty > 0""", {"s": body.stock_id})
        if s is None:
            raise ApiError(404, "not_found", "Stock {id} not found", id=body.stock_id)
        check_row(request, who, s.warehouse_id, "Stock {id} not found", id=body.stock_id)
        got = putaway_mod.hold(c, s.warehouse_id, s.item_id, s.place_id, who.user_id)
    got.pop("walk")
    return {"stock_id": body.stock_id, "suggestion": got}


@router.get("/putaway-carts", summary="Carts without a picking run that carry goods (goods on their way to places)")
def putaway_carts(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None):
    whs = mine(request, who)
    with request.app.state.db.connect() as c:
        rows = putaway_mod.carts(c, check_asked(request, who, warehouse_id))
    return {"rows": [row_out(r) for r in rows if whs is None or r.warehouse_id in whs]}


LEAD_ROLES = frozenset(("supervisor", "office"))


def lead(who: Principal = Depends(user)) -> Principal:
    if not who.roles & LEAD_ROLES:
        raise ApiError(403, "forbidden", "The overview is seen only by the role {roles}", roles=", ".join(sorted(LEAD_ROLES)))
    return who


@router.get("/replans", summary="Replan requests for the supervisor: open ones (oldest first) or all")
def replans(request: Request, who: Principal = Depends(lead), warehouse_id: int | None = None,
            status: str = Query("open", pattern="^(open|done|cancelled|all)$"),
            limit: int = Query(200, ge=1, le=MAX)):
    """M1: a request is processed right after the step, otherwise the scheduler takes it (wave_tick); open longer means
    a problem — the supervisor sees it here with the order it holds and processes it with the command process_replan."""
    wh, scope = list_filter(request, who, warehouse_id, "r.warehouse_id")
    p, where = {"limit": limit, **scope}, [wh]
    if status != "all":
        where.append("AND r.status = %(st)s")
        p["st"] = status
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} r.id AS request_id, r.warehouse_id, r.reason, r.status, r.location_id, l.code AS location_code,
       r.item_id, i.sku, i.name AS item_name, r.allocation_id, a.order_id, o.erp_doc_no, r.writeoff_qty, r.qty,
       r.count_id, r.created_at, r.done_at
  FROM {S}.replan_request r
  JOIN {S}.location l ON l.id = r.location_id
  JOIN {S}.item i ON i.id = r.item_id
  LEFT JOIN {S}.allocation a ON a.id = r.allocation_id
  LEFT JOIN {S}.outbound_order o ON o.id = a.order_id
 WHERE 1 = 1 {' '.join(where)}
 ORDER BY r.created_at, r.id {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/count", summary="What to count: open count rounds by location in route order")
def count(request: Request, who: Principal = Depends(counter), warehouse_id: int | None = None,
          count_id: int | None = None, limit: int = Query(200, ge=1, le=MAX)):
    wh, scope = list_filter(request, who, warehouse_id, "cl.warehouse_id")
    p, where = {"me": who.user_id, "limit": limit, **scope}, [wh]
    if count_id is not None:
        where.append("AND cl.count_id = %(cid)s")
        p["cid"] = count_id
    if "supervisor" not in who.roles:              # Z81: an uncertain item is not recounted by whoever counted it twice
        where.append(f"AND NOT EXISTS (SELECT 1 FROM {S}.count_entry x WHERE x.recount_location_id = cl.id "
                     "AND (x.entered_by = %(me)s OR x.check_by = %(me)s))")
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} cl.id AS count_location_id, cl.count_id, d.kind AS count_kind, d.planned_for, cl.warehouse_id,
       cl.location_id, l.code AS location_code, l.walk_seq, cl.scope, cl.item_id, i.sku, i.name AS item_name,
       cl.status, cl.started_at, cl.counted_by,
       CASE WHEN EXISTS (SELECT 1 FROM {S}.count_entry x WHERE x.recount_location_id = cl.id) THEN 1 ELSE 0 END
         AS uncertain
  FROM {S}.count_location cl
  JOIN {S}.count_doc d ON d.id = cl.count_id
  JOIN {S}.location l ON l.id = cl.location_id
  LEFT JOIN {S}.item i ON i.id = cl.item_id
 WHERE cl.parent_id IS NULL AND cl.status IN ('pending', 'counting') AND d.status IN ('planned', 'counting')
   {' '.join(where)}
 ORDER BY CASE WHEN cl.status = 'counting' AND cl.counted_by = %(me)s THEN 0 ELSE 1 END, {_last('d.planned_for')},
          {_last('l.walk_seq')}, l.code, cl.id {LIMIT[c.dialect]}""", p)
        why = {r.count_location_id: _why(c, r) for r in rows if r.scope == "item" and r.count_kind == "recount"}
    return {"rows": [{**row_out(r), "uncertain": bool(r.uncertain), "why": why.get(r.count_location_id)}
                     for r in rows]}


def _why(c, r):
    """Why an item is recounted (paper test 16.12.: a recount without a reason looks like another place): an open stock check
    (Not found in picking, an unfinished count) — who, when, with which order."""
    k = c.one(f"""SELECT {TOP[c.dialect]} k.reason, k.opened_at, u.display_name FROM {S}.stock_check k
                    JOIN {S}.app_user u ON u.id = k.opened_by
                   WHERE k.location_id = %(l)s AND k.item_id = %(i)s AND k.status = 'open'
                   ORDER BY k.id DESC {LIMIT[c.dialect]}""", {"l": r.location_id, "i": r.item_id, "limit": 1})
    if k is None:
        return None
    o = None
    if k.reason == "not_found":
        # "Not found" cancels the allocation with a reason (nothing picked), otherwise it closes it at the picked quantity
        o = c.one(f"""SELECT {TOP[c.dialect]} o.erp_doc_no, o.id FROM {S}.allocation a
                        JOIN {S}.stock s ON s.id = a.stock_id
                        JOIN {S}.location_effective le ON le.id = s.location_id
                        JOIN {S}.outbound_order o ON o.id = a.order_id
                       WHERE le.effective_id = %(l)s AND a.item_id = %(i)s
                         AND (a.status = 'done' OR a.status = 'cancelled' AND a.cancel_reason IN ('not_found', 'short'))
                       ORDER BY CASE WHEN a.status = 'cancelled' THEN 0 ELSE 1 END, a.id DESC {LIMIT[c.dialect]}""",
                  {"l": r.location_id, "i": r.item_id, "limit": 1})
    return {"reason": k.reason, "by": k.display_name, "at": out(k.opened_at),
            "erp_doc_no": o.erp_doc_no if o else None,
            "customer": _customers(c, {o.id}).get(o.id) if o else None}


@router.get("/count/{count_location_id}",
            summary="A count round on a location: recorded items and tags and what the worker already entered (blind, without the stock)")
def count_round(count_location_id: int, request: Request, who: Principal = Depends(counter)):
    """Z4/Z19: before finishing the scanner shows recorded items not entered yet — without a quantity, so that a zero is entered too.
    Until the round has started (the first scan), recorded = what lies on the location and in its tags now."""
    with request.app.state.db.connect() as c:
        cl = c.one(f"""
SELECT cl.id AS count_location_id, cl.count_id, cl.parent_id, cl.location_id, l.code AS location_code, cl.status,
       cl.scope, cl.item_id, cl.warehouse_id
  FROM {S}.count_location cl JOIN {S}.location l ON l.id = cl.location_id
 WHERE cl.id = %(cl)s""", {"cl": count_location_id})
        if cl is None or cl.parent_id is not None:
            raise ApiError(404, "not_found", "Count round {id} does not exist", id=count_location_id)
        check_row(request, who, cl.warehouse_id, "Count round {id} does not exist", id=count_location_id)
        p = {"cl": cl.count_location_id, "loc": cl.location_id}
        scope = ""
        if cl.scope == "item":
            scope, p["i"] = "AND s.item_id = %(i)s", cl.item_id
        if cl.status == "pending":
            rows = c.all(f"""
SELECT DISTINCT s.item_id, i.sku, i.name AS item_name, i.uom,
       CASE WHEN l.id = %(loc)s THEN NULL ELSE l.code END AS tag_code, 0 AS entries, 0 AS qty_counted,
       0 AS needs_recount, 0 AS checked
  FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id JOIN {S}.item i ON i.id = s.item_id
 WHERE s.qty > 0 AND (l.id = %(loc)s OR (l.parent_id = %(loc)s AND l.kind = 'tag')) {scope}""", p)
        else:
            rows = c.all(f"""
SELECT e.item_id, i.sku, i.name AS item_name, i.uom,
       CASE WHEN x.parent_id IS NULL THEN NULL ELSE l.code END AS tag_code, e.entries, e.qty_counted, e.needs_recount,
       CASE WHEN e.check_qty IS NULL THEN 0 ELSE 1 END AS checked
  FROM {S}.count_entry e
  JOIN {S}.count_location x ON x.id = e.count_location_id
  JOIN {S}.location l ON l.id = x.location_id
  JOIN {S}.item i ON i.id = e.item_id
 WHERE x.id = %(cl)s OR (x.parent_id = %(cl)s AND x.status <> 'cancelled')""", p)
        check = setting(c, cl.warehouse_id, "count_check") == "1"
        codes = task_codes(c, {r.item_id for r in rows}, {cl.location_id})
    entries = sorted(({"item_id": r.item_id, "sku": r.sku, "item_name": r.item_name, "uom": r.uom,
                       "tag_code": r.tag_code, "entered": r.entries > 0,
                       "qty_counted": out(r.qty_counted) if r.entries > 0 else None,
                       "needs_recount": bool(r.needs_recount), "checked": bool(r.checked)} for r in rows),
                     key=lambda e: (e["tag_code"] is not None, e["tag_code"] or "", e["sku"]))
    return {**row_out(cl), "check": check, "entries": entries, "codes": codes}   # Z81: count with a check (setting count_check)
