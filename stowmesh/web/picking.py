"""Picking overview for the office (docs/decisions.md, K-1–V-C1): board of orders by state (K-1) and Problems
(K-3, P8.3–8.6).

The board shows orders still being picked or waiting, and those finished on the chosen day. Problems: shortage
on lines, "Not found" of the day, orders in progress longer than N hours and transfer errors in both directions
(message to ERP rejected or given up, document from ERP not processed, order line with an error). Nothing here is
computed differently than in the API — progress is from outbound_order_progress, parcels from parcel, start
from status_history.
"""
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..api.documents import OUTBOUND, OUTBOUND_FROM
from ..api.reads import LIMIT, TOP
from .. import parts, putaway
from ..alerts import erp_not_taken, erp_silent, erp_waiting
from ..api.work import _customers
from ..core import S, in_list, setting
from ..db import Row
from ..i18n import Msg
from . import csrf_ok, current_user, env, render, router, to_login
from .orders import ACTIVE, EXPIRED, PRIORITIES, can, do, posted
from ..api.warehouse_scope import MESSAGE_WAREHOUSE
from .refused import COMMAND, rows as refused_rows
from .reports import _date, _int, asked, own, query_url, scope, warehouses, zone_of

BOARD_MAX = 1000
PROBLEMS_MAX = 200
PICKS_MAX = 50_000                    # picks per day for the pickers and the charts
HOURS = (1, 2, 4, 8, 24, 48)          # "in progress longer than" — choice on the page
ERP_WAIT_HOURS = 2                    # the ERP adapter takes no messages this long
INBOX_DAYS = 7                        # documents from ERP not processed, over the last N days
STAGES = (                            # (key, column title, order states)
    ("waiting", Msg("Waiting"), ("new", "allocated", "short", "released")),
    ("picking", Msg("Being picked"), ("picking",)),
    ("picked", Msg("Picked"), ("picked",)),
    ("packed", Msg("Packed"), ("packed",)),
    ("done", Msg("Done (day)"), ("confirmed", "shipped")),
)
HIGH = max(PRIORITIES)                # from this priority an order is "PRIORITY" (as on the scanner, V-L4)
WAITING_KIND = {"cart": Msg("on a cart"), "receiving": Msg("on a ramp"), "receipt": Msg("on the receipt location")}
WAITING_MAX = 500
FULL_DONE = {"cleared": Msg("The mark is taken back — the place is suggested for the item again.")}

env.globals.update(waiting_kind=WAITING_KIND)


def _in_wh(column, p, f):
    """" AND" the warehouse: the chosen one, else the person's ones (B3.4, f["mine"]), else "" = every one."""
    if f.get("warehouse"):
        p["wh"] = f["warehouse"]
        return f" AND {column} = %(wh)s"
    if f.get("mine") is not None:
        return f" AND {column} IN ({in_list('mine', sorted(f['mine']), p)})"
    return ""


def _scope(p, f):
    """Orders on the board: in progress and finished on the chosen day (by the last change)."""
    return (f"(o.status IN ({in_list('act', ACTIVE, p)}) OR "
            f"(o.status IN ('confirmed', 'shipped') AND o.updated_at >= %(d0)s AND o.updated_at < %(d1)s))"
            + _in_wh("o.warehouse_id", p, f))


