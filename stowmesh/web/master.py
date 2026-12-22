"""Master data on the web (W6): items, locations and printing labels.

Items of a warehouse without ERP (adapter none, core.own_master) are created and changed by the office with the
command save_item; items from ERP are read-only (they come in item messages). Locations are created with the command
create_locations — from a list of codes or a rack layout, with a preview before creating (all or nothing). Labels
(tags, items, locations) are PDFs from the same functions as /v1/labels; new tag numbers are given out by the command
print_tags — sending the same form again prints the same numbers again and takes no new ones.
"""
import json
import os
import re
import stat
import tempfile
import time
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import labels as LB
from ..admin import KINDS as LOC_KINDS
from ..admin import MAX_BULK
from ..api.reads import LIMIT, TOP
from ..core import LABEL_SHEETS, NO_ERP, S, DomainError, setting, barcode_candidates, in_list, raw_scan, scanned_code, tag_code
from ..i18n import Msg
from ..items import code_key
from ..labels_ods import render as render_ods
from ..labels_pdf import A4, MAX_LABELS, render as render_pdf
from . import csrf_ok, current_user, render, router, say, to_login
from .orders import EXPIRED, can, do, posted
from .reports import _int, _like, _text, item_view, own, scope, warehouses, wh_where, zone_of

LIST_MAX = 500
LOC_MAX = 1000

LOC_KIND = {"storage": Msg("Storage"), "pick": Msg("Pick face"), "receiving": Msg("kind\x04Receipt"),
            "shipping": Msg("Shipping"), "quarantine": Msg("Quarantine"), "cart": Msg("Cart"), "loan": Msg("Loans")}
LABEL_KINDS = {"tags": Msg("Tags — print known codes again"), "new_tags": Msg("Tags — new numbers"),
               "items": Msg("Items"), "locations": Msg("Locations")}
SHEETS = {   # key: (text, sheet mm, columns, rows, margin mm)
    "a4_3x8": ("A4, 3 × 8 (70 × 37 mm)", A4, 3, 8, (0.0, 0.5)),
    "a4_2x7": ("A4, 2 × 7 (105 × 42 mm)", A4, 2, 7, (0.0, 1.5)),
    "a4_4x10": ("A4, 4 × 10 (52 × 29 mm)", A4, 4, 10, (1.0, 3.5)),
    "roll_62x29": (Msg("Roll {size}", size="62 × 29 mm"), (62.0, 29.0), 1, 1, (1.0, 1.0)),
    "roll_62x40": (Msg("Roll {size}", size="62 × 40 mm"), (62.0, 40.0), 1, 1, (1.0, 1.0)),
    "roll_62x60": (Msg("Roll {size}", size="62 × 60 mm"), (62.0, 60.0), 1, 1, (1.0, 1.0)),
    "roll_100x50": (Msg("Roll {size}", size="100 × 50 mm"), (100.0, 50.0), 1, 1, (2.0, 2.0)),
}
assert tuple(SHEETS) == LABEL_SHEETS
UOMS = ("ks", "m", "kg", "l", "bal", "pár", "súprava", "m2", "m3")      # data: units of measure as stored


def _codes_text(text, limit=MAX_LABELS):
    """Codes from a text (lines, commas, semicolons, spaces), without repeats, in the given order."""
    out = []
    for part in (text or "").replace(",", "\n").replace(";", "\n").split():
        code = scanned_code(part)
        if code and code not in out:
            out.append(code)
    return out[:limit + 1]


def own_systems(c):
    return c.all(f"SELECT e.id, e.code FROM {S}.erp_system e WHERE e.adapter = %(n)s ORDER BY e.id", {"n": NO_ERP})


# ------------------------------------------------------------------ artikle

