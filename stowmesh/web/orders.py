"""Orders and waves on the web (W5): list and detail of orders, a manual order in a warehouse without ERP, allocating,
building a wave from chosen orders, releasing, taking back and cancelling a wave and following its runs.

Writing goes only through domain commands (domain.run) with the same permissions as through the API
(api/commands.ROLES). Every form carries its own step ID: sending the same form a second time (page reload, double
click) returns the original result and creates nothing again (Z8).

Orders from ERP are read-only on the web — ERP changes and cancels them; the warehouse only allocates them and puts
them into waves. A manual order (and cancelling it) exists only in a system whose documents are made in Stowmesh
(adapter none or doc_source wms, core.LOCAL_DOCS). Its number is V<yymmdd>-<sequence>, the line code is the item
code in that system (or its barcode).
"""
import json
import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..api import waves as WV
from ..api.commands import ROLES
from ..api.documents import OUTBOUND, OUTBOUND_FROM
from ..api.reads import LIMIT, TOP
from ..api.work import _customers
from ..core import LOCAL_DOCS, S, DomainError, barcode_candidates, in_list, normalize_code, raw_scan
from ..db import Row
from ..domain import run
from ..orders import PRIORITY_OPEN
from ..parcel_checks import checks_of
from ..parts import summary as part_summary
from . import csrf_ok, current_user, env, read_form, render, router, say, to_login
from .reports import (EXPORT_MAX, EXPORTS, _date, _dec, _int, _period, _text, api, export_response, num, query_url,
                      warehouses, when, zone_of)

LIST_MAX = 2000           # P6.4: a big day (today 1 200 lines at once) without paging
LINES_MAX = 200

ORDER_STATUS = {
    "new": "Nová", "allocated": "Rezervovaná", "short": "Chýba tovar", "released": "Uvoľnená",
    "picking": "Vychystáva sa", "picked": "Vychystaná", "packed": "Zabalená", "confirmed": "Potvrdená",
    "shipped": "Odoslaná", "cancel_pending": "Ruší sa", "cancelled": "Zrušená",
}
LINE_STATUS = {"open": "Otvorený", "allocated": "Rezervovaný", "short": "Chýba tovar", "picked": "Vychystaný",
               "error": "Chyba", "cancelled": "Zrušený"}
WAVE_STATUS = {"open": "Otvorená", "released": "Uvoľnená", "picking": "Vychystáva sa", "done": "Hotová",
               "cancelled": "Zrušená"}
RUN_STATUS = {"open": "Čaká", "assigned": "Pridelená", "in_progress": "Prebieha", "done": "Hotová",
              "cancelled": "Zrušená"}
ACTIVE = ("new", "allocated", "short", "released", "picking", "picked", "packed", "cancel_pending")
VIEWS = {"active": "Rozpracované", "pool": "Na vlnu (rezervované bez vlny)", "new": "Na rezervovanie",
         "done": "Odoslané a zrušené", "all": "Všetky"}
PRIORITIES = {20: "Nízka", 50: "Bežná", 80: "Vysoká"}
DONE = {   # message after a successful step (?done=…) — fixed texts, not text from the address
    "created": "Výdajka je založená.", "allocated": "Rezervované.", "cancelled": "Výdajka je zrušená.",
    "wave": "Vlna je zostavená.", "released": "Vlna je uvoľnená — skladníci ju vidia v čítačke.",
    "unreleased": "Vlna je vrátená, výdajky sú znova rezervované.", "wave_cancelled": "Vlna je zrušená.",
    "priority": "Priorita je zmenená — čítačky ju vidia hneď; ďalšia verzia z ERP ju neprepíše.",
    "priority_clear": "Ručná priorita je zrušená — platí priorita z ERP.",
    "check": "Kontrola balíka je zadaná — skladník ju vidí v čítačke.",
    "check_resolved": "Kontrola balíka je uzavretá.",
}
CHECK_STATUS = {"assigned": "Čaká na kontrolu", "ok": "Skontrolovaný bez rozdielu", "diff": "Rozdiel pri kontrole",
                "resolved": "Rozdiel vyriešený", "cancelled": "Kontrola zrušená"}
CHECK_MODE = {"items": "len artikle", "qty": "s počtom kusov"}
EXPIRED = "Formulár vypršal, skúste to znova."

env.globals.update(order_status=ORDER_STATUS, line_status=LINE_STATUS, wave_status=WAVE_STATUS,
                   run_status=RUN_STATUS, check_mode=CHECK_MODE)


