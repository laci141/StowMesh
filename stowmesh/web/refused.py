"""Not through (Z104, review v20 A9): steps of the scanners the server refused long after the scan. Goods may lie elsewhere
than the stock says, so the office looks at each, puts it right (a count, a receipt opened again …) and settles it with a
note. A step the scanner sent again and the server wrote disappears by itself; a settled one is not written any more."""
import json
import uuid
from datetime import timezone

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S, in_list, normalize_code
from ..counting import kept_args, row_id
from ..db import Row
from ..i18n import Msg, from_json
from ..refusals import LINES, WAITING
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .reports import _int, own, warehouses, wh_where, zone_of

ROWS_MAX = 500
VIEWS = {"waiting": Msg("Waiting for the office"), "settled": Msg("Settled"), "all": Msg("All refused steps")}
DONE = {"settled": Msg("The step is settled — it is not written even when the scanner sends it again.")}
COMMAND = {"receive": Msg("Receiving"), "receive_return": Msg("Return"), "receive_unexpected": Msg("Goods not on a receipt"),
           "capture_new_goods": Msg("New goods"), "putaway": Msg("Move"), "tag_move": Msg("Move of a tag"),
           "pick": Msg("Pick"), "collect_stop": Msg("Pick on a cart"), "pick_short": Msg("Not found"),
           "move_allocated": Msg("Move"), "unpick": Msg("Pick taken back"), "sort_item": Msg("Sorting into parcels"),
           "count_scan": Msg("Count"), "finish_location": Msg("Place counted"), "tag_return": Msg("Put back on stock"),
           "correct_receipt": Msg("Correction of a receipt"), "lend": Msg("Loan"), "return_loan": Msg("Return of a loan"),
           "issue_stock": Msg("Issue without a document"), "receive_free": Msg("Receiving without a document")}
# what the arguments of a step name: argument -> (columns, tables, key)
NAMES = {
    "inbound_line_id": ("l.id, o.warehouse_id, i.sku, i.name AS item_name, l.erp_item_code, o.id AS receipt_id, o.erp_doc_no AS doc",
                        "inbound_line l JOIN {S}.inbound_order o ON o.id = l.order_id LEFT JOIN {S}.item i ON i.id = l.item_id",
                        "l.id"),
    "stock_id": ("s.id, x.warehouse_id, i.sku, i.name AS item_name, x.code AS from_code",
                 "stock s JOIN {S}.item i ON i.id = s.item_id JOIN {S}.location x ON x.id = s.location_id", "s.id"),
    "task_id": ("t.id, t.warehouse_id, i.sku, i.name AS item_name, o.id AS outbound_id, o.erp_doc_no AS doc",
                "task t LEFT JOIN {S}.item i ON i.id = t.item_id LEFT JOIN {S}.outbound_line l ON l.id = t.outbound_line_id "
                "LEFT JOIN {S}.outbound_order o ON o.id = l.order_id", "t.id"),
    "location_id": ("x.id, x.warehouse_id, x.code AS place", "location x", "x.id"),
    "to_location_id": ("x.id, x.warehouse_id, x.code AS place", "location x", "x.id"),
    "item_id": ("i.id, i.sku, i.name AS item_name", "item i", "i.id"),        # last: what the person had in hand (v22 A5)
}


def _named(c, me, rows):
    """Each row with the item, places and document its arguments name — not those of a warehouse the person does not
    work in (a scan of a foreign place is refused for that)."""
    found = {}
    for key, (cols, tables, pk) in NAMES.items():
        ids = sorted({row_id(r["args"].get(key)) for r in rows} - {None})
        p = {}
        if ids:
            found[key] = {x.id: x for x in c.all(f"SELECT {cols} FROM {S}.{tables.format(S=S)} "
                                                 f"WHERE {pk} IN ({in_list('i', ids, p)})", p)
                          if x.get("warehouse_id") is None or own(me, x.warehouse_id)}
    for r in rows:
        r["what"] = {}
        for key, by_id in found.items():
            r["what"].update({k: v for k, v in (by_id.get(row_id(r["args"].get(key))) or {}).items() if k not in ("id", "warehouse_id") and v is not None})
    return rows


# what a step names -> the movements of the same goods on the same document (or of the same stock row)
LATER = {
    "inbound_line_id": "{S}.inbound_line k JOIN {S}.stock_movement m ON m.item_id = k.item_id AND m.inbound_line_id = k.id",
    "task_id": "{S}.task k JOIN {S}.stock_movement m ON m.item_id = k.item_id AND m.task_id = k.id",
    "stock_id": "{S}.stock k JOIN {S}.stock_movement m ON m.stock_from_id = k.id",
}


def _utc(t):
    return t if t is None or t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def _later(c, found):
    """Z108: r["later"] = what was written after the scan of the step for the same goods on its document — the worker
    may have done the work again as a new step, so booking it by hand too would book it twice."""
    open_ = [r for r in found if r["waiting"]]
    for r in found:
        r["later"] = []
    for key, tables in LATER.items():
        mine = [r for r in open_ if row_id(r["args"].get(key))]
        if not mine:
            continue
        p = {"since": min(_utc(r.client_time or r.refused_at) for r in mine)}
        ids = in_list("i", sorted({row_id(r["args"][key]) for r in mine}), p)
        by = {}
        for m in c.all(f"SELECT k.id AS k_id, m.qty, m.occurred_at, u.display_name FROM {tables.format(S=S)} "
                       f"JOIN {S}.app_user u ON u.id = m.user_id WHERE k.id IN ({ids}) AND m.occurred_at > %(since)s "
                       "ORDER BY m.occurred_at", p):
            by.setdefault(m.k_id, []).append(m)
        for r in mine:
            since = _utc(r.client_time or r.refused_at)
            r["later"] += [m for m in by.get(row_id(r["args"][key]), ()) if _utc(m.occurred_at) > since]
    return found