def _items(c, f):
    p, where = {"limit": LIST_MAX, "n": NO_ERP}, []
    if f.get("q"):
        p["p"], p["k"] = _like(f["q"]), code_key(f["q"])
        where.append(f"(LOWER(i.sku) LIKE %(p)s ESCAPE '!' OR LOWER(i.name) LIKE %(p)s ESCAPE '!' "
                     f"OR i.id IN (SELECT b.item_id FROM {S}.item_barcode b "
                     f"WHERE b.barcode IN ({in_list('bc', barcode_candidates(raw_scan(f['q'])), p)})) "
                     f"OR i.id IN (SELECT k.item_id FROM {S}.item_code k WHERE k.code = %(k)s))")   # P3.3
    if f.get("category"):
        where.append("i.category = %(cat)s")
        p["cat"] = f["category"]
    if f.get("erp"):
        where.append(f"i.id IN (SELECT r.item_id FROM {S}.erp_item_ref r WHERE r.erp_system_id = %(e)s)")
        p["e"] = f["erp"]
    if not f.get("all"):
        where.append("i.is_active = %(t)s")
        p["t"] = True
    return c.all(f"""
SELECT {TOP[c.dialect]} i.id, i.sku, i.name, i.category, i.uom, i.is_active, i.min_qty,
       (SELECT MIN(b.barcode) FROM {S}.item_barcode b WHERE b.item_id = i.id) AS barcode,
       (SELECT MIN(e.code) FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id
         WHERE r.item_id = i.id) AS erp_code,
       CASE WHEN EXISTS (SELECT 1 FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id
                          WHERE r.item_id = i.id AND e.adapter = %(n)s) THEN 1 ELSE 0 END AS own
  FROM {S}.item i {('WHERE ' + ' AND '.join(where)) if where else ''}
 ORDER BY i.sku {LIMIT[c.dialect]}""", p)


@router.get("/items")
def items_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    f = dict(q=_text(q.get("q"), 100), category=_text(q.get("category"), 40), erp=_int(q.get("erp")),
             all="1" if q.get("all") == "1" else None)
    with request.app.state.db.connect() as c:
        rows = _items(c, f)
        systems = c.all(f"SELECT e.id, e.code, e.adapter FROM {S}.erp_system e ORDER BY e.id")
        cats = c.column(f"SELECT DISTINCT category FROM {S}.item WHERE category IS NOT NULL ORDER BY category")
    return render(request, "items.html", me=me, rows=rows, f=f, systems=systems, cats=cats, cut=len(rows) == LIST_MAX,
                  can_create=can(me, "save_item") and any(s.adapter == NO_ERP for s in systems),
                  sheets=SHEETS)


def _item_values(c, item_id):
    """Item to edit: (form values, system of the own master data) or (None, None) when ERP changes it."""
    it = c.one(f"""
SELECT i.id, i.sku, i.name, i.uom, i.category, i.min_qty, i.weight_kg, i.volume_l,
       i.tag_tracked, i.fragile, i.is_active, r.erp_system_id
  FROM {S}.item i JOIN {S}.erp_item_ref r ON r.item_id = i.id JOIN {S}.erp_system e ON e.id = r.erp_system_id
 WHERE i.id = %(i)s AND e.adapter = %(n)s""", {"i": item_id, "n": NO_ERP})
    if it is None:
        return None
    bc = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode", {"i": item_id})
    num = lambda v: "" if v is None else format(Decimal(str(v)).normalize(), "f")   # noqa: E731
    return {"item_id": str(it.id), "erp": str(it.erp_system_id), "sku": it.sku, "name": it.name, "uom": it.uom,
            "category": it.category or "", "min_qty": num(it.min_qty),
            "weight_kg": num(it.weight_kg), "volume_l": num(it.volume_l),
            "barcodes": "\n".join(bc), "tag_tracked": "1" if it.tag_tracked else "",
            "fragile": "1" if it.fragile else "", "is_active": "1" if it.is_active else ""}


def _item_form(request, me, item_id=None, status=200, errors=None, form=None):
    with request.app.state.db.connect() as c:
        systems = own_systems(c)
        if form is None:
            form = {"uom": "ks", "is_active": "1"}
            if item_id is not None:
                form = _item_values(c, item_id)
                if form is None:
                    return render(request, "notfound.html", 404, me=me,
                                  what=Msg("Item {id} does not exist or ERP changes it (read-only on the web).", id=item_id))
        cats = c.column(f"SELECT DISTINCT category FROM {S}.item WHERE category IS NOT NULL ORDER BY category")
    return render(request, "item_form.html", status, me=me, item_id=item_id, form=form, systems=systems, cats=cats,
                  uoms=UOMS, errors=errors or [], step=form.get("step") or str(uuid.uuid4()),
                  allowed=can(me, "save_item"))


def _number(v, what, errors):
    v = (v or "").strip().replace(",", ".").replace("\u00a0", "").replace(" ", "")
    if not v:
        return None
    try:
        d = Decimal(v)
        if d.is_finite():
            return d
    except InvalidOperation:
        pass
    errors.append(Msg("{what}: “{v}” is not a number", what=what, v=v))
    return None


