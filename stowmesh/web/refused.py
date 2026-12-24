"""Not through (Z104, review v20 A9): steps of the scanners the server refused long after the scan. Goods may lie elsewhere
than the stock says, so the office looks at each, puts it right (a count, a receipt opened again …) and settles it with a
note. A step the scanner sent again and the server wrote disappears by itself; a settled one is not written any more."""
import json
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S, in_list
from ..db import Row
from ..i18n import Msg, from_json
from ..refusals import WAITING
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
           "correct_receipt": Msg("Correction of a receipt"), "lend": Msg("Loan"), "return_loan": Msg("Return of a loan")}
# what the arguments of a step name: argument -> (columns, tables, key)
NAMES = {
    "item_id": ("i.id, i.sku, i.name AS item_name", "item i", "i.id"),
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
}


def _named(c, me, rows):
    """Each row with the item, places and document its arguments name — not those of a warehouse the person does not
    work in (a scan of a foreign place is refused for that)."""
    found = {}
    for key, (cols, tables, pk) in NAMES.items():
        ids = sorted({r["args"][key] for r in rows if isinstance(r["args"].get(key), int)})
        p = {}
        if ids:
            found[key] = {x.id: x for x in c.all(f"SELECT {cols} FROM {S}.{tables.format(S=S)} "
                                                 f"WHERE {pk} IN ({in_list('i', ids, p)})", p)
                          if x.get("warehouse_id") is None or own(me, x.warehouse_id)}
    for r in rows:
        r["what"] = {}
        for key, by_id in found.items():
            r["what"].update({k: v for k, v in (by_id.get(r["args"].get(key)) or {}).items() if k not in ("id", "warehouse_id") and v is not None})
    return rows


def rows(c, me, view="waiting", wh=None, limit=ROWS_MAX):
    p = {"limit": limit, "final": True}
    where = {"waiting": f"r.late = %(final)s AND {WAITING}", "settled": "r.settled_at IS NOT NULL", "all": "1 = 1"}[view]
    if cond := wh_where(me, "r.warehouse_id", wh, p):
        where += f" AND {cond}"
    out = c.all(f"""
SELECT {TOP[c.dialect]} r.id, r.command, r.args, r.code, r.message, r.client_time, r.refused_at, r.tries, r.late,
       r.settled_at, r.note, d.code AS device, u.display_name, s.display_name AS settled_name,
       CASE WHEN {WAITING} THEN 1 ELSE 0 END AS waiting
  FROM {S}.refused_step r JOIN {S}.device d ON d.id = r.device_id LEFT JOIN {S}.app_user u ON u.id = r.user_id
  LEFT JOIN {S}.app_user s ON s.id = r.settled_by
 WHERE {where} ORDER BY r.id DESC {LIMIT[c.dialect]}""", p)
    return _named(c, me, [Row(r, args=json.loads(r.args), reason=from_json(json.loads(r.message))) for r in out])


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