def _lines(args):
    """The lines of an issue or a receipt without a document."""
    return [x for k in LINES if isinstance(args.get(k), list) for x in args[k] if isinstance(x, dict)]


def rows(c, me, view="waiting", wh=None, limit=ROWS_MAX):
    p = {"limit": limit, "final": True}
    where = {"waiting": f"r.late = %(final)s AND {WAITING}", "settled": "r.settled_at IS NOT NULL", "all": "1 = 1"}[view]
    if cond := wh_where(me, "r.warehouse_id", wh, p):
        where += f" AND {cond}"
    out = c.all(f"""
SELECT {TOP[c.dialect]} r.id, r.command, r.args, r.step_lines, r.code, r.message, r.client_time, r.refused_at, r.tries, r.late,
       r.dropped_at, r.settled_at, r.note, d.code AS device, u.display_name, s.display_name AS settled_name,
       CASE WHEN {WAITING} THEN 1 ELSE 0 END AS waiting
  FROM {S}.refused_step r JOIN {S}.device d ON d.id = r.device_id LEFT JOIN {S}.app_user u ON u.id = r.user_id
  LEFT JOIN {S}.app_user s ON s.id = r.settled_by
 WHERE {where} ORDER BY r.id DESC {LIMIT[c.dialect]}""", p)
    found = [Row(r, args=json.loads(r.args), reason=from_json(json.loads(r.message)),
                 lines=[{"args": x} for x in _lines(kept_args(r))]) for r in out]
    lines = [x for r in found for x in r.lines]
    for i in range(0, len(lines), CHUNK):
        _named(c, me, lines[i:i + CHUNK])
    return _later(c, _named(c, me, found))


# what the arguments of a step name -> the places of its goods
_PLACES = {
    "location_id": "SELECT x.id, x.code FROM {S}.location x WHERE x.id",
    "stock_id": "SELECT x.id, x.code FROM {S}.stock s JOIN {S}.location x ON x.id = s.location_id WHERE s.id",
    "task_id": "SELECT x.id, x.code FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
               "JOIN {S}.location x ON x.id = s.location_id WHERE a.task_id",
    "tag_code": "SELECT x.id, x.code FROM {S}.location t JOIN {S}.location x ON x.id = t.id OR x.id = t.parent_id "
                "WHERE t.kind = 'tag' AND t.code",
}
CHUNK = 1000                    # SQL Server: at most 2 100 parameters in a statement


def places_of(c, me, wh):
    """Review v21 B2: {location_id: code} of the places the steps still waiting for the office speak of - their count
    differences may not be true until the step is settled. Every such step, not only those the page shows (v22 A30)."""
    p, named = {"final": True}, {k: set() for k in _PLACES}
    cond = wh_where(me, "r.warehouse_id", wh, p)
    for row in c.all(f"SELECT r.args, r.step_lines FROM {S}.refused_step r WHERE r.late = %(final)s AND {WAITING}"
                     + (f" AND {cond}" if cond else ""), p):
        args = kept_args(row)
        for part in [args, *_lines(args)]:
            for k in ("location_id", "to_location_id", "stock_id", "task_id"):
                named["location_id" if k == "to_location_id" else k].add(row_id(part.get(k)))
            if isinstance(part.get("tag_code"), str):
                named["tag_code"].add(normalize_code(part["tag_code"]))
    out = {}
    for k, sql in _PLACES.items():
        ids = sorted(named[k] - {None})
        for i in range(0, len(ids), CHUNK):
            p = {}
            out.update((r.id, r.code) for r in c.all(f"{sql.format(S=S)} IN ({in_list('v', ids[i:i + CHUNK], p)})", p))
    return dict(sorted(out.items(), key=lambda x: x[1]))


def _page(request, me, status=200, errors=None):
    q = request.query_params
    view = q.get("view") if q.get("view") in VIEWS else "waiting"
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        wh = _int(q.get("warehouse"))
        wh = wh if wh in {w.id for w in whs} else None
        found = rows(c, me, view, wh)
    return render(request, "refused.html", status, me=me, rows=found, view=view, views=VIEWS, whs=whs, wh=wh,
                  commands=COMMAND, tz=zone_of(whs, wh), errors=errors or [], step=str(uuid.uuid4()),
                  can_settle=can(me, "settle_refused_step"), cut=ROWS_MAX if len(found) == ROWS_MAX else 0,
                  done=DONE.get(q.get("done")))


@router.get("/refused")
def refused_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _settle(request, me, form):
    _, err = do(request, me, "settle_refused_step", form.get("step"), refused_step_id=_int(form.get("refused")) or 0,
                note=form.get("note") or "")
    if err:
        return _page(request, me, 409, [err])
    return back("/web/refused", "settled")


@router.post("/refused")
async def refused_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED])
    return await run_in_threadpool(_settle, request, me, form)