def _save(request, me, form, item_id):
    errors = []
    with request.app.state.db.connect() as c:
        systems = {s.id: s for s in own_systems(c)}
        if item_id is not None:
            old = _item_values(c, item_id)
            if old is None:
                return None, [Msg("ERP changes the item — it is read-only on the web.")]
            erp = int(old["erp"])
        else:
            erp = _int(form.get("erp")) or (next(iter(systems)) if len(systems) == 1 else None)
    if erp not in systems:
        errors.append(Msg("Choose master data of a warehouse without ERP — items from ERP are not created here."))
    min_qty = _number(form.get("min_qty"), Msg("Minimum"), errors)
    weight = _number(form.get("weight_kg"), Msg("Weight"), errors)
    volume = _number(form.get("volume_l"), Msg("Volume"), errors)
    if errors:
        return None, errors
    barcodes = [b.strip() for b in (form.get("barcodes") or "").replace(",", "\n").splitlines() if b.strip()]
    kw = dict(erp_system_id=erp, sku=(form.get("sku") or "").strip(), name=(form.get("name") or "").strip()[:200],
              item_id=item_id, uom=(form.get("uom") or "ks").strip()[:10] or "ks", weight_kg=weight, volume_l=volume,
              tag_tracked=form.get("tag_tracked") == "1", fragile=form.get("fragile") == "1",
              is_active=item_id is None or form.get("is_active") == "1", barcodes=barcodes,
              category=(form.get("category") or "").strip() or None, min_qty=min_qty)
    result, err = do(request, me, "save_item", form.get("step"), **kw)
    if err:
        return None, [err]
    skipped = result.get("skipped_barcodes")
    notes = ([Msg("Barcodes not saved (bad form or they belong to another code): {codes}", codes=", ".join(skipped))]
             if skipped else [])
    if result.get("sku_clash"):       # AI review v19 #2 A10: a scan of the SKU is also a label or a place
        notes.append(Msg("SKU {sku} is also the code of a label or a place — the scanner will ask which one is meant",
                         sku=result["sku"]))
    return result["item_id"], notes


@router.get("/items-new")
def item_new_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _item_form(request, me)


@router.get("/item/{item_id}/edit")
def item_edit_page(request: Request, item_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _item_form(request, me, item_id)


async def _item_submit(request, item_id):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_item_form, request, me, item_id, 400, [EXPIRED], form)
    oid, errors = await run_in_threadpool(_save, request, me, form, item_id)
    if oid is None:
        return await run_in_threadpool(_item_form, request, me, item_id, 400, errors, form)
    if errors:                     # saved, but some barcodes not — what is left is shown
        return await run_in_threadpool(_item_form, request, me, oid, 200, errors)
    return RedirectResponse(f"/web/item/{oid}?done={'item_saved' if item_id else 'item_created'}", status_code=303)


@router.post("/items-new")
async def item_new_submit(request: Request):
    return await _item_submit(request, None)


@router.post("/item/{item_id}/edit")
async def item_edit_submit(request: Request, item_id: int):
    return await _item_submit(request, item_id)


def _handling(request, me, form, item_id):
    """V-P3: pieces in a pack and critical item — on every item, also from ERP (ERP often lacks them)."""
    errors = []
    pack = _number(form.get("pack_qty"), Msg("Pieces in a pack"), errors)
    if pack is not None and pack <= 0:
        errors.append(Msg("Pieces in a pack: must be more than 0 (empty = the goods are not packed by more pieces)"))
    if not errors:
        _, err = do(request, me, "set_item_handling", form.get("step"), item_id=item_id, pack_qty=pack,
                    critical=form.get("critical") == "1")
        if err is None:
            return RedirectResponse(f"/web/item/{item_id}?done=handling_saved", status_code=303)
        errors.append(err)
    return item_view(request, me, item_id, 400, errors,
                     {"pack_qty": form.get("pack_qty") or "", "critical": form.get("critical") or ""})


@router.post("/item/{item_id}/handling")
async def item_handling_submit(request: Request, item_id: int):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(item_view, request, me, item_id, 400, [EXPIRED], form)
    return await run_in_threadpool(_handling, request, me, form, item_id)


# ------------------------------------------------------------------ locations