def _board(c, f, now):
    p = {"d0": f["d0"], "d1": f["d1"], "limit": BOARD_MAX}
    rows = c.all(f"""
SELECT {TOP[c.dialect]} {OUTBOUND},
       (SELECT COUNT(*) FROM {S}.parcel pc WHERE pc.outbound_order_id = o.id AND pc.status <> 'cancelled') AS parcels,
       (SELECT COUNT(*) FROM {S}.outbound_line l WHERE l.order_id = o.id AND l.status NOT IN ('cancelled', 'error')
           AND l.qty_picked + l.qty_short >= l.qty_ordered) AS lines_done,
       (SELECT MIN(h.changed_at) FROM {S}.status_history h WHERE h.entity = 'outbound_order' AND h.entity_id = o.id
           AND h.to_status = 'picking') AS started_at,
       (SELECT MAX(m.user_id) FROM {S}.stock_movement m JOIN {S}.outbound_line l ON l.id = m.outbound_line_id
         WHERE l.order_id = o.id AND m.kind = 'pick') AS pick_user_id
  {OUTBOUND_FROM}
 WHERE {_scope(p, f)}
 ORDER BY o.priority DESC, o.id {LIMIT[c.dialect]}""", p)
    users = {}
    ids = {r.picker_id or r.pick_user_id for r in rows} - {None}
    if ids:
        q = {}
        users = {u.id: u.display_name for u in c.all(
            f"SELECT id, display_name FROM {S}.app_user WHERE id IN ({in_list('u', sorted(ids), q)})", q)}
    customers = _customers(c, [r.order_id for r in rows]) if rows else {}
    split = parts.summary(c, [r.order_id for r in rows if r.status in ("released", "picking", "picked")])
    out = []
    for r in rows:
        ordered = float(r.qty_ordered or 0)
        done = float(r.qty_picked or 0) + float(r.qty_short or 0)
        out.append(Row(r, customer=customers.get(r.order_id), picker=users.get(r.picker_id or r.pick_user_id),
                       parts=split.get(r.order_id, []),                # V-D6: parts by picking area
                       pct=min(100, round(100 * done / ordered)) if ordered else 0,
                       late=r.due_at is not None and r.status not in ("confirmed", "shipped") and _aware(r.due_at) < now))
    return out


def _problems(c, me, f, board, now):
    p = {"d0": f["d0"], "d1": f["d1"], "limit": PROBLEMS_MAX}
    short = c.all(f"""
SELECT {TOP[c.dialect]} o.id AS order_id, o.erp_doc_no, i.sku, i.name AS item_name, i.uom, l.erp_item_code,
       l.qty_short, l.qty_ordered, r.name AS reason
  FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id
  LEFT JOIN {S}.item i ON i.id = l.item_id LEFT JOIN {S}.short_reason r ON r.code = l.short_reason
 WHERE l.qty_short > 0 AND {_scope(p, f)}
 ORDER BY o.id DESC, l.line_no {LIMIT[c.dialect]}""", p)
    q = {"d0": f["d0"], "d1": f["d1"], "limit": PROBLEMS_MAX}
    wh = _in_wh("s.warehouse_id", q, f)
    not_found = c.all(f"""
SELECT {TOP[c.dialect]} s.occurred_at, s.location_id, loc.code AS location_code, s.item_id, i.sku, i.name AS item_name,
       u.display_name, s.note
  FROM {S}.stock_signal s JOIN {S}.location loc ON loc.id = s.location_id
  LEFT JOIN {S}.item i ON i.id = s.item_id LEFT JOIN {S}.app_user u ON u.id = s.user_id
 WHERE s.kind = 'not_found' AND s.occurred_at >= %(d0)s AND s.occurred_at < %(d1)s{wh}
 ORDER BY s.id DESC {LIMIT[c.dialect]}""", q)
    limit = now - timedelta(hours=f["hours"])
    stale = [r for r in board if r.status == "picking" and r.started_at is not None and _aware(r.started_at) < limit]
    e = {"limit": PROBLEMS_MAX}
    to_erp = c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.message_type, m.status, m.attempts, m.last_error, m.created_at, m.aggregate_kind,
       o.id AS order_id, o.erp_doc_no, e.code AS erp_code
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
  LEFT JOIN {S}.outbound_order o ON o.id = m.aggregate_id AND m.aggregate_kind = 'outbound_order'
 WHERE m.status IN ('rejected', 'dead'){_in_wh(f"({MESSAGE_WAREHOUSE})", e, f)}
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", e)
    # a document from the ERP that failed has no warehouse yet: only for a person of every warehouse (B3.4)
    from_erp = [] if f.get("mine") is not None else c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.doc_kind, m.erp_doc_id, m.erp_version, m.status, m.attempts, m.last_error,
       m.received_at, e.code AS erp_code
  FROM {S}.inbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
 WHERE m.status IN ('failed', 'rejected') AND m.received_at >= %(since)s
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", {"since": now - timedelta(days=INBOX_DAYS), "limit": PROBLEMS_MAX})
    line_errors = c.all(f"""
SELECT {TOP[c.dialect]} o.id AS order_id, o.erp_doc_no, l.line_no, l.erp_item_code, l.error_text
  FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id
 WHERE l.status = 'error' AND {_scope(p, f)}
 ORDER BY o.id DESC, l.line_no {LIMIT[c.dialect]}""", p)
    waiting = [r for r in putaway.waiting_goods(c, f.get("warehouse")) if _aware(r.since) < limit
               and (f.get("mine") is None or r.warehouse_id in f["mine"])]   # review v19 M4
    g = {"since": limit, "limit": PROBLEMS_MAX}
    gwh = _in_wh("n.warehouse_id", g, f)
    # #2 A17: goods recorded in the app that wait in the queue of new goods (without stock) longer than the limit
    new_goods = c.all(f"""
SELECT {TOP[c.dialect]} n.id, n.qty, n.created_at, n.item_id, i.sku, i.name AS item_name, n.barcode, loc.code AS location_code
  FROM {S}.new_goods n LEFT JOIN {S}.item i ON i.id = n.item_id LEFT JOIN {S}.location loc ON loc.id = n.location_id
 WHERE n.status = 'waiting' AND n.created_at < %(since)s{gwh}
 ORDER BY n.id {LIMIT[c.dialect]}""", g)
    refused = refused_rows(c, me, "waiting", f.get("warehouse"), PROBLEMS_MAX)
    whs = [f["warehouse"]] if f.get("warehouse") else f.get("mine")
    return {"refused": refused, "erp_stopped": erp_waiting(c, now, ERP_WAIT_HOURS, whs),
            "erp_put_off": erp_waiting(c, now, ERP_WAIT_HOURS, whs, put_off=True), "erp_not_taken": erp_not_taken(c, now, ERP_WAIT_HOURS),
            "erp_silent": erp_silent(c, now, ERP_WAIT_HOURS, whs), "short": short, "not_found": not_found, "stale": stale, "to_erp": to_erp, "from_erp": from_erp,
            "line_errors": line_errors, "waiting": waiting[:PROBLEMS_MAX], "new_goods": new_goods}