# ------------------------------------------------------------------ helpers

def can(me, command):
    return bool(me.who.roles & set(ROLES[command]))


def do(request, me, command, step, **kw):
    """A domain command on behalf of the signed-in person: (result, None) or (None, error text)."""
    if not can(me, command):
        return None, "Na tento krok nemáte oprávnenie."
    try:
        step_id = uuid.UUID(step)
    except (TypeError, ValueError):
        return None, "Formulár je neplatný, načítajte stránku znova."
    try:
        return run(request.app.state.db, me.who.ctx(step_id), command, **kw), None
    except DomainError as e:
        return None, say(e)


def local_systems(c):
    return c.all(f"SELECT e.id, e.code FROM {S}.erp_system e WHERE {LOCAL_DOCS} ORDER BY e.id")


def _back_url(form):
    """Back to the order list with the same filters (only the path /web/orders…, nothing foreign)."""
    url = form.get("back") or ""
    return url if url.startswith("/web/orders") and "//" not in url and "\\" not in url else "/web/orders"


def back(path, done):
    return RedirectResponse(f"{path}{'&' if '?' in path else '?'}done={done}", status_code=303)


async def posted(request, multi=()):
    """(signed-in person, form) for a POST; None as the person = redirect to sign-in."""
    form = await read_form(request, multi)
    me = await run_in_threadpool(current_user, request)
    return me, form


# ------------------------------------------------------------------ order list

def _orders(c, view, f, limit=None):
    p, where = {"limit": limit or LIST_MAX}, []
    if view == "pool":
        where.append("o.status = 'allocated' AND o.wave_id IS NULL")
    elif view == "new":
        where.append("o.status IN ('new', 'short')")
    elif view == "done":
        where.append("o.status IN ('confirmed', 'shipped', 'cancelled')")
    elif view == "active":
        where.append(f"o.status IN ({in_list('st', ACTIVE, p)})")
    for col, name in (("o.warehouse_id", "warehouse"), ("o.erp_system_id", "erp")):
        if f.get(name):
            where.append(f"{col} = %({name})s")
            p[name] = f[name]
    if f.get("q"):
        where.append("(o.erp_doc_no = %(q)s OR o.customer_ref = %(q)s)")
        p["q"] = f["q"]
    picked_by = (f"SELECT MAX(m.user_id) FROM {S}.stock_movement m JOIN {S}.outbound_line l "
                 "ON l.id = m.outbound_line_id WHERE l.order_id = o.id AND m.kind = 'pick'")
    if f.get("picker"):                       # P6.1: picker = who took the order, or who picked from it
        where.append(f"(o.picker_id = %(picker)s OR EXISTS (SELECT 1 FROM {S}.stock_movement m JOIN {S}.outbound_line l "
                     "ON l.id = m.outbound_line_id WHERE l.order_id = o.id AND m.kind = 'pick' AND m.user_id = %(picker)s))")
        p["picker"] = f["picker"]
    _period(where, p, {**f, "tz": f.get("tz")}, "o.created_at")
    rows = c.all(f"""
SELECT {TOP[c.dialect]} {OUTBOUND}, e.code AS erp_code, CASE WHEN {LOCAL_DOCS} THEN 1 ELSE 0 END AS local_doc,
       w.wave_no, ({picked_by}) AS pick_user_id
  {OUTBOUND_FROM} JOIN {S}.erp_system e ON e.id = o.erp_system_id LEFT JOIN {S}.wave w ON w.id = o.wave_id
 {('WHERE ' + ' AND '.join(where)) if where else ''}
 ORDER BY o.id DESC {LIMIT[c.dialect]}""", p)
    names, ids = {}, sorted({r.picker_id or r.pick_user_id for r in rows} - {None})
    for k in range(0, len(ids), 500):
        q = {}
        names.update((u.id, u.display_name) for u in c.all(
            f"SELECT id, display_name FROM {S}.app_user WHERE id IN ({in_list('u', ids[k:k + 500], q)})", q))
    customers = _customers(c, [r.order_id for r in rows]) if rows else {}
    return [Row(r, customer=customers.get(r.order_id), picker=names.get(r.picker_id or r.pick_user_id)) for r in rows]


def _pickers(c):
    return c.all(f"SELECT u.id, u.display_name FROM {S}.app_user u WHERE u.id IN "
                 f"(SELECT r.user_id FROM {S}.user_role r WHERE r.role = 'picker') ORDER BY u.display_name")


