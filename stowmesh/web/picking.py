"""Prehľad vychystávania pre kanceláriu (design/17 2A, P8): tabuľa výdajok po stavoch (K-1) a Problémy (K-3, P8.3–8.6).

Tabuľa ukazuje výdajky, ktoré sa ešte vychystávajú alebo čakajú, a tie, ktoré boli hotové v zvolený deň. Problémy:
manko na riadkoch, „Nenašiel som“ zo dňa, výdajky rozrobené dlhšie ako N hodín a chyby prenosu oboma smermi
(správa do ERP odmietnutá alebo vzdaná, doklad z ERP nespracovaný, riadok výdajky s chybou). Nič sa tu nepočíta
inak ako v API — priebeh je z outbound_order_progress, balíky z parcel, začiatok zo status_history.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request

from ..api.documents import OUTBOUND, OUTBOUND_FROM
from ..api.reads import LIMIT, TOP
from ..api.work import _customers
from ..core import S, in_list
from ..db import Row
from . import current_user, render, router, to_login
from .orders import ACTIVE, PRIORITIES
from .reports import _date, _int, query_url, warehouses, zone_of

BOARD_MAX = 1000
PROBLEMS_MAX = 200
HOURS = (1, 2, 4, 8, 24, 48)          # „rozrobená dlhšie ako“ — výber na stránke
INBOX_DAYS = 7                        # doklady z ERP, ktoré sa nespracovali, za posledných N dní
STAGES = (                            # (kľúč, nadpis stĺpca, stavy výdajky)
    ("waiting", "Čaká", ("new", "allocated", "short", "released")),
    ("picking", "Vychystáva sa", ("picking",)),
    ("picked", "Vychystaná", ("picked",)),
    ("packed", "Zabalená", ("packed",)),
    ("done", "Hotová (deň)", ("confirmed", "shipped")),
)
HIGH = max(PRIORITIES)                # od tejto priority je výdajka „PRIORITA“ (ako v čítačke, V-L4)


def _scope(p, f):
    """Výdajky na tabuli: rozpracované a hotové v zvolený deň (podľa poslednej zmeny)."""
    where = [f"(o.status IN ({in_list('act', ACTIVE, p)}) OR "
             f"(o.status IN ('confirmed', 'shipped') AND o.updated_at >= %(d0)s AND o.updated_at < %(d1)s))"]
    if f.get("warehouse"):
        where.append("o.warehouse_id = %(wh)s")
        p["wh"] = f["warehouse"]
    return " AND ".join(where)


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
    out = []
    for r in rows:
        ordered = float(r.qty_ordered or 0)
        done = float(r.qty_picked or 0) + float(r.qty_short or 0)
        out.append(Row(r, customer=customers.get(r.order_id), picker=users.get(r.picker_id or r.pick_user_id),
                       pct=min(100, round(100 * done / ordered)) if ordered else 0,
                       late=r.due_at is not None and r.status not in ("confirmed", "shipped") and _aware(r.due_at) < now))
    return out


def _problems(c, f, board, now):
    p = {"d0": f["d0"], "d1": f["d1"], "limit": PROBLEMS_MAX}
    short = c.all(f"""
SELECT {TOP[c.dialect]} o.id AS order_id, o.erp_doc_no, i.sku, i.name AS item_name, i.uom, l.erp_item_code,
       l.qty_short, l.qty_ordered, r.name AS reason
  FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id
  LEFT JOIN {S}.item i ON i.id = l.item_id LEFT JOIN {S}.short_reason r ON r.code = l.short_reason
 WHERE l.qty_short > 0 AND {_scope(p, f)}
 ORDER BY o.id DESC, l.line_no {LIMIT[c.dialect]}""", p)
    q = {"d0": f["d0"], "d1": f["d1"], "limit": PROBLEMS_MAX}
    wh = ""
    if f.get("warehouse"):
        wh, q["wh"] = " AND s.warehouse_id = %(wh)s", f["warehouse"]
    not_found = c.all(f"""
SELECT {TOP[c.dialect]} s.occurred_at, s.location_id, loc.code AS location_code, s.item_id, i.sku, i.name AS item_name,
       u.display_name, s.note
  FROM {S}.stock_signal s JOIN {S}.location loc ON loc.id = s.location_id
  LEFT JOIN {S}.item i ON i.id = s.item_id LEFT JOIN {S}.app_user u ON u.id = s.user_id
 WHERE s.kind = 'not_found' AND s.occurred_at >= %(d0)s AND s.occurred_at < %(d1)s{wh}
 ORDER BY s.id DESC {LIMIT[c.dialect]}""", q)
    limit = now - timedelta(hours=f["hours"])
    stale = [r for r in board if r.status == "picking" and r.started_at is not None and _aware(r.started_at) < limit]
    to_erp = c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.message_type, m.status, m.attempts, m.last_error, m.created_at, m.aggregate_kind,
       o.id AS order_id, o.erp_doc_no, e.code AS erp_code
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
  LEFT JOIN {S}.outbound_order o ON o.id = m.aggregate_id AND m.aggregate_kind = 'outbound_order'
 WHERE m.status IN ('rejected', 'dead')
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", {"limit": PROBLEMS_MAX})
    from_erp = c.all(f"""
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
    return {"short": short, "not_found": not_found, "stale": stale, "to_erp": to_erp, "from_erp": from_erp,
            "line_errors": line_errors}


def _aware(v):
    return v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def duration(since, now):
    """„3 h 05 min“ / „12 min“ od začatia."""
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
    f = dict(warehouse=_int(q.get("warehouse")), hours=hours if hours in HOURS else 4)
    now = datetime.now(timezone.utc)
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
        tz = zone_of(whs, f["warehouse"])
        day = _date(q.get("day")) or now.astimezone(tz).date()
        f["d0"] = datetime(day.year, day.month, day.day, tzinfo=tz)
        f["d1"] = f["d0"] + timedelta(days=1)
        board = _board(c, f, now)
        problems = _problems(c, f, board, now)
    columns = [(key, title, [r for r in board if r.status in states]) for key, title, states in STAGES]
    params = {"warehouse": f["warehouse"], "hours": f["hours"], "day": day.isoformat()}
    return render(request, "picking.html", me=me, columns=columns, problems=problems, whs=whs, tz=tz, now=now,
                  f=params, hours=HOURS, high=HIGH, priorities=PRIORITIES, duration=duration, inbox_days=INBOX_DAYS,
                  cut=BOARD_MAX if len(board) == BOARD_MAX else 0, today=day == now.astimezone(tz).date(),
                  self_url=query_url("/web/picking", params))