def _aware(v):
    return v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def _day(c, f, board, tz, now):
    """K-2 pickers and K-4 the day by hours: from picks (stock_movement kind = pick) of the chosen day and warehouse."""
    p = {"d0": f["d0"], "d1": f["d1"], "limit": PICKS_MAX}
    wh = _in_wh("m.warehouse_id", p, f)
    picks = c.all(f"""
SELECT {TOP[c.dialect]} m.occurred_at, m.user_id, m.outbound_line_id, m.qty
  FROM {S}.stock_movement m
 WHERE m.kind = 'pick' AND m.occurred_at >= %(d0)s AND m.occurred_at < %(d1)s{wh}
 ORDER BY m.occurred_at {LIMIT[c.dialect]}""", p)
    last = {r.user_id: r.at for r in c.all(f"""
SELECT m.user_id, MAX(m.occurred_at) AS at FROM {S}.stock_movement m
 WHERE m.occurred_at >= %(d0)s AND m.occurred_at < %(d1)s{wh} GROUP BY m.user_id""", p)}
    done = c.all(f"""
SELECT h.changed_at FROM {S}.status_history h JOIN {S}.outbound_order o ON o.id = h.entity_id
 WHERE h.entity = 'outbound_order' AND h.to_status = 'picked' AND h.changed_at >= %(d0)s AND h.changed_at < %(d1)s
   {wh.replace('m.', 'o.')}""", p)

    people, hours = {}, {}
    for r in picks:
        at = _aware(r.occurred_at)
        x = people.setdefault(r.user_id, {"lines": set(), "qty": 0.0, "first": at, "last": at})
        x["lines"].add(r.outbound_line_id)
        x["qty"] += float(r.qty)
        x["last"] = at
        hr = hours.setdefault(at.astimezone(tz).hour, {"lines": set(), "qty": 0.0, "orders": 0})
        hr["lines"].add(r.outbound_line_id)
        hr["qty"] += float(r.qty)
    for r in done:
        hours.setdefault(_aware(r.changed_at).astimezone(tz).hour, {"lines": set(), "qty": 0.0, "orders": 0})["orders"] += 1

    working = {}
    for o in board:
        if o.status == "picking" and (o.picker_id or o.pick_user_id):
            working.setdefault(o.picker_id or o.pick_user_id, []).append(o)
    ids = set(people) | set(working)
    names = {}
    if ids:
        q = {}
        names = {u.id: u.display_name for u in c.all(
            f"SELECT id, display_name FROM {S}.app_user WHERE id IN ({in_list('u', sorted(ids), q)})", q)}
    rows = []
    for uid in ids:
        x = people.get(uid)
        lines = len(x["lines"]) if x else 0
        span = max(1.0, (x["last"] - x["first"]).total_seconds() / 3600) if x else 1.0   # pace over at least an hour
        rows.append(Row(user_id=uid, name=names.get(uid, f"#{uid}"), orders=working.get(uid, []),
                        last_at=last.get(uid), lines=lines, qty=x["qty"] if x else 0, per_hour=round(lines / span, 1)))
    rows.sort(key=lambda r: (-r.lines, r.name))

    top = max([len(h["lines"]) for h in hours.values()] + [1])
    by_hour = [Row(hour=h, lines=len(v["lines"]), qty=v["qty"], orders=v["orders"],
                   pct=round(100 * len(v["lines"]) / top)) for h, v in sorted(hours.items())]

    due = {}
    for o in board:
        if o.status in ("confirmed", "shipped", "picked", "packed") or o.due_at is None:
            continue
        at = _aware(o.due_at)
        key = "late" if at < now else (at.astimezone(tz).strftime("%H:00") if at < f["d1"] else "later")
        d = due.setdefault(key, Row(key=key, orders=0, lines=0, qty=0.0))
        d["orders"] += 1
        d["lines"] += max(0, int(o.line_count) - int(o.lines_done))
        d["qty"] += max(0.0, float(o.qty_ordered) - float(o.qty_picked) - float(o.qty_short))
    order = ["late"] + sorted(k for k in due if k not in ("late", "later")) + ["later"]
    return {"people": rows, "by_hour": by_hour, "due": [due[k] for k in order if k in due],
            "cut": len(picks) == PICKS_MAX}