def _locations(c, f):
    p = {"w": f["warehouse"], "limit": LOC_MAX}
    where = ["l.warehouse_id = %(w)s", "l.kind <> 'tag'"]
    if f.get("zone"):
        where.append("z.code = %(z)s")
        p["z"] = f["zone"]
    if f.get("q"):
        where.append("l.code LIKE %(q)s ESCAPE '!'")             # start of the code
        p["q"] = scanned_code(f["q"]).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    if not f.get("all"):
        where.append("l.is_active = %(t)s")
        p["t"] = True
    return c.all(f"""
SELECT {TOP[c.dialect]} l.id, l.code, l.kind, l.is_active, z.code AS zone_code, z.name AS zone_name,
       (SELECT COUNT(*) FROM {S}.stock s WHERE s.qty > 0 AND (s.location_id = l.id OR s.location_id IN
          (SELECT t.id FROM {S}.location t WHERE t.parent_id = l.id AND t.kind = 'tag'))) AS stock_rows
  FROM {S}.location l LEFT JOIN {S}.zone z ON z.id = l.zone_id
 WHERE {' AND '.join(where)}
 ORDER BY l.code {LIMIT[c.dialect]}""", p)


@router.get("/locations")
def locations_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        wh = _int(q.get("warehouse"))
        wh = wh if any(w.id == wh for w in whs) else (whs[0].id if whs else None)
        f = dict(warehouse=wh, zone=_text(q.get("zone"), 10), q=_text(q.get("q"), 20),
                 all="1" if q.get("all") == "1" else None)
        rows = _locations(c, f) if wh is not None else []
        zones = c.all(f"SELECT code, name FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code", {"w": wh})
    return render(request, "locations.html", me=me, rows=rows, f=f, whs=whs, zones=zones, cut=len(rows) == LOC_MAX,
                  loc_kind=LOC_KIND, sheets=SHEETS, can_create=can(me, "create_locations"),
                  done=request.query_params.get("done") == "created" and Msg("The locations are created."))


def _loc_form(request, me, status=200, errors=None, form=None, preview=None, created=None):
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = {w.id for w in whs}
        zones = [z for z in c.all(f"SELECT warehouse_id, code, name FROM {S}.zone ORDER BY warehouse_id, code")
                 if z.warehouse_id in ids]
    form = form or {"mode": "template", "kind": "storage", "sections": "0", "shelves": "4"}
    return render(request, "locations_new.html", status, me=me, whs=whs, zones=zones, form=form, errors=errors or [],
                  kinds={k: LOC_KIND[k] for k in LOC_KINDS}, step=form.get("step") or str(uuid.uuid4()),
                  allowed=can(me, "create_locations"), preview=preview, created=created, max_bulk=MAX_BULK,
                  sheets=SHEETS)


def _loc_args(form, whs):
    errors = []
    wh = _int(form.get("warehouse")) or (whs[0].id if len(whs) == 1 else None)
    if not any(w.id == wh for w in whs):
        errors.append(Msg("Choose the warehouse."))
    kw = dict(warehouse_id=wh, zone_code=(form.get("zone") or "").strip(), kind=form.get("kind") or "storage")
    if form.get("mode") == "codes":
        codes = _codes_text(form.get("codes"), MAX_BULK)
        if not codes:
            errors.append(Msg("Enter the location codes, one per line."))
        kw["codes"] = codes
    else:
        racks = [x for x in (form.get("racks") or "").replace(",", " ").replace(";", " ").split() if x]
        if not racks:
            errors.append(Msg("Enter the rack names (e.g. A B C or 01 02 03)."))
        t = {"racks": racks[:101]}
        for key, label in (("sections", Msg("Sections")), ("shelves", Msg("Shelves"))):
            v = _int((form.get(key) or "").strip())
            if v is None:
                errors.append(Msg("{label}: enter a whole number.", label=label))
            t[key] = v
        if (form.get("pattern") or "").strip():
            t["pattern"] = form["pattern"].strip()
        kw["template"] = t
    return kw, errors


def _locations_submit(request, me, form):
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
    kw, errors = _loc_args(form, whs)
    if errors:
        return _loc_form(request, me, 400, errors, form)
    if form.get("action") == "preview":     # own step ID: the preview must not use up the step ID of creating
        result, err = do(request, me, "create_locations", str(uuid.uuid4()), preview=True, **kw)
        if err:
            return _loc_form(request, me, 400, [err], form)
        return _loc_form(request, me, 200, None, form, preview=result)
    result, err = do(request, me, "create_locations", form.get("step"), **kw)
    if err:
        return _loc_form(request, me, 409, [err], form)
    return _loc_form(request, me, 200, None, form, created=result)


@router.get("/locations-new")
def locations_new_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _loc_form(request, me)


@router.post("/locations-new")
async def locations_new_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_loc_form, request, me, 400, [EXPIRED], form)
    return await run_in_threadpool(_locations_submit, request, me, form)


