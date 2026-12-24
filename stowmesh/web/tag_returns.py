"""Web: returned tags (Z82) - what the pickers stocked back, with the original issue; a supervisor cancels the return.
Codes adopted as labels by a scan (AI review v19 #2 A3) — the office takes back one that is not used."""
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .reports import warehouses, wh_where, zone_of

LIST_MAX = 500
DONE = {"cancelled": Msg("Putting back on stock is cancelled, the tag is issued again.")}


def _page(request, me, status=200, error=None):
    with request.app.state.db.connect() as c:
        p = {"limit": LIST_MAX}
        mine = wh_where(me, "r.warehouse_id", None, p)
        rows = c.all(f"""
SELECT {TOP[c.dialect]} r.id, r.qty, r.returned_at, r.cancelled_at, l.code AS tag_code, pl.code AS place_code,
       i.sku, i.name AS item_name, i.uom, u.display_name AS user_name, cu.display_name AS cancelled_name,
       COALESCE(ti.issued_on, CAST(si.created_at AS DATE)) AS issued_on,
       COALESCE(ti.issued_to, pr.name, si.recipient) AS issued_to, ti.qty AS issued_qty, ti.source,
       (SELECT SUM(s.qty) FROM {S}.stock s WHERE s.location_id = r.tag_id) AS on_tag
  FROM {S}.tag_return r
  JOIN {S}.location l ON l.id = r.tag_id
  JOIN {S}.location pl ON pl.id = r.to_location_id
  JOIN {S}.item i ON i.id = r.item_id
  JOIN {S}.app_user u ON u.id = r.user_id
  LEFT JOIN {S}.app_user cu ON cu.id = r.cancelled_by
  LEFT JOIN {S}.tag_issued ti ON ti.id = r.tag_issued_id
  LEFT JOIN {S}.stock_issue si ON si.id = r.issue_id
  LEFT JOIN {S}.project pr ON pr.id = si.project_id
 {'WHERE ' + mine if mine else ''}
 ORDER BY r.id DESC {LIMIT[c.dialect]}""", p)
        tz = zone_of(warehouses(c, me), None)
    return render(request, "tag_returns.html", status, me=me, rows=rows, tz=tz, error=error,
                  steps={r.id: str(uuid.uuid4()) for r in rows}, done=DONE.get(request.query_params.get("done")),
                  can_cancel=can(me, "cancel_tag_return"))


@router.get("/tag-returns")
def tag_returns_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


@router.post("/tag-returns")
async def tag_return_cancel(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, EXPIRED)
    try:
        rid = int(form.get("tag_return_id") or "")
    except ValueError:
        return await run_in_threadpool(_page, request, me, 400, Msg("The form is not valid, load the page again."))
    result, err = await run_in_threadpool(do, request, me, "cancel_tag_return", form.get("step"), tag_return_id=rid)
    if err:
        return await run_in_threadpool(_page, request, me, 409, err)
    return back("/web/tag-returns", "cancelled")


def _adopted_page(request, me, status=200, error=None):
    """AI review v19 #2 A3: codes a scan adopted as labels; one that holds nothing and has no movement can be taken back."""
    with request.app.state.db.connect() as c:
        p = {"limit": LIST_MAX}
        mine = wh_where(me, "l.warehouse_id", None, p)          # B3.4: a code not yet a place has no warehouse
        rows = c.all(f"""
SELECT {TOP[c.dialect]} t.code, t.imported_at, u.display_name AS user_name, l.id AS tag_id, i.sku,
       (SELECT SUM(s.qty) FROM {S}.stock s WHERE s.location_id = l.id) AS on_tag,
       CASE WHEN EXISTS (SELECT 1 FROM {S}.stock_movement m WHERE m.from_location_id = l.id OR m.to_location_id = l.id)
              OR EXISTS (SELECT 1 FROM {S}.new_goods g WHERE g.tag_code = t.code AND g.status = 'waiting')
            THEN 1 ELSE 0 END AS used
  FROM {S}.tag_import t
  LEFT JOIN {S}.app_user u ON u.id = t.imported_by
  LEFT JOIN {S}.location l ON l.code = t.code AND l.kind = 'tag'
  LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE t.source = 'scan' {'AND (l.id IS NULL OR ' + mine + ')' if mine else ''}
 ORDER BY t.imported_at DESC {LIMIT[c.dialect]}""", p)
        tz = zone_of(warehouses(c, me), None)
    return render(request, "adopted_tags.html", status, me=me, rows=rows, tz=tz, error=error,
                  steps={r.code: str(uuid.uuid4()) for r in rows}, can_undo=can(me, "undo_tag_adoption"),
                  done={"undone": Msg("The code is no longer a label.")}.get(request.query_params.get("done")))


@router.get("/adopted-tags")
def adopted_tags_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _adopted_page(request, me)


@router.post("/adopted-tags")
async def adopted_tag_undo(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_adopted_page, request, me, 400, EXPIRED)
    result, err = await run_in_threadpool(do, request, me, "undo_tag_adoption", form.get("step"),
                                          code=str(form.get("code") or ""))
    if err:
        return await run_in_threadpool(_adopted_page, request, me, 409, err)
    return back("/web/adopted-tags", "undone")