ORDERS_HEAD = ["Číslo", "Zdroj", "Odberateľ", "Prišlo", "Termín", "Priorita", "Stav", "Skladník", "Riadky",
               "Objednané", "Vychystané", "Chýba", "Vlna"]


def _orders_export(fmt, rows, tz):
    return export_response(fmt, "vydajky", ORDERS_HEAD, [
        [o.erp_doc_no, "ručná" if o.local_doc else o.erp_code, o.customer, when(o.created_at, tz),
         when(o.due_at, tz) if o.due_at else None, PRIORITIES.get(o.priority, o.priority),
         ORDER_STATUS.get(o.status, o.status), o.picker, int(o.line_count), _dec(o.qty_ordered), _dec(o.qty_picked),
         _dec(o.qty_short), o.wave_no] for o in rows])


@router.get("/orders")
def orders_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    view = q.get("view") if q.get("view") in VIEWS else "active"
    f = dict(warehouse=_int(q.get("warehouse")), erp=_int(q.get("erp")), q=_text(q.get("q"), 100),
             picker=_int(q.get("picker")), since=_date(q.get("since")), until=_date(q.get("until")))
    export = q.get("format") in EXPORTS
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
        tz = zone_of(whs, f["warehouse"])
        rows = _orders(c, view, {**f, "tz": tz}, EXPORT_MAX if export else None)
        if export:
            return _orders_export(q.get("format"), rows, tz)
        systems = c.all(f"SELECT e.id, e.code, CASE WHEN {LOCAL_DOCS} THEN 1 ELSE 0 END AS local_doc "
                        f"FROM {S}.erp_system e ORDER BY e.id")
        pickers = _pickers(c)
    params = {"view": view, **{k: (v.isoformat() if isinstance(v, date) else v) for k, v in f.items()}}
    return render(request, "orders.html", me=me, rows=rows, view=view, views=VIEWS, whs=whs, systems=systems, f=params,
                  pickers=pickers, csv_url=query_url("/web/orders", params, format="csv"),
                  tz=tz, cut=len(rows) == LIST_MAX, can_wave=can(me, "create_wave"),
                  can_create=can(me, "create_outbound_order") and any(s.local_doc for s in systems),
                  can_allocate=can(me, "allocate"), step=str(uuid.uuid4()), done=DONE.get(q.get("done")),
                  back=query_url("/web/orders", params))


@router.post("/orders/allocate")
async def orders_allocate(request: Request):
    """Allocates the chosen orders (each on its own; an error of one does not stop the others)."""
    me, form = await posted(request, multi=("order_id",))
    if me is None:
        return to_login(request)
    nxt = _back_url(form)
    if not csrf_ok(request, form):
        return render(request, "message.html", 400, me=me, title="Rezervovanie", errors=[EXPIRED], back=nxt)
    ids = [i for i in (_int(x) for x in form.get("order_id", [])) if i is not None][:LIST_MAX]
    errors = []
    for oid in ids:
        _, err = await run_in_threadpool(do, request, me, "allocate", str(uuid.uuid4()), order_id=oid)
        if err:
            errors.append(err)
    if errors:
        return render(request, "message.html", 409, me=me, title="Rezervovanie", errors=errors, back=nxt)
    return back(nxt, "allocated")


# ------------------------------------------------------------------ order detail

def _order(c, order_id):
    head = c.one(f"""
SELECT {OUTBOUND}, e.code AS erp_code, CASE WHEN {LOCAL_DOCS} THEN 1 ELSE 0 END AS local_doc, w.wave_no,
       pu.display_name AS priority_set_name
  {OUTBOUND_FROM} JOIN {S}.erp_system e ON e.id = o.erp_system_id LEFT JOIN {S}.wave w ON w.id = o.wave_id
  LEFT JOIN {S}.app_user pu ON pu.id = o.priority_set_by
 WHERE o.id = %(o)s""", {"o": order_id})
    if head is None:
        return None, []
    lines = c.all(f"""
SELECT l.id AS line_id, l.line_no, l.erp_item_code, l.item_id, i.sku, i.name AS item_name, i.uom, l.qty_ordered, l.qty_allocated,
       l.qty_picked, l.qty_short, l.status, l.error_text, l.cancel_reason, l.note, r.name AS short_reason_name
  FROM {S}.outbound_line l LEFT JOIN {S}.item i ON i.id = l.item_id
  LEFT JOIN {S}.short_reason r ON r.code = l.short_reason
 WHERE l.order_id = %(o)s ORDER BY l.line_no""", {"o": order_id})
    return head, lines