CAPACITY = {"max_qty": Msg("Capacity: quantity"), "max_volume_l": Msg("Capacity: volume (l)"),
            "max_weight_kg": Msg("Capacity: weight (kg)")}


def _loc_edit(request, me, location_id, status=200, errors=None, form=None):
    """B3.6: change a place — code, zone (building), order on the walk, retired."""
    with request.app.state.db.connect() as c:
        loc = c.one(f"""
SELECT l.id, l.code, l.kind, l.warehouse_id, l.walk_seq, l.is_active, z.code AS zone_code, w.code AS warehouse_code,
       l.max_qty, l.max_volume_l, l.max_weight_kg
  FROM {S}.location l JOIN {S}.warehouse w ON w.id = l.warehouse_id LEFT JOIN {S}.zone z ON z.id = l.zone_id
 WHERE l.id = %(l)s AND l.kind <> 'tag'""", {"l": location_id})
        if loc is None or not own(me, loc.warehouse_id):
            return render(request, "notfound.html", 404, me=me, what=Msg("Location {id} does not exist.", id=location_id))
        zones = c.all(f"SELECT code, name FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code", {"w": loc.warehouse_id})
    form = form or {"code": loc.code, "zone": loc.zone_code or "", "walk_seq": "" if loc.walk_seq is None else str(loc.walk_seq),
                    "is_active": "1" if loc.is_active else "",
                    **{k: "" if getattr(loc, k) is None else format(Decimal(str(getattr(loc, k))).normalize(), "f")
                       for k in CAPACITY}}
    return render(request, "location_form.html", status, me=me, loc=loc, zones=zones, form=form, errors=errors or [],
                  step=str(uuid.uuid4()), allowed=can(me, "update_location"), loc_kind=LOC_KIND)


def _loc_edit_submit(request, me, location_id, form):
    walk = (form.get("walk_seq") or "").strip()
    walk_seq = _int(walk)
    if walk and walk_seq is None:
        return _loc_edit(request, me, location_id, 400, [Msg("The order on the walk: a whole number.")], form)
    zone = (form.get("zone") or "").strip()
    errors, cap = [], {}
    if any(k in form for k in CAPACITY):                     # B1 variant 4: only a shelf place has the fields
        cap = {k: _number(form.get(k), what, errors) for k, what in CAPACITY.items()}
        if errors:
            return _loc_edit(request, me, location_id, 400, errors, form)
    _, err = do(request, me, "update_location", form.get("step"), location_id=location_id,
                code=(form.get("code") or "").strip() or None, zone_code=zone or None, walk_seq=walk_seq,
                clear_walk_seq=not walk, is_active=form.get("is_active") == "1", set_capacity=bool(cap), **cap)
    if err:
        return _loc_edit(request, me, location_id, 409, [err], form)
    return RedirectResponse(f"/web/location/{location_id}?done=location_saved", status_code=303)


@router.get("/location/{location_id}/edit")
def location_edit_page(request: Request, location_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _loc_edit(request, me, location_id)


@router.post("/location/{location_id}/edit")
async def location_edit_submit(request: Request, location_id: int):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_loc_edit, request, me, location_id, 400, [EXPIRED], form)
    return await run_in_threadpool(_loc_edit_submit, request, me, location_id, form)


# ------------------------------------------------------------------ shortage reasons (P4.2)

def _short_reasons_page(request, me, status=200, errors=None, form=None):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name, is_active FROM {S}.short_reason ORDER BY is_active DESC, name")
    return render(request, "short_reasons.html", status, me=me, rows=rows, errors=errors or [], form=form or {},
                  step=str(uuid.uuid4()), can_edit=can(me, "upsert_short_reason"),
                  saved=request.query_params.get("done") == "saved")


@router.get("/short-reasons")
def short_reasons_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _short_reasons_page(request, me)


def _short_reason_save(request, me, form):
    _, err = do(request, me, "upsert_short_reason", form.get("step"), code=form.get("code") or "",
                name=form.get("name") or "", is_active=form.get("is_active") == "1")
    if err is None:
        return RedirectResponse("/web/short-reasons?done=saved", status_code=303)
    return _short_reasons_page(request, me, 400, [err], form)


@router.post("/short-reasons")
async def short_reasons_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_short_reasons_page, request, me, 400, [EXPIRED], form)
    return await run_in_threadpool(_short_reason_save, request, me, form)