def duration(since, now):
    """Like "3 h 05 min" or "12 min" since the start."""
    if since is None:
        return "—"
    m = max(0, int((now - _aware(since)).total_seconds() // 60))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


@router.get("/picking")
def picking_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    hours = _int(q.get("hours"))
    f = dict(warehouse=asked(me, _int(q.get("warehouse"))), hours=hours if hours in HOURS else 4, mine=scope(me))
    now = datetime.now(timezone.utc)
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        tz = zone_of(whs, f["warehouse"])
        day = _date(q.get("day")) or now.astimezone(tz).date()
        f["d0"] = datetime(day.year, day.month, day.day, tzinfo=tz)
        f["d1"] = f["d0"] + timedelta(days=1)
        board = _board(c, f, now)
        problems = _problems(c, me, f, board, now)
        day_stats = _day(c, f, board, tz, now)
    columns = [(key, title, [r for r in board if r.status in states]) for key, title, states in STAGES]
    params = {"warehouse": f["warehouse"], "hours": f["hours"], "day": day.isoformat()}
    return render(request, "picking.html", me=me, columns=columns, problems=problems, stats=day_stats, whs=whs, tz=tz,
                  now=now,
                  f=params, hours=HOURS, commands=COMMAND, high=HIGH, priorities=PRIORITIES, duration=duration, inbox_days=INBOX_DAYS,
                  cut=BOARD_MAX if len(board) == BOARD_MAX else 0, today=day == now.astimezone(tz).date(),
                  self_url=query_url("/web/picking", params))


@router.get("/waiting-goods")
def waiting_goods_page(request: Request):
    """Review v19 M4: goods on carts without a run, on ramps and on the receipt location, the oldest first, with what
    lies there; the board marks them in Problems after the chosen hours."""
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _waiting(request, me)


def _waiting(request, me, status=200, errors=None):
    wh = _int(request.query_params.get("warehouse"))
    now = datetime.now(timezone.utc)
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        wh = wh if wh in {w.id for w in whs} else None
        places = [g for g in putaway.waiting_goods(c, wh) if own(me, g.warehouse_id)][:WAITING_MAX]
        items = {}
        for i in range(0, len(places), 500):
            p = {}
            ids = in_list("pl", [g.place_id for g in places[i:i + 500]], p)
            for r in c.all(f"""
SELECT le.effective_id AS place_id, s.item_id, i.sku, i.name AS item_name, i.uom, SUM(s.qty) AS qty
  FROM {S}.location_effective le JOIN {S}.stock s ON s.location_id = le.id AND s.qty > 0
  JOIN {S}.item i ON i.id = s.item_id
 WHERE le.effective_id IN ({ids})
 GROUP BY le.effective_id, s.item_id, i.sku, i.name, i.uom
 ORDER BY i.sku""", p):
                items.setdefault(r.place_id, []).append(r)
        full = [m for w in whs if wh in (None, w.id) for m in putaway.full_marks(c, w.id, WAITING_MAX)][:WAITING_MAX]
        tz = zone_of(whs, wh)
    return render(request, "waiting_goods.html", status, me=me, whs=whs, wh=wh, places=places, items=items, now=now,
                  tz=tz, duration=duration, cut=WAITING_MAX if len(places) == WAITING_MAX else 0, full=full,
                  can_clear=can(me, "clear_full"), step=str(uuid.uuid4()), errors=errors or [],
                  done=FULL_DONE.get(request.query_params.get("done")))


@router.post("/waiting-goods")
async def waiting_goods_action(request: Request):
    """B3.7: the office takes back a mark "full for the item"."""
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_waiting, request, me, 400, [EXPIRED])

    def act():
        _, err = do(request, me, "clear_full", form.get("step"), location_id=_int(form.get("location")) or 0,
                    item_id=_int(form.get("item")) or 0)
        if err:
            return _waiting(request, me, 409, [err])
        wh = _int(form.get("warehouse"))
        return RedirectResponse(f"/web/waiting-goods?{'warehouse=%d&' % wh if wh else ''}done=cleared#full", 303)
    return await run_in_threadpool(act)


# ------------------------------------------------------------------ picking areas (V-D1, V-D5, V-D6)

def _areas_page(request, me, status=200, errors=None, wh=None):
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(request.query_params.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        zones = c.all(f"SELECT code, name, pick_area FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code",
                      {"w": wh}) if wh is not None else []
        help_places = setting(c, wh, "pick_help_places") if wh is not None else None
        check_block = setting(c, wh, "parcel_check_block") if wh is not None else None
        low_qty = setting(c, wh, "low_qty_confirm") if wh is not None else None
        short_release = setting(c, wh, "short_release") if wh is not None else None
    return render(request, "pick_areas.html", status, me=me, whs=whs, wh=wh, zones=zones, help_places=help_places,
                  parcel_check_block=check_block, low_qty_confirm=low_qty, short_release=short_release,
                  errors=errors or [], step=str(uuid.uuid4()), can_area=can(me, "set_pick_area"),
                  can_setting=can(me, "set_setting"), saved=request.query_params.get("done") == "saved")


@router.get("/pick-areas")
def pick_areas_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _areas_page(request, me)


def _areas_save(request, me, form):
    wh = _int(form.get("warehouse"))
    if form.get("what") == "help":
        _, err = do(request, me, "set_setting", form.get("step"), warehouse_id=wh, name="pick_help_places",
                    value=(form.get("pick_help_places") or "").strip())
    elif form.get("what") == "parcel_check":                           # V-C1: blocking a parcel with a difference
        _, err = do(request, me, "set_setting", form.get("step"), warehouse_id=wh, name="parcel_check_block",
                    value=(form.get("parcel_check_block") or "").strip())
    elif form.get("what") == "low_qty":                                # Z30: question about the remainder at ≤ N pcs
        _, err = do(request, me, "set_setting", form.get("step"), warehouse_id=wh, name="low_qty_confirm",
                    value=(form.get("low_qty_confirm") or "").strip())
    elif form.get("what") == "short_release":                          # Z87: an order lacking goods
        mode = form.get("short_mode") or ""
        _, err = do(request, me, "set_setting", form.get("step"), warehouse_id=wh, name="short_release",
                    value=(form.get("short_hours") or "").strip() if mode == "hours" else mode)
    else:
        _, err = do(request, me, "set_pick_area", form.get("step"), warehouse_id=wh,
                    zone_code=form.get("zone") or "", pick_area=form.get("pick_area") or "")
    if err is None:
        return RedirectResponse(f"/web/pick-areas?warehouse={wh}&done=saved", status_code=303)
    return _areas_page(request, me, 400, [err], wh)


@router.post("/pick-areas")
async def pick_areas_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_areas_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_areas_save, request, me, form)