PARCEL_STATUS = {"open": "otvorený", "closed": "uzavretý", "shipped": "odoslaný", "cancelled": "zrušený"}
SIGNALS = {"not_found": "Nenašiel som", "pick_short": "Menej na mieste", "later_repeated": "Opakovane Neskôr"}
TIMELINE_MAX = 1000


def _trail(c, order_id, lines):
    """K-5: where it was taken from (at the lines), parcels with their content and the timeline of the order — states
    of the order, lines and parcels, picks and returns, "Not found" at the places of its allocations. Content of a
    parcel = picked into it minus returned from it, so it stays visible after shipping too."""
    p = {"o": order_id}
    moves = c.all(f"""
SELECT m.id, m.occurred_at, m.kind, m.outbound_line_id, m.qty, i.sku, i.uom, lf.id AS from_id, lf.code AS from_code,
       lt.code AS to_code, m.to_parcel_id, m.from_parcel_id, u.display_name, m.entry_method
  FROM {S}.stock_movement m JOIN {S}.outbound_line l ON l.id = m.outbound_line_id
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id LEFT JOIN {S}.location lt ON lt.id = m.to_location_id
  LEFT JOIN {S}.app_user u ON u.id = m.user_id
 WHERE l.order_id = %(o)s AND m.kind IN ('pick', 'unpick')
 ORDER BY m.occurred_at, m.id""", p)
    parcels = c.all(f"""
SELECT p.id, p.sscc, p.status, p.created_at, p.closed_at, p.shipped_at, p.cancel_reason, p.order_part_id,
       op.pick_area AS part_area, pu.display_name AS part_picker
  FROM {S}.parcel p LEFT JOIN {S}.order_part op ON op.id = p.order_part_id
  LEFT JOIN {S}.app_user pu ON pu.id = op.picker_id
 WHERE p.outbound_order_id = %(o)s OR p.id IN (SELECT m.to_parcel_id FROM {S}.stock_movement m
       JOIN {S}.outbound_line l ON l.id = m.outbound_line_id WHERE l.order_id = %(o)s AND m.kind = 'pick')
 ORDER BY p.id""", p)
    history = c.all(f"""
SELECT h.id, h.changed_at, h.entity, h.entity_id, h.from_status, h.to_status, h.reason, u.display_name
  FROM {S}.status_history h LEFT JOIN {S}.app_user u ON u.id = h.user_id
 WHERE (h.entity = 'outbound_order' AND h.entity_id = %(o)s)
    OR (h.entity = 'outbound_line' AND h.entity_id IN (SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s))
    OR (h.entity = 'parcel' AND h.entity_id IN (SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s))
 ORDER BY h.changed_at, h.id""", p)
    signals = c.all(f"""
SELECT s.id, s.occurred_at, s.kind, s.location_id, loc.code AS location_code, i.sku, s.note, u.display_name
  FROM {S}.stock_signal s JOIN {S}.location loc ON loc.id = s.location_id JOIN {S}.item i ON i.id = s.item_id
  LEFT JOIN {S}.app_user u ON u.id = s.user_id
 WHERE s.kind IN ('not_found', 'pick_short', 'later_repeated')
   AND s.occurred_at >= (SELECT o.created_at FROM {S}.outbound_order o WHERE o.id = %(o)s)
   AND EXISTS (SELECT 1 FROM {S}.allocation a JOIN {S}.stock st ON st.id = a.stock_id
                WHERE a.order_id = %(o)s AND a.item_id = s.item_id AND st.location_id = s.location_id)
 ORDER BY s.occurred_at, s.id""", p)

    sscc = {x.id: x.sscc for x in parcels}
    line_no = {x.line_id: x.line_no for x in lines}
    taken, content = {}, {}
    for m in moves:
        sign = 1 if m.kind == "pick" else -1
        if m.kind == "pick" and m.from_code:
            taken.setdefault(m.outbound_line_id, []).append(m)
        box = m.to_parcel_id if m.kind == "pick" else m.from_parcel_id
        if box is not None:
            k = (m.sku, m.uom)
            content.setdefault(box, {})[k] = content.get(box, {}).get(k, 0) + sign * m.qty
    out_parcels = [Row(x, content=[(sku, uom, q) for (sku, uom), q in content.get(x.id, {}).items() if q > 0])
                   for x in parcels]

    def box(pid):
        return f"balík …{sscc[pid][-4:]}" if pid in sscc else "balík"

    events = []
    for h in history:
        if h.entity == "outbound_order":
            what = (f"Výdajka: {ORDER_STATUS.get(h.from_status, h.from_status)} → " if h.from_status else
                    "Výdajka založená: ") + ORDER_STATUS.get(h.to_status, h.to_status)
        elif h.entity == "outbound_line":
            what = (f"Riadok {line_no.get(h.entity_id, '?')}: "
                    f"{LINE_STATUS.get(h.from_status, h.from_status) + ' → ' if h.from_status else ''}"
                    f"{LINE_STATUS.get(h.to_status, h.to_status)}")
        else:
            what = f"{box(h.entity_id).capitalize()}: {PARCEL_STATUS.get(h.to_status, h.to_status)}"
        events.append(Row(at=h.changed_at, who=h.display_name, what=what, note=h.reason, bad=h.to_status == "short"))
    for m in moves:
        if m.kind == "pick":
            what = f"Vychystané {m.sku} {num(m.qty)} {m.uom or ''} z {m.from_code or m.from_id or '—'}" + \
                   (f" do {box(m.to_parcel_id)}" if m.to_parcel_id else (f" na {m.to_code}" if m.to_code else ""))
        else:
            what = f"Vrátené {m.sku} {num(m.qty)} {m.uom or ''}" + \
                   (f" z {box(m.from_parcel_id)}" if m.from_parcel_id else "") + (f" na {m.to_code}" if m.to_code else "")
        events.append(Row(at=m.occurred_at, who=m.display_name, what=what,
                          note="zadané ručne" if m.entry_method == "manual" else None, bad=False))
    for s in signals:
        events.append(Row(at=s.occurred_at, who=s.display_name, what=f"{SIGNALS[s.kind]}: {s.sku} na {s.location_code}",
                          note=s.note, bad=True))
    events.sort(key=lambda e: _utc(e.at))
    return taken, out_parcels, events[-TIMELINE_MAX:]