def _issue_reasons_page(request, me, status=200, errors=None, form=None):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name, project_required FROM {S}.issue_reason ORDER BY name")
    return render(request, "issue_reasons.html", status, me=me, rows=rows, errors=errors or [], form=form or {},
                  step=str(uuid.uuid4()), can_edit=can(me, "upsert_issue_reason"),
                  saved=request.query_params.get("done") == "saved")


@router.get("/issue-reasons")
def issue_reasons_page(request: Request):
    """Reasons of an issue without a document: without one the scanner cannot issue anything (Dielňa 21.12.)."""
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _issue_reasons_page(request, me)


def _issue_reason_save(request, me, form):
    _, err = do(request, me, "upsert_issue_reason", form.get("step"), code=form.get("code") or "",
                name=form.get("name") or "", project_required=form.get("project_required") == "1")
    if err is None:
        return RedirectResponse("/web/issue-reasons?done=saved", status_code=303)
    return _issue_reasons_page(request, me, 400, [err], form)


@router.post("/issue-reasons")
async def issue_reasons_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_issue_reasons_page, request, me, 400, [EXPIRED], form)
    return await run_in_threadpool(_issue_reason_save, request, me, form)


# ------------------------------------------------------------------ labels

SERIES_SHOWN = 10
_KEPT_PDF = re.compile(r"[0-9a-f]{32}/[\w.-]{1,80}\.(pdf|ods)")


def _series(c, me):
    """The last prints of new tag numbers: every number is given out once (tag_code_seq) and written here. One print is
    one row (AI review v19 S10) even when another print at the same moment split its numbers into more runs."""
    p = {"limit": SERIES_SHOWN}
    mine = wh_where(me, "t.warehouse_id", None, p)
    return c.all(f"""
SELECT {TOP[c.dialect]} b.id, w.code AS warehouse, b.first_no, b.last_no, b.pieces, b.runs, t.printed_at, u.display_name
  FROM (SELECT COALESCE(batch_id, id) AS id, MIN(first_no) AS first_no, MAX(last_no) AS last_no,
               SUM(last_no - first_no + 1) AS pieces, COUNT(*) AS runs
          FROM {S}.tag_print GROUP BY COALESCE(batch_id, id)) b
  JOIN {S}.tag_print t ON t.id = b.id
  JOIN {S}.warehouse w ON w.id = t.warehouse_id
  LEFT JOIN {S}.app_user u ON u.id = t.printed_by
 {'WHERE ' + mine if mine else ''}
 ORDER BY b.id DESC {LIMIT[c.dialect]}""", p)


def _batch_codes(c, batch):
    """(warehouse, codes) of one print of new tags — all its runs in order of the numbers, or None."""
    runs = c.all(f"SELECT first_no, last_no, warehouse_id FROM {S}.tag_print WHERE id = %(b)s OR batch_id = %(b)s "
                 "ORDER BY first_no", {"b": batch})
    if not runs:
        return None
    return runs[0].warehouse_id, [tag_code(n) for r in runs for n in range(r.first_no, r.last_no + 1)]


def _wh_sheet(c, whs, wh):
    """Z94: the sheet the warehouse prints on (setting label_sheet) — of the chosen warehouse, otherwise the first."""
    wh = wh if any(w.id == wh for w in whs) else (whs[0].id if whs else None)
    s = setting(c, wh, "label_sheet") if wh is not None else None
    return s if s in SHEETS else "a4_3x8"


