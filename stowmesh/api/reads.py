"""Reading the state over HTTP (GET /v1/...): stock and items.

Every logged-in user may read (a session or a service account), a device token alone is not enough.
Lists are paged by id (after_id + limit): the answer carries next_after_id while there are more rows.
Quantities go as text ("5.000"), so that precision is not lost; times in ISO 8601.
"""
import re
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core import (S, barcode_candidates, foreign_tag_shape, gtin_valid, in_list, normalize_code, raw_scan,
                    scanned_code)
from ..items import code_key
from ..db import MS, MY, PG
from .auth import Principal, staff, user
from .errors import ApiError
from .warehouse_scope import list_filter, mine

MAX_LIMIT = 1000
TOP = {PG: "", "mssql": "TOP (%(limit)s)", MY: ""}
LIMIT = {PG: "LIMIT %(limit)s", "mssql": "", MY: "LIMIT %(limit)s"}


def out(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def row_out(r):
    return {k: out(v) for k, v in r.items()}


def page(c, select, from_where, params, *, order, last, limit):
    """A page of the list `SELECT {select} {from_where} ORDER BY {order}`; from_where has the condition {order} > after_id.
    Returns rows and next_after_id (the value of the column `last` of the last row, if the page is full)."""
    rows = c.all(f"SELECT {TOP[c.dialect]} {select} {from_where} ORDER BY {order} {LIMIT[c.dialect]}",
                 {**params, "limit": limit})
    return rows, (rows[-1][last] if len(rows) == limit else None)


router = APIRouter(prefix="/v1", tags=["reading"], dependencies=[Depends(staff)])

STOCK_SELECT = """s.id AS stock_id, s.warehouse_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id,
       lt.fifo_date, lt.best_before, lt.received_at,
       CASE WHEN lt.receipt_part_id IS NOT NULL AND lt.erp_confirmed_at IS NULL THEN 1 ELSE 0 END AS erp_pending,
       s.location_id, l.code AS location_code, l.kind AS location_kind,
       COALESCE(p.id, l.id) AS place_id, COALESCE(p.code, l.code) AS place_code,
       s.parcel_id, s.hold_code, s.qty, s.allocated_qty, s.updated_at"""


@router.get("/stock", summary="Stock by rows (item, location, tag, lot, parcel)")
def stock(request: Request, who: Principal = Depends(user),
          warehouse_id: int | None = None, item_id: int | None = None,
          sku: str | None = Query(None, description="Item code (all owners)"),
          barcode: str | None = Query(None, description="Barcode of the item"),
          location_id: int | None = Query(None, description="Location including the tags in it"),
          location_code: str | None = Query(None, description="Location code including the tags in it"),
          tag_code: str | None = Query(None, description="Tag code (TG…)"),
          lot_id: int | None = None, parcel_id: int | None = None,
          held: bool | None = Query(None, description="true = only held, false = only not held"),
          include_empty: bool = Query(False, description="Empty rows too (qty = 0)"),
          after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    where, p = ["s.id > %(after)s"], {"after": after_id}
    if not include_empty:
        where.append("s.qty > 0")             # a literal, not a parameter: enables the filtered index stock_item
    wh, scope = list_filter(request, who, warehouse_id, "s.warehouse_id")
    if wh:
        where.append(wh[len(" AND "):])
        p.update(scope)
    for col, name, val in (("s.item_id", "item", item_id),
                           ("i.sku", "sku", sku), ("s.lot_id", "lot", lot_id), ("s.parcel_id", "parcel", parcel_id)):
        if val is not None:
            where.append(f"{col} = %({name})s")
            p[name] = val
    if barcode is not None:
        where.append(f"s.item_id IN (SELECT item_id FROM {S}.item_barcode WHERE barcode IN "
                     f"({in_list('bc', barcode_candidates(barcode), p)}))")
    if location_id is not None:
        where.append(f"s.location_id IN (SELECT id FROM {S}.location WHERE id = %(loc)s OR parent_id = %(loc)s)")
        p["loc"] = location_id
    if location_code is not None:
        where.append(f"s.location_id IN (SELECT x.id FROM {S}.location x WHERE x.code = %(lc)s UNION ALL "
                     f"SELECT x.id FROM {S}.location x JOIN {S}.location px ON px.id = x.parent_id "
                     "WHERE px.code = %(lc)s)")
        p["lc"] = scanned_code(location_code)
    if tag_code is not None:
        where.append("l.kind = 'tag' AND l.code = %(tag)s")
        p["tag"] = scanned_code(tag_code)
    if held is not None:
        where.append("s.hold_code IS NOT NULL" if held else "s.hold_code IS NULL")
    sql = f"""FROM {S}.stock s
  JOIN {S}.item i ON i.id = s.item_id
  JOIN {S}.lot lt ON lt.id = s.lot_id
  LEFT JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location p ON p.id = l.parent_id
 WHERE {' AND '.join(where)}"""
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, STOCK_SELECT, sql, p, order="s.id", last="stock_id", limit=limit)
    result = []
    for r in rows:
        free = (r.location_id is not None and r.hold_code is None and not r.erp_pending)
        result.append({**row_out(r), "erp_pending": bool(r.erp_pending),
                       "available": out(r.qty - r.allocated_qty if free else Decimal("0.000"))})
    return {"rows": result, "next_after_id": nxt}


@router.get("/items", summary="An item by code or barcode (exact match)")
def items(request: Request, code: str = Query(..., min_length=1), who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        rows = find_items(c, code)
    return {"rows": [row_out(r) for r in rows]}


def find_items(c, code):
    """Items of a scanned code: the SKU as scanned or in upper case (review v19 S4: the same rule as new goods, also on a
    database comparing case) or a barcode (exact match, a GTIN also without leading zeros)."""
    p = {"c": raw_scan(code), "u": normalize_code(raw_scan(code))}
    bcs = in_list("bc", barcode_candidates(code), p)
    head = f"""
SELECT i.id AS item_id, i.owner_id, i.sku, i.name, i.uom, i.tag_tracked, i.is_active
  FROM {S}.item i"""
    rows = c.all(f"""{head}
 WHERE i.sku IN (%(c)s, %(u)s) OR i.id IN (SELECT item_id FROM {S}.item_barcode WHERE barcode IN ({bcs}))
 ORDER BY i.id""", p)
    # A28: an SKU saved in mixed case (Skrutka-M8), scanned or typed another way; SQL Server found it above
    return rows or (c.all(f"{head} WHERE UPPER(i.sku) = %(u)s ORDER BY i.id", p) if c.dialect != MS else [])


SEARCH_MAX = 50


@router.get("/items/search", summary="Searching an item by any code: SKU, barcode, code in the ERP, "
                                     "further codes (catalogue, PLU, OE, TecDoc…)")
def items_search(request: Request, code: str = Query(..., min_length=1, max_length=100),
                 who: Principal = Depends(user)):
    """P3.3 (the Info screen on the scanner, web): unlike /v1/items (a scan in work steps) it also returns more items —
    one OE code has more makers. matched_kind = what it was found by (sku, barcode, erp, or the code kind)."""
    raw = raw_scan(code)
    p = {"c": raw, "e": normalize_code(raw), "k": code_key(code)}
    bcs = in_list("bc", barcode_candidates(code), p)
    with request.app.state.db.connect() as c:
        hits = c.all(f"""
SELECT h.item_id, h.matched_kind FROM (
  SELECT i.id AS item_id, 'sku' AS matched_kind, 0 AS pri FROM {S}.item i WHERE i.sku = %(c)s
  UNION ALL SELECT b.item_id, 'barcode', 1 FROM {S}.item_barcode b WHERE b.barcode IN ({bcs})
  UNION ALL SELECT r.item_id, 'erp', 2 FROM {S}.erp_item_ref r WHERE r.erp_code = %(e)s
  UNION ALL SELECT k.item_id, k.kind, 3 FROM {S}.item_code k WHERE k.code = %(k)s
) h ORDER BY h.pri, h.matched_kind, h.item_id""", p)
        best = {}
        for h in hits:
            best.setdefault(h.item_id, h.matched_kind)
        ids = list(best)[:SEARCH_MAX]
        rows = []
        if ids:
            q = {}
            rows = c.all(f"SELECT id AS item_id, owner_id, sku, name, uom, is_active FROM {S}.item "
                         f"WHERE id IN ({in_list('i', ids, q)})", q)
    order = {i: n for n, i in enumerate(ids)}
    return {"rows": [{**row_out(r), "matched_kind": best[r.item_id]}
                     for r in sorted(rows, key=lambda r: order[r.item_id])]}


TYPO = {"O": "0", "0": "O", "I": "1", "1": "I"}     # characters a person confuses when typing a code
MAX_TYPO = 8                                        # at most 2^8 shapes of one code


def typo_variants(code):
    """Other shapes of a typed code with the confusion O/0 and I/1 (not the original shape)."""
    spots = [i for i, ch in enumerate(code) if ch in TYPO]
    if not spots or len(spots) > MAX_TYPO:
        return []
    out = []
    for mask in range(1, 1 << len(spots)):
        s = list(code)
        for bit, i in enumerate(spots):
            if mask >> bit & 1:
                s[i] = TYPO[s[i]]
        out.append("".join(s))
    return out


@router.get("/locations", summary="A location or tag by code (exact match, the scanner after a scan of a place)")
def locations(request: Request, code: str = Query(..., min_length=1), warehouse_id: int | None = None,
              typed: bool = Query(False, description="The code was typed by hand (information only; the server tries "
                                                      "the confusion O/0 and I/1 with every code)"),
              who: Principal = Depends(user)):
    """A tag without stock that was issued, or an unknown code of an issued tag from the original system also returns
    `issued` (Z82: what and how much was issued, when and to whom) — the scanner offers a return (tag_return).
    Without an exact match it finds the only code with the confusion O/0 or I/1 (corrected_from) — with a scan too, because
    a code in the original system may have been typed by a person (the tag 5922CFL0 is in Dochádzka as 5922CFLO)."""
    from ..tagreturn import issued_tag
    asked = scanned_code(code)
    wh, p = list_filter(request, who, warehouse_id, "l.warehouse_id")
    p["c"] = asked
    with request.app.state.db.connect() as c:
        rows, found, corrected = find_locations(c, asked, p, wh, fuzzy=not exact_goods_code(c, code))
        issued = issued_tag(c, found) if not rows or (len(rows) == 1 and rows[0].kind == "tag") else None
    return {"rows": [row_out(r) for r in rows], "code": found, "corrected_from": corrected,
            "issued": row_out(issued) if issued is not None else None}


def exact_goods_code(c, code):
    """Review v19 V4: the code is goods exactly as scanned — a valid EAN/UPC/GTIN (also inside GS1 AI 01) or an SKU or
    barcode of an item. Such a code is never "corrected" to a similar tag or place."""
    return any(gtin_valid(x) for x in barcode_candidates(code)) or bool(find_items(c, code))


def label_shape(c, code, wh=None):
    """#2 A2: the code has the shape of a label — an own tag (TG + 10 digits) or a foreign label of the warehouse wh
    (Z93; wh=None = of any warehouse). Old labels of one batch differ in one character (6C21K8B0 next to 6C21K8BO), so such a code
    is never corrected to another one."""
    return bool(re.fullmatch(r"TG[0-9]{10}", code)) or foreign_tag_shape(c, code, wh)


def find_locations(c, asked, p, wh="", fuzzy=None):
    """Locations and tags of the code asked (p["c"]), else of the only code with the confusion O/0 or I/1 — only when
    the code is not goods exactly (exact_goods_code; fuzzy=False skips it, None = decide here).
    Returns (rows, the code found, the code asked if corrected)."""
    sql = f"""
SELECT l.id AS location_id, l.warehouse_id, l.code, l.kind, l.parent_id, p.code AS parent_code, l.tag_item_id,
       l.walk_seq, l.is_active, ti.sku AS tag_sku, ti.name AS tag_item_name, ti.uom AS tag_uom
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item ti ON ti.id = l.tag_item_id
 WHERE l.code = %(c)s {wh}
 ORDER BY l.warehouse_id, l.id"""
    rows = c.all(sql, p)
    # #2 A2: a code taken over (tag_import) or of the shape of a label is a label as it is — never read as another code
    if not rows and not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_issued WHERE code = %(c)s", p) and not c.scalar(
            f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", p) and not label_shape(c, asked, p.get("wh")) and (
            fuzzy if fuzzy is not None else not exact_goods_code(c, asked)):
        alts = typo_variants(asked)
        if alts:
            q = {}
            lst = in_list("a", alts, q)
            hits = set(c.column(f"SELECT code FROM {S}.location WHERE code IN ({lst}) UNION "
                                f"SELECT code FROM {S}.tag_issued WHERE code IN ({lst})", q))
            if len(hits) == 1:
                found = hits.pop()
                return c.all(sql, {**p, "c": found}), found, asked
    return rows, asked, None


@router.get("/zones", summary="Zones of warehouses with the number of locations and the last created location (Z80)")
def zones(request: Request, warehouse_id: int | None = None, who: Principal = Depends(user)):
    wh, p = list_filter(request, who, warehouse_id, "z.warehouse_id")
    wh = wh.replace(" AND ", "WHERE ", 1)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT z.id AS zone_id, z.warehouse_id, w.code AS warehouse_code, z.code, z.name,
       (SELECT COUNT(*) FROM {S}.location l WHERE l.zone_id = z.id) AS locations,
       (SELECT l.code FROM {S}.location l WHERE l.id =
           (SELECT MAX(x.id) FROM {S}.location x WHERE x.zone_id = z.id)) AS last_code
  FROM {S}.zone z JOIN {S}.warehouse w ON w.id = z.warehouse_id {wh}
 ORDER BY z.warehouse_id, z.code""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/items/{item_id}", summary="Item detail: codes, barcodes, names in other languages, list of photos")
def item_detail(item_id: int, request: Request, who: Principal = Depends(user)):
    """V-K6: a tap on the goods name on the scanner — photos (to swipe), the English name, EAN, code."""
    p = {"i": item_id}
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT id AS item_id, owner_id, sku, name, uom, is_active, pack_qty, critical FROM {S}.item "
                   "WHERE id = %(i)s", p)
        if it is None:
            raise ApiError(404, "not_found", "Item {id} does not exist", id=item_id)
        barcodes = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode", p)
        erp_codes = c.column(f"SELECT DISTINCT erp_code FROM {S}.erp_item_ref WHERE item_id = %(i)s ORDER BY erp_code", p)
        names = {r.lang: r.name for r in c.all(f"SELECT lang, name FROM {S}.item_text WHERE item_id = %(i)s "
                                                "ORDER BY lang", p)}
        codes = c.all(f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s ORDER BY kind, code", p)
        images = c.all(f"SELECT seq, content_type, size_bytes, sha256 FROM {S}.item_image WHERE item_id = %(i)s "
                       "ORDER BY seq", p)
    return {**row_out(it), "barcodes": barcodes, "erp_codes": erp_codes, "names": names,
            "codes": [{"kind": r.kind, "code": r.code} for r in codes], "images": [row_out(r) for r in images]}


@router.get("/items/{item_id}/images/{seq}", summary="A photo of an item (an image; ETag = sha256)",
            response_class=Response)
def item_image(item_id: int, seq: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT content_type, data, sha256 FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s",
                  {"i": item_id, "q": seq})
    if r is None:
        raise ApiError(404, "not_found", "Item {id} has no photo {seq}", id=item_id, seq=seq)
    etag = f'"{r.sha256.strip()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(content=bytes(r.data), media_type=r.content_type,
                    headers={"ETag": etag, "Cache-Control": "private, max-age=86400"})


@router.get("/items/{item_id}/stock", summary="Summary of the stock of an item by warehouse (in stock, free, held …)")
def item_stock(item_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT id AS item_id, owner_id, sku, name, uom, tag_tracked, is_active FROM {S}.item "
                   "WHERE id = %(i)s", {"i": item_id})
        if it is None:
            raise ApiError(404, "not_found", "Item {id} does not exist", id=item_id)
        barcodes = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode",
                            {"i": item_id})
        sums = c.all(f"""
SELECT warehouse_id, on_hand, allocated, available, erp_pending, held, oldest_hold, in_parcels
  FROM {S}.item_stock WHERE item_id = %(i)s ORDER BY warehouse_id""", {"i": item_id})
    zero = Decimal("0.000")
    whs = mine(request, who)
    return {**row_out(it), "barcodes": barcodes,
            "warehouses": [row_out({k: (zero if v is None and k != "oldest_hold" else v) for k, v in r.items()})
                           for r in sums if whs is None or r.warehouse_id in whs]}