def _utc(v):
    return v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def _order_page(request, me, order_id, status=200, error=None, step=None):
    with request.app.state.db.connect() as c:
        head, lines = _order(c, order_id)
        if head is None:
            return render(request, "notfound.html", 404, me=me, what=f"Výdajka {order_id} neexistuje.")
        tz = zone_of(warehouses(c), head.warehouse_id)
        taken, parcels, events = _trail(c, order_id, lines)
        order_parts = part_summary(c, [order_id]).get(order_id, [])        # V-D6
        checks = checks_of(c, [x.id for x in parcels])                     # V-C1: parcel checks
        checkers = c.all(f"SELECT DISTINCT u.id, u.display_name FROM {S}.app_user u JOIN {S}.user_role r "
                         "ON r.user_id = u.id WHERE u.is_active = %(a)s AND r.role IN ('picker', 'packer', 'supervisor') "
                         "ORDER BY u.display_name", {"a": True}) if can(me, "assign_parcel_check") else []
    return render(request, "order.html", status, me=me, o=head, lines=lines, tz=tz, error=error,
                  taken=taken, parcels=parcels, events=events, parcel_status=PARCEL_STATUS, parts=order_parts,
                  step=step or str(uuid.uuid4()), done=DONE.get(request.query_params.get("done")),
                  can_allocate=can(me, "allocate") and head.status in ("new", "short", "allocated"),
                  can_cancel=(can(me, "cancel_order") and bool(head.local_doc)
                              and head.status in ("new", "allocated", "short", "released", "picking")),
                  can_priority=can(me, "set_order_priority") and head.status in PRIORITY_OPEN,
                  priorities=PRIORITIES, checks=checks, checkers=checkers, check_status=CHECK_STATUS,
                  can_check=can(me, "assign_parcel_check"), can_resolve=can(me, "resolve_parcel_check"))