def _labels_form(request, me, status=200, errors=None, form=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        series = _series(c, me)
        sheet = _wh_sheet(c, whs, _int((form or {}).get("warehouse")))
        if form is None and _int(q.get("series")):       # "Print again" of a series: its known codes
            b = _batch_codes(c, _int(q.get("series")))
            if b is not None and own(me, b[0]):
                form = {"kind": "tags", "sheet": _wh_sheet(c, whs, b[0]), "codes": "\n".join(b[1][:MAX_LABELS])}
    new_ok = can(me, "print_tags")
    form = form or {"kind": "tags", "sheet": sheet}
    form.setdefault("count", "24")
    done = q.get("pdf") if _KEPT_PDF.fullmatch(q.get("pdf") or "") else None
    return render(request, "labels.html", status, me=me, whs=whs, form=form, errors=errors or [], kinds=LABEL_KINDS,
                  sheets=SHEETS, step=form.get("step") or str(uuid.uuid4()), max_labels=MAX_LABELS,
                  can_new=new_ok, series=series, tz=zone_of(whs, None), done=done, done_n=_int(q.get("n")),
                  tag_code=tag_code)


def _tags_given(db, me, step):
    """The numbers a new-tags form already gave out (the same form sent again — e.g. Back in the browser), or None."""
    try:
        step_id = uuid.UUID(step)
    except (TypeError, ValueError):
        return None
    with db.connect() as c:
        r = c.one(f"SELECT command, result FROM {S}.client_command WHERE step_scope = %(d)s "
                  "AND client_step_id = %(s)s AND final = %(t)s", {"d": me.who.device_id, "s": step_id, "t": True})
    if r is None or r.command != "print_tags":
        return None
    result = json.loads(r.result) if isinstance(r.result, str) else r.result
    return (result or {}).get("codes") or None


@router.get("/labels")
def labels_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _labels_form(request, me)


def _labels_pdf(request, me, form):
    """(PDF or ODS, None) or (None, errors). fmt=ods: a spreadsheet for OpenOffice, one label per page of the roll —
    a roll printer prints it 1:1, while a PDF from a browser gets a fixed paper of the driver (Dielňa 21.12.2026)."""
    kind = form.get("kind")
    sheet = SHEETS.get(form.get("sheet")) or SHEETS["a4_3x8"]
    ods = form.get("fmt") == "ods"
    if ods and (sheet[2], sheet[3]) != (1, 1):
        return None, [Msg("The file for OpenOffice is only for a roll (one label per page) — choose a roll.")]
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        wh = _int(form.get("warehouse")) or (whs[0].id if len(whs) == 1 else None)
        try:
            if kind == "new_tags":
                n = _int((form.get("count") or "").strip())
                if n is None or not 1 <= n <= MAX_LABELS:
                    return None, [Msg("The number of new tags is 1 to {n}.", n=MAX_LABELS)]
                if not any(w.id == wh for w in whs):
                    return None, [Msg("Choose the warehouse.")]
                given = _tags_given(request.app.state.db, me, form.get("step"))
                if given and _step_token(me, form.get("step")) is None:
                    form.pop("step", None)
                    return None, [Msg("This form already gave out the numbers {first} – {last} ({n} pcs). New numbers: "
                                      "press Print new tags again now. The same sheet once more: Print again at the "
                                      "series below.", first=given[0], last=given[-1], n=len(given))]
                if given:       # V14: the same step sent again later (lost answer, Back) — its batch, never new numbers
                    form["count"] = str(len(given))
                    items = LB.tag_labels(c, given)
                else:
                    result, err = do(request, me, "print_tags", form.get("step"), warehouse_id=wh, count=n)
                    if err:
                        return None, [err]
                    items = LB.tag_labels(c, result["codes"])
            elif kind == "locations":
                if not any(w.id == wh for w in whs):
                    return None, [Msg("Choose the warehouse.")]
                codes = _codes_text(form.get("codes"))
                prefix = _text(form.get("prefix"), 20)
                items = LB.location_labels(c, wh, codes or None, prefix)
            elif kind in ("tags", "items"):
                codes = _codes_text(form.get("codes"))
                if len(codes) > MAX_LABELS:
                    return None, [Msg("At most {n} labels at once.", n=MAX_LABELS)]
                if kind == "tags":
                    mine = scope(me)
                    if mine is not None and codes:          # B3.4: no label of a tag of another warehouse
                        p = {}
                        if c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE kind = 'tag' AND code IN "
                                    f"({in_list('c', codes, p)}) AND warehouse_id NOT IN "
                                    f"({in_list('w', sorted(mine), p)})", p):
                            return None, [Msg("You do not work in this warehouse.")]
                    items = LB.tag_labels(c, codes)
                else:
                    ids = [i for i in (_int(x) for x in form.get("item_id", [])) if i is not None]
                    if codes:
                        p = {}
                        found, more = {}, []
                        for r in c.all(f"SELECT id, sku FROM {S}.item WHERE UPPER(sku) IN ({in_list('s', codes, p)}) "
                                       "ORDER BY id", p):
                            if r.sku.upper() in found and r.sku.upper() not in more:
                                more.append(r.sku.upper())
                            found.setdefault(r.sku.upper(), r.id)
                        missing = [x for x in codes if x not in found]
                        if missing:
                            return None, [Msg("No items with these SKUs: {codes}", codes=", ".join(missing[:20]))]
                        if more:        # AI review v19 S9: one SKU of two owners — never guess whose label it is
                            return None, [Msg("These SKUs belong to items of more owners: {codes} — tick the right "
                                              "item in Items and print its label from there.",
                                              codes=", ".join(more[:20]))]
                        ids += [found[x] for x in codes]
                    items = LB.item_labels(c, ids)
            else:
                return None, [Msg("Choose what to print.")]
        except DomainError as e:
            return None, [say(e)]
    try:
        if ods:
            return render_ods(items, page=sheet[1], margin=sheet[4], border=form.get("border") == "1"), None
        pdf = render_pdf(items, cols=sheet[2], rows=sheet[3], page=sheet[1], margin=sheet[4],
                         border=form.get("border") == "1")
    except ValueError as e:
        return None, [say(e)]
    return pdf, None


