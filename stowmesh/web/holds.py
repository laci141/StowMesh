"""Held stock on the web (review v19 #287, docs/behaviour.md 3.11): what is held and why (a complaint, quality
control, damage), releasing it, and holding free goods of a place — hold_stock / release_stock. The goods stay where
they lie; held stock is never allocated, released goods on a shelf go at once to orders still missing them."""
import uuid
from urllib.parse import quote

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .reports import _int, warehouses, zone_of

ROWS_MAX = 500
DONE = {"held": Msg("The goods are held — they are not picked until released."),
        "released": Msg("The goods are released — orders missing them get them."),
        "code": Msg("The hold code is saved.")}


def _place(c, wh, code):
    code = (code or "").strip().upper()
    return c.one(f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                 {"w": wh, "c": code}) if code else None


def _page(request, me, status=200, errors=None, wh=None, form=None):
    q = request.query_params
    form = form or {}
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(q.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        codes = c.all(f"SELECT code, name FROM {S}.hold_code ORDER BY code")
        held, free, place, asked = [], [], None, form.get("place", q.get("place", ""))
        if wh is not None:
            held = c.all(f"""
SELECT {TOP[c.dialect]} s.id, s.qty, s.hold_code, h.name AS hold_name, s.held_at, u.display_name AS held_name,
       s.location_id, l.code AS location_code, s.item_id, i.sku, i.name AS item_name, i.uom, lt.received_at AS lot_received, lt.best_before
  FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id JOIN {S}.item i ON i.id = s.item_id
  JOIN {S}.lot lt ON lt.id = s.lot_id LEFT JOIN {S}.hold_code h ON h.code = s.hold_code
  LEFT JOIN {S}.app_user u ON u.id = s.held_by
 WHERE s.warehouse_id = %(w)s AND s.hold_code IS NOT NULL AND s.qty > 0
 ORDER BY s.held_at, s.id {LIMIT[c.dialect]}""", {"w": wh, "limit": ROWS_MAX})
            place = _place(c, wh, asked)
            if place is not None:
                free = c.all(f"""
SELECT s.id, s.qty - s.allocated_qty AS free_qty, s.allocated_qty, s.location_id, l.code AS location_code,
       s.item_id, i.sku, i.name AS item_name, i.uom, lt.received_at AS lot_received, lt.best_before
  FROM {S}.location_effective le JOIN {S}.stock s ON s.location_id = le.id
  JOIN {S}.location l ON l.id = s.location_id JOIN {S}.item i ON i.id = s.item_id JOIN {S}.lot lt ON lt.id = s.lot_id
 WHERE le.effective_id = %(p)s AND s.hold_code IS NULL AND s.parcel_id IS NULL AND s.qty > s.allocated_qty
 ORDER BY i.sku, s.id""", {"p": place.id})
        tz = zone_of(whs, wh)
    if asked and place is None and not errors:
        errors, status = [Msg("Unknown place {code}", code=asked.strip().upper())], 404 if status == 200 else status
    return render(request, "holds.html", status, me=me, whs=whs, wh=wh, codes=codes, held=held, free=free,
                  place=place, asked=asked, tz=tz, form=form, errors=errors or [], step=str(uuid.uuid4()),
                  can_hold=can(me, "hold_stock"), can_release=can(me, "release_stock"),
                  can_code=can(me, "upsert_hold_code"), cut=ROWS_MAX if len(held) == ROWS_MAX else 0,
                  done=DONE.get(q.get("done")))


@router.get("/holds")
def holds_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _act(request, me, form):
    wh, step, action = _int(form.get("warehouse")), form.get("step"), form.get("action")
    stock_id, reason = _int(form.get("stock")) or 0, (form.get("reason") or "").strip() or None
    qty = (form.get("qty") or "").strip().replace(",", ".")
    if action == "hold":
        _, err = do(request, me, "hold_stock", step, stock_id=stock_id, qty=qty, hold=form.get("hold") or "",
                    reason=reason)
        done, url = "held", f"/web/holds?warehouse={wh}&place={quote((form.get('place') or '').strip())}"
    elif action == "release":
        _, err = do(request, me, "release_stock", step, stock_id=stock_id, qty=qty, reason=reason)
        done, url = "released", f"/web/holds?warehouse={wh}"
    elif action == "code":
        _, err = do(request, me, "upsert_hold_code", step, code=form.get("code") or "", name=form.get("name") or "")
        done, url = "code", f"/web/holds?warehouse={wh}"
    else:
        err, done, url = Msg("Unknown step."), None, None
    if err:
        return _page(request, me, 409, [err], wh, form)
    return back(url, done)


@router.post("/holds")
async def holds_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")), form)
    return await run_in_threadpool(_act, request, me, form)