@router.get("/orders/{order_id}")
def order_page(request: Request, order_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _order_page(request, me, order_id)


@router.post("/orders/{order_id}")
async def order_action(request: Request, order_id: int):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_order_page, request, me, order_id, 400, EXPIRED)
    action, step = form.get("action"), form.get("step")

    def act():
        if action == "allocate":
            return do(request, me, "allocate", step, order_id=order_id), "allocated"
        if action == "cancel":
            with request.app.state.db.connect() as c:
                head, _ = _order(c, order_id)
            if head is None or not head.local_doc:                # an order from ERP is cancelled by ERP
                return (None, "Výdajku z ERP ruší ERP."), None
            reason = (form.get("reason") or "").strip()[:500]
            if not reason:
                return (None, "Napíšte dôvod zrušenia."), None
            return do(request, me, "cancel_order", step, order_id=order_id, reason=reason), "cancelled"
        if action == "priority":
            priority = _int(form.get("priority"))
            if priority not in PRIORITIES:
                return (None, "Vyberte prioritu."), None
            return do(request, me, "set_order_priority", step, order_id=order_id, priority=priority), "priority"
        if action == "priority_clear":
            return do(request, me, "set_order_priority", step, order_id=order_id), "priority_clear"
        if action == "check_assign":                                   # V-C1: parcel check
            mode = form.get("mode") if form.get("mode") in ("items", "qty") else None
            if mode is None:
                return (None, "Vyberte režim kontroly."), None
            return do(request, me, "assign_parcel_check", step, parcel_id=_int(form.get("parcel_id")), mode=mode,
                      user_id=_int(form.get("user_id")), note=(form.get("note") or "").strip()[:500] or None), "check"
        if action == "check_resolve":
            note = (form.get("note") or "").strip()[:500]
            if not note:
                return (None, "Napíšte, ako sa rozdiel vyriešil."), None
            return do(request, me, "resolve_parcel_check", step, check_id=_int(form.get("check_id")),
                      note=note), "check_resolved"
        return (None, "Neznámy krok."), None
    (result, err), done = await run_in_threadpool(act)
    if err:
        return await run_in_threadpool(_order_page, request, me, order_id, 409, err, step)
    return back(f"/web/orders/{order_id}", done)


# ------------------------------------------------------------------ manual order

_SPLIT = re.compile(r"[\t;]+|\s+")


def parse_lines(text):
    """Lines "code quantity" (also code;quantity or columns copied from Excel). Returns (lines, errors)."""
    out, errors = [], []
    for n, raw in enumerate((text or "").splitlines(), 1):
        raw = raw.strip()
        if not raw:
            continue
        parts = [x for x in _SPLIT.split(raw) if x]
        if len(parts) < 2:
            errors.append(f"Riadok {n}: chýba množstvo („{raw[:60]}“)")
            continue
        code, qty = " ".join(parts[:-1]), parts[-1].replace(",", ".")
        try:
            q = Decimal(qty)
        except InvalidOperation:
            errors.append(f"Riadok {n}: „{parts[-1]}“ nie je množstvo")
            continue
        if not q.is_finite() or q <= 0 or q != q.quantize(Decimal("0.001")):
            errors.append(f"Riadok {n}: množstvo musí byť kladné, najviac 3 desatinné miesta")
            continue
        out.append((n, code, q))
    if len(out) > LINES_MAX:
        errors.append(f"Výdajka má najviac {LINES_MAX} riadkov")
    return out, errors


def resolve_codes(c, erp_system_id, lines):
    """Line code -> item code in the system (SKU, or a barcode of the item). Returns ([(code, quantity)], errors)."""
    out, errors = [], []
    for n, code, qty in lines:
        erp_code = normalize_code(raw_scan(code))
        found = c.column(f"SELECT erp_code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                         {"e": erp_system_id, "c": erp_code})
        if not found:
            p = {"e": erp_system_id}
            found = c.column(f"""
SELECT DISTINCT r.erp_code FROM {S}.item_barcode b JOIN {S}.erp_item_ref r ON r.item_id = b.item_id
 WHERE r.erp_system_id = %(e)s AND b.barcode IN ({in_list('bc', barcode_candidates(code), p)})""", p)
        if len(found) != 1:
            errors.append(f"Riadok {n}: " + (f"neznámy kód artikla „{code}“" if not found
                                              else f"kód „{code}“ patrí viacerým artiklom"))
        else:
            out.append((found[0], qty))
    return out, errors


def _replayed(db, me, step):
    """Result of a manual order form that already went through once (second sending): the document number would
    differ, so the domain would not see it as a repeat — the order would be created twice."""
    try:
        step_id = uuid.UUID(step)
    except (TypeError, ValueError):
        return None
    with db.connect() as c:
        r = c.one(f"SELECT command, result FROM {S}.client_command WHERE step_scope = %(d)s "
                  "AND client_step_id = %(s)s AND final = %(t)s", {"d": me.who.device_id, "s": step_id, "t": True})
    if r is None or r.command != "create_outbound_order":
        return None
    return json.loads(r.result) if isinstance(r.result, str) else r.result


def _next_doc_no(c, erp_system_id, today):
    prefix = f"V{today:%y%m%d}-"
    n = c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_order WHERE erp_system_id = %(e)s AND erp_doc_id LIKE %(p)s",
                 {"e": erp_system_id, "p": prefix + "%"})
    return f"{prefix}{n + 1:03d}"