@router.post("/labels")
async def labels_submit(request: Request):
    me, form = await posted(request, multi=("item_id", "codes"))
    if me is None:
        return to_login(request)
    form["codes"] = "\n".join(form.get("codes", []))     # ticked locations and the field with codes
    if not csrf_ok(request, form):
        return await run_in_threadpool(_labels_form, request, me, 400, [EXPIRED], form)
    pdf, errors = await run_in_threadpool(_labels_pdf, request, me, form)
    if errors:
        return await run_in_threadpool(_labels_form, request, me, 400, errors, form)
    kind = form.get("kind") if form.get("kind") in LABEL_KINDS else "labels"
    # The browser's "Save" of a PDF that came from a POST fetches the address again with GET and would store the form
    # page — so the PDF is kept for a while and shown from its own address, which saves as the PDF.
    ext = "ods" if form.get("fmt") == "ods" else "pdf"
    token = await run_in_threadpool(_keep_pdf, pdf, ext,
                                    _step_token(me, form.get("step")) if kind == "new_tags" else None)
    name = f"stitky-{kind.replace('_', '-')}-{datetime.now():%Y%m%d-%H%M}.{ext}"
    if kind == "new_tags":      # back to a fresh form (a new step): the next press gives out further numbers
        return RedirectResponse(f"/web/labels?pdf={token}/{name}&n={_int(form.get('count'))}", status_code=303)
    return RedirectResponse(f"/web/labels/pdf/{token}/{name}", status_code=303)


PDF_DIR = os.path.join(tempfile.gettempdir(), "stowmesh-labels")
PDF_KEEP_S = 24 * 3600


def _step_token(me, step):
    """The file of new tags is named after the form's step (AI review v19 V14): the same form sent twice at once gives
    out its numbers once and both answers show that one file — never two sheets of one series."""
    try:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"stowmesh-labels:{me.who.device_id}:{uuid.UUID(step)}").hex
    except (TypeError, ValueError):
        return None


def _pdf_dir():
    """The folder of kept label files: only the server's own user may read it (0700) — the temp folder is shared."""
    os.makedirs(PDF_DIR, mode=0o700, exist_ok=True)
    if os.name == "posix":
        st = os.lstat(PDF_DIR)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"{PDF_DIR} is not a folder of this user")
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(PDF_DIR, 0o700)


def _keep_pdf(pdf, ext="pdf", token=None):
    _pdf_dir()
    old = time.time() - PDF_KEEP_S
    for f in os.listdir(PDF_DIR):
        p = os.path.join(PDF_DIR, f)
        try:
            if os.path.getmtime(p) < old:
                os.remove(p)
        except OSError:
            pass
    token = token or uuid.uuid4().hex
    path = os.path.join(PDF_DIR, f"{token}.{ext}")
    if os.path.exists(path):       # the same step already kept its file (the same numbers)
        return token
    tmp = f"{path}.{uuid.uuid4().hex}.part"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as fh:
        fh.write(pdf)
    try:
        os.replace(tmp, path)      # a reader never gets half a file of the other answer
    except OSError:                # Windows: the other answer of the same step is putting the same file there now
        os.remove(tmp)
        if not os.path.exists(path):
            raise
    return token


@router.get("/labels/pdf/{token}/{name}")
def labels_pdf_file(request: Request, token: str, name: str):
    if current_user(request) is None:
        return to_login(request)
    ext = name.rsplit(".", 1)[-1]
    p = os.path.join(PDF_DIR, f"{token}.{ext}")
    if not re.fullmatch(r"[0-9a-f]{32}", token) or not re.fullmatch(r"[\w.-]{1,80}\.(pdf|ods)", name) \
            or not os.path.isfile(p):
        return RedirectResponse("/web/labels", status_code=303)
    with open(p, "rb") as fh:
        data = fh.read()
    if ext == "ods":            # a download: OpenOffice opens it and prints with the page size of the roll
        return Response(data, media_type="application/vnd.oasis.opendocument.spreadsheet", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, max-age=86400"})
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "private, max-age=86400"})
