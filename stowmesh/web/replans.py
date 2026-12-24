"""Replan requests on the web (review v19 #287): a shortage from a count, "Not found", a moved tag, an expired lot or a
swap with another order — each waits until its allocation is moved elsewhere (process_replan). Normally that happens
right after the step or within minutes by the scheduler; one still open here holds its order (the issue document waits),
so the supervisor processes it with one click and sees the order it belongs to."""
import uuid
from datetime import datetime, timezone

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .picking import duration
from .reports import _int, warehouses, zone_of

ROWS_MAX = 300
VIEWS = {"open": Msg("Waiting"), "done": Msg("Processed"), "cancelled": Msg("Cancelled")}
REASON = {"count_shortage": Msg("Shortage found by a count"), "reserved_by_other": Msg("Goods reserved for another order"),
          "not_found": Msg("Not found on the place"), "tag_moved": Msg("Tag moved elsewhere"),
          "expired": Msg("Expired lot")}
DONE = {"processed": Msg("The request is processed — the order has its goods from another place, or the line is short.")}


def _page(request, me, status=200, errors=None, wh=None, view=None):
    q = request.query_params
    view = view if view in VIEWS else (q.get("view") if q.get("view") in VIEWS else "open")
    now = datetime.now(timezone.utc)
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(q.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        rows = [] if wh is None else c.all(f"""
SELECT {TOP[c.dialect]} r.id, r.reason, r.status, r.location_id, l.code AS location_code, r.item_id, i.sku,
       i.name AS item_name, i.uom, r.writeoff_qty, r.qty, r.count_id, r.created_at, r.done_at, r.cancel_reason,
       a.order_id, o.erp_doc_no, u.display_name AS created_name
  FROM {S}.replan_request r
  JOIN {S}.location l ON l.id = r.location_id
  JOIN {S}.item i ON i.id = r.item_id
  LEFT JOIN {S}.allocation a ON a.id = r.allocation_id
  LEFT JOIN {S}.outbound_order o ON o.id = a.order_id
  LEFT JOIN {S}.app_user u ON u.id = r.created_by
 WHERE r.warehouse_id = %(w)s AND r.status = %(st)s
 ORDER BY {'r.created_at, r.id' if view == 'open' else 'r.id DESC'} {LIMIT[c.dialect]}""",
                                           {"w": wh, "st": view, "limit": ROWS_MAX})
        tz = zone_of(whs, wh)
    return render(request, "replans.html", status, me=me, whs=whs, wh=wh, rows=rows, view=view, views=VIEWS,
                  reasons=REASON, now=now, tz=tz, duration=duration, errors=errors or [], step=str(uuid.uuid4()),
                  can_process=can(me, "process_replan"), cut=ROWS_MAX if len(rows) == ROWS_MAX else 0,
                  done=DONE.get(q.get("done")))


@router.get("/replans")
def replans_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _act(request, me, form):
    wh = _int(form.get("warehouse"))
    _, err = do(request, me, "process_replan", form.get("step"), request_id=_int(form.get("request")) or 0)
    if err:
        return _page(request, me, 409, [err], wh)
    return back(f"/web/replans?warehouse={wh}", "processed")


@router.post("/replans")
async def replans_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_act, request, me, form)