def _new_form(request, me, status=200, errors=None, form=None):
    with request.app.state.db.connect() as c:
        systems, whs = local_systems(c), warehouses(c)
    form = form or {}
    return render(request, "order_new.html", status, me=me, systems=systems, whs=whs, priorities=PRIORITIES,
                  errors=errors or [], form=form, step=form.get("step") or str(uuid.uuid4()),
                  allowed=can(me, "create_outbound_order"))


@router.get("/orders-new")
def order_new_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _new_form(request, me)


def _create(request, me, form):
    """Creates a manual order (and allocates it at once if asked). Returns (order id, errors)."""
    db = request.app.state.db
    with db.connect() as c:
        systems, whs = {s.id: s for s in local_systems(c)}, {w.id: w for w in warehouses(c)}
        erp = _int(form.get("erp")) or (next(iter(systems)) if len(systems) == 1 else None)
        wh = _int(form.get("warehouse")) or (next(iter(whs)) if len(whs) == 1 else None)
        errors = []
        if erp not in systems:
            errors.append("Vyberte sklad bez ERP (ručné výdajky sa v sklade s ERP nezakladajú).")
        if wh not in whs:
            errors.append("Vyberte sklad.")
        lines, bad = parse_lines(form.get("lines"))
        errors += bad
        if not lines and not bad:
            errors.append("Zadajte aspoň jeden riadok: kód artikla a množstvo.")
        if errors:
            return None, errors
        resolved, bad = resolve_codes(c, erp, lines)
        if bad:
            return None, bad
        tz = ZoneInfo(whs[wh].time_zone)
    priority = _int(form.get("priority"))
    due = None
    if form.get("due"):
        try:
            d = date.fromisoformat(form["due"])
            due = datetime(d.year, d.month, d.day, 12, tzinfo=tz)
        except ValueError:
            return None, ["Termín nie je platný dátum."]
    kw = dict(warehouse_id=wh, erp_system_id=erp, priority=priority if priority in PRIORITIES else 50,
              lines=[(str(i), code, qty) for i, (code, qty) in enumerate(resolved, 1)],
              customer_ref=_text(form.get("customer"), 100), due_at=due)
    result, err = _replayed(db, me, form.get("step")), None
    for _ in range(0 if result else 3):    # another person may have taken the number meanwhile — try the next
        with db.connect() as c:
            no = _next_doc_no(c, erp, datetime.now(tz).date())
        result, err = do(request, me, "create_outbound_order", form.get("step"), erp_doc_id=no, erp_doc_no=no, **kw)
        if err is None or "už existuje" not in err:
            break
    if err:
        return None, [err]
    oid = result["order_id"]
    if form.get("allocate") == "1":
        do(request, me, "allocate", str(uuid.uuid5(uuid.UUID(form["step"]), "allocate")), order_id=oid)
    return oid, []


@router.post("/orders-new")
async def order_new_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_new_form, request, me, 400, [EXPIRED], form)
    oid, errors = await run_in_threadpool(_create, request, me, form)
    if errors:
        return await run_in_threadpool(_new_form, request, me, 400, errors, form)
    return back(f"/web/orders/{oid}", "created")


# ------------------------------------------------------------------ vlny

@router.post("/waves")
async def wave_create(request: Request):
    """A wave from the chosen orders (allocated, without a wave, one warehouse); release=1 releases it at once."""
    me, form = await posted(request, multi=("order_id",))
    if me is None:
        return to_login(request)
    nxt = _back_url(form)
    if not csrf_ok(request, form):
        return render(request, "message.html", 400, me=me, title="Vlna", errors=[EXPIRED], back=nxt)
    ids = sorted({i for i in (_int(x) for x in form.get("order_id", [])) if i is not None})[:1000]

    def make():
        if not ids:
            return None, "Vyberte aspoň jednu výdajku."
        with request.app.state.db.connect() as c:
            p = {}
            whs = c.column(f"SELECT DISTINCT warehouse_id FROM {S}.outbound_order WHERE id IN ({in_list('o', ids, p)})",
                           p)
        if len(whs) != 1:
            return None, "Vlna je vždy z jedného skladu — vyberte výdajky toho istého skladu."
        return do(request, me, "create_wave", form.get("step"), warehouse_id=whs[0], order_ids=ids,
                  release=form.get("release") == "1")
    result, err = await run_in_threadpool(make)
    if err:
        return render(request, "message.html", 409, me=me, title="Vlna", errors=[err], back=nxt)
    return back(f"/web/waves/{result['wave_id']}", "released" if result["status"] == "released" else "wave")


@router.get("/waves")
def waves_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    wh, status = _int(q.get("warehouse")), q.get("status") if q.get("status") in WAVE_STATUS else None
    rows = api(WV.wave_list, request, warehouse_id=wh, status=status, limit=200)["rows"]
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
    return render(request, "waves.html", me=me, rows=rows, whs=whs, tz=zone_of(whs, wh),
                  f={"warehouse": wh, "status": status})


def _wave_page(request, me, wave_id, status=200, error=None, step=None):
    with request.app.state.db.connect() as c:
        w = c.one(f"""
SELECT w.id, w.wave_no, w.warehouse_id, w.status, w.release_mode, w.cancel_reason, w.created_at, w.released_at,
       w.done_at, t.code AS template_code, cu.display_name AS created_name, ru.display_name AS released_name
  FROM {S}.wave w LEFT JOIN {S}.wave_template t ON t.id = w.template_id
  LEFT JOIN {S}.app_user cu ON cu.id = w.created_by LEFT JOIN {S}.app_user ru ON ru.id = w.released_by
 WHERE w.id = %(w)s""", {"w": wave_id})
        if w is None:
            return render(request, "notfound.html", 404, me=me, what=f"Vlna {wave_id} neexistuje.")
        orders = c.all(f"""
SELECT {OUTBOUND}, e.code AS erp_code
  {OUTBOUND_FROM} JOIN {S}.erp_system e ON e.id = o.erp_system_id
 WHERE o.wave_id = %(w)s ORDER BY o.id""", {"w": wave_id})
        runs = c.all(f"""
SELECT r.id, r.method, r.status, r.part_no, r.slots, r.planned_s, r.started_at, r.last_seen_at, r.done_at,
       u.display_name AS assigned_name, cl.code AS cart_code,
       (SELECT COUNT(*) FROM {S}.task t WHERE t.pick_run_id = r.id) AS tasks,
       (SELECT COUNT(*) FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('done', 'cancelled')) AS tasks_done
  FROM {S}.pick_run r LEFT JOIN {S}.app_user u ON u.id = r.assigned_to
  LEFT JOIN {S}.location cl ON cl.id = r.cart_location_id
 WHERE r.wave_id = %(w)s ORDER BY r.id""", {"w": wave_id})
        tz = zone_of(warehouses(c), w.warehouse_id)
    allowed = {n: can(me, n) for n in ("release_wave", "unrelease_wave", "cancel_wave")}
    return render(request, "wave.html", status, me=me, w=w, orders=orders, runs=runs, tz=tz, error=error,
                  step=step or str(uuid.uuid4()), done=DONE.get(request.query_params.get("done")),
                  can_release=allowed["release_wave"] and w.status == "open",
                  can_cancel=allowed["cancel_wave"] and w.status == "open",
                  can_unrelease=(allowed["unrelease_wave"] and w.status == "released"
                                 and not any(r.status not in ("open", "cancelled") for r in runs)),
                  live=w.status in ("released", "picking"))


@router.get("/waves/{wave_id}")
def wave_page(request: Request, wave_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _wave_page(request, me, wave_id)


@router.post("/waves/{wave_id}")
async def wave_action(request: Request, wave_id: int):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_wave_page, request, me, wave_id, 400, EXPIRED)
    action, step = form.get("action"), form.get("step")

    def act():
        if action == "release":
            return do(request, me, "release_wave", step, wave_id=wave_id), "released"
        if action == "unrelease":
            return do(request, me, "unrelease_wave", step, wave_id=wave_id), "unreleased"
        if action == "cancel":
            reason = (form.get("reason") or "").strip()[:500] or "zrušené na webe"
            return do(request, me, "cancel_wave", step, wave_id=wave_id, reason=reason), "wave_cancelled"
        return (None, "Neznámy krok."), None
    (result, err), done = await run_in_threadpool(act)
    if err:
        return await run_in_threadpool(_wave_page, request, me, wave_id, 409, err, step)
    return back(f"/web/waves/{wave_id}", done)
