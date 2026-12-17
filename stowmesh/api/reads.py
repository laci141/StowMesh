"""Čítanie stavu cez HTTP (GET /v1/...): zásoba a artikle.

Čítať smie každý prihlásený používateľ (relácia alebo služobný účet), token zariadenia sám nestačí.
Zoznamy sa stránkujú podľa id (after_id + limit): odpoveď nesie next_after_id, kým sú ďalšie riadky.
Množstvá idú ako text ("5.000"), aby sa nestratila presnosť; časy v ISO 8601.
"""
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core import S, barcode_candidates, in_list, normalize_code, raw_scan, scanned_code
from ..items import code_key
from ..db import MY, PG
from .auth import Principal, staff, user
from .errors import ApiError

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
    """Stránka zoznamu `SELECT {select} {from_where} ORDER BY {order}`; podmienku {order} > after_id má from_where.
    Vráti riadky a next_after_id (hodnota stĺpca `last` posledného riadku, ak je stránka plná)."""
    rows = c.all(f"SELECT {TOP[c.dialect]} {select} {from_where} ORDER BY {order} {LIMIT[c.dialect]}",
                 {**params, "limit": limit})
    return rows, (rows[-1][last] if len(rows) == limit else None)


router = APIRouter(prefix="/v1", tags=["čítanie"], dependencies=[Depends(staff)])

STOCK_SELECT = """s.id AS stock_id, s.warehouse_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id,
       lt.fifo_date, lt.best_before, lt.received_at,
       CASE WHEN lt.receipt_part_id IS NOT NULL AND lt.erp_confirmed_at IS NULL THEN 1 ELSE 0 END AS erp_pending,
       s.location_id, l.code AS location_code, l.kind AS location_kind,
       COALESCE(p.id, l.id) AS place_id, COALESCE(p.code, l.code) AS place_code,
       s.parcel_id, s.hold_code, s.qty, s.allocated_qty, s.updated_at"""


@router.get("/stock", summary="Zásoba po riadkoch (artikel, lokácia, nálepka, dávka, balík)")
def stock(request: Request, who: Principal = Depends(user),
          warehouse_id: int | None = None, item_id: int | None = None,
          sku: str | None = Query(None, description="Kód artikla (všetci vlastníci)"),
          barcode: str | None = Query(None, description="Čiarový kód artikla"),
          location_id: int | None = Query(None, description="Lokácia vrátane nálepiek v nej"),
          location_code: str | None = Query(None, description="Kód lokácie vrátane nálepiek v nej"),
          tag_code: str | None = Query(None, description="Kód nálepky (TG…)"),
          lot_id: int | None = None, parcel_id: int | None = None,
          held: bool | None = Query(None, description="true = iba blokované, false = iba neblokované"),
          include_empty: bool = Query(False, description="Aj prázdne riadky (qty = 0)"),
          after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    where, p = ["s.id > %(after)s"], {"after": after_id}
    if not include_empty:
        where.append("s.qty > 0")             # literál, nie parameter: zapne filtrovaný index stock_item
    for col, name, val in (("s.warehouse_id", "wh", warehouse_id), ("s.item_id", "item", item_id),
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


@router.get("/items", summary="Artikel podľa kódu alebo čiarového kódu (presná zhoda)")
def items(request: Request, code: str = Query(..., min_length=1), who: Principal = Depends(user)):
    p = {"c": raw_scan(code)}
    bcs = in_list("bc", barcode_candidates(code), p)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT i.id AS item_id, i.owner_id, i.sku, i.name, i.uom, i.tag_tracked, i.is_active
  FROM {S}.item i
 WHERE i.sku = %(c)s OR i.id IN (SELECT item_id FROM {S}.item_barcode WHERE barcode IN ({bcs}))
 ORDER BY i.id""", p)
    return {"rows": [row_out(r) for r in rows]}


SEARCH_MAX = 50


@router.get("/items/search", summary="Hľadanie artikla podľa ktoréhokoľvek kódu: SKU, čiarový kód, kód v ERP, "
                                     "ďalšie kódy (katalóg, PLU, OE, TecDoc…)")
def items_search(request: Request, code: str = Query(..., min_length=1, max_length=100),
                 who: Principal = Depends(user)):
    """P3.3 (obrazovka Info na čítačke, web): na rozdiel od /v1/items (sken v krokoch práce) vráti aj viac artiklov —
    jeden OE kód má viac výrobcov. matched_kind = podľa čoho sa našiel (sku, barcode, erp, alebo druh kódu)."""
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


TYPO = {"O": "0", "0": "O", "I": "1", "1": "I"}     # znaky, ktoré si človek pri písaní kódu zamení
MAX_TYPO = 8                                        # najviac 2^8 tvarov jedného kódu


def typo_variants(code):
    """Iné tvary ručne napísaného kódu so zámenou O/0 a I/1 (pôvodný tvar nie)."""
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


@router.get("/locations", summary="Lokácia alebo nálepka podľa kódu (presná zhoda, čítačka po skene miesta)")
def locations(request: Request, code: str = Query(..., min_length=1), warehouse_id: int | None = None,
              typed: bool = Query(False, description="Kód napísaný ručne (iba informácia; zámenu O/0 a I/1 "
                                                      "server skúša pri každom kóde)"),
              who: Principal = Depends(user)):
    """Nálepka bez zásoby, ktorá bola vydaná, alebo neznámy kód vydanej nálepky z pôvodného systému vráti aj
    `issued` (Z82: čo a koľko bolo vydané, kedy a komu) — čítačka ponúkne vrátenie (tag_return).
    Bez presnej zhody nájde jediný kód so zámenou O/0 alebo I/1 (corrected_from) — aj pri skene, lebo
    kód v pôvodnom systéme mohol napísať človek ručne (nálepka 5922CFL0 je v Dochádzke ako 5922CFLO)."""
    from ..tagreturn import issued_tag
    asked = scanned_code(code)
    p, wh = {"c": asked}, ""
    if warehouse_id is not None:
        wh, p["wh"] = "AND l.warehouse_id = %(wh)s", warehouse_id
    sql = f"""
SELECT l.id AS location_id, l.warehouse_id, l.code, l.kind, l.parent_id, p.code AS parent_code, l.tag_item_id,
       l.walk_seq, l.is_active, ti.sku AS tag_sku, ti.name AS tag_item_name, ti.uom AS tag_uom
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item ti ON ti.id = l.tag_item_id
 WHERE l.code = %(c)s {wh}
 ORDER BY l.warehouse_id, l.id"""
    found, corrected = asked, None
    with request.app.state.db.connect() as c:
        rows = c.all(sql, p)
        if not rows and not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_issued WHERE code = %(c)s", p):
            alts = typo_variants(asked)
            if alts:
                q = {}
                lst = in_list("a", alts, q)
                hits = set(c.column(f"SELECT code FROM {S}.location WHERE code IN ({lst}) UNION "
                                    f"SELECT code FROM {S}.tag_issued WHERE code IN ({lst})", q))
                if len(hits) == 1:
                    found, corrected = hits.pop(), asked
                    rows = c.all(sql, {**p, "c": found})
        issued = issued_tag(c, found) if not rows or (len(rows) == 1 and rows[0].kind == "tag") else None
    return {"rows": [row_out(r) for r in rows], "code": found, "corrected_from": corrected,
            "issued": row_out(issued) if issued is not None else None}


@router.get("/zones", summary="Zóny skladov s počtom lokácií a poslednou založenou lokáciou (Z80)")
def zones(request: Request, warehouse_id: int | None = None, who: Principal = Depends(user)):
    p, wh = {}, ""
    if warehouse_id is not None:
        wh, p["wh"] = "WHERE z.warehouse_id = %(wh)s", warehouse_id
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT z.id AS zone_id, z.warehouse_id, w.code AS warehouse_code, z.code, z.name,
       (SELECT COUNT(*) FROM {S}.location l WHERE l.zone_id = z.id) AS locations,
       (SELECT l.code FROM {S}.location l WHERE l.id =
           (SELECT MAX(x.id) FROM {S}.location x WHERE x.zone_id = z.id)) AS last_code
  FROM {S}.zone z JOIN {S}.warehouse w ON w.id = z.warehouse_id {wh}
 ORDER BY z.warehouse_id, z.code""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/items/{item_id}", summary="Detail artikla: kódy, čiarové kódy, názvy v iných jazykoch, zoznam fotiek")
def item_detail(item_id: int, request: Request, who: Principal = Depends(user)):
    """design/17 V-K6: ťuk na názov tovaru na čítačke — fotky (posúvať), anglický názov, EAN, kód."""
    p = {"i": item_id}
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT id AS item_id, owner_id, sku, name, uom, is_active, pack_qty, critical FROM {S}.item "
                   "WHERE id = %(i)s", p)
        if it is None:
            raise ApiError(404, "not_found", f"Artikel {item_id} neexistuje")
        barcodes = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode", p)
        erp_codes = c.column(f"SELECT DISTINCT erp_code FROM {S}.erp_item_ref WHERE item_id = %(i)s ORDER BY erp_code", p)
        names = {r.lang: r.name for r in c.all(f"SELECT lang, name FROM {S}.item_text WHERE item_id = %(i)s "
                                                "ORDER BY lang", p)}
        codes = c.all(f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s ORDER BY kind, code", p)
        images = c.all(f"SELECT seq, content_type, size_bytes, sha256 FROM {S}.item_image WHERE item_id = %(i)s "
                       "ORDER BY seq", p)
    return {**row_out(it), "barcodes": barcodes, "erp_codes": erp_codes, "names": names,
            "codes": [{"kind": r.kind, "code": r.code} for r in codes], "images": [row_out(r) for r in images]}


@router.get("/items/{item_id}/images/{seq}", summary="Fotka artikla (obrázok; ETag = sha256)",
            response_class=Response)
def item_image(item_id: int, seq: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT content_type, data, sha256 FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s",
                  {"i": item_id, "q": seq})
    if r is None:
        raise ApiError(404, "not_found", f"Artikel {item_id} nemá fotku {seq}")
    etag = f'"{r.sha256.strip()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(content=bytes(r.data), media_type=r.content_type,
                    headers={"ETag": etag, "Cache-Control": "private, max-age=86400"})


@router.get("/items/{item_id}/stock", summary="Súhrn zásoby artikla po skladoch (na sklade, voľné, blokované …)")
def item_stock(item_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT id AS item_id, owner_id, sku, name, uom, tag_tracked, is_active FROM {S}.item "
                   "WHERE id = %(i)s", {"i": item_id})
        if it is None:
            raise ApiError(404, "not_found", f"Artikel {item_id} neexistuje")
        barcodes = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode",
                            {"i": item_id})
        sums = c.all(f"""
SELECT warehouse_id, on_hand, allocated, available, erp_pending, held, oldest_hold, in_parcels
  FROM {S}.item_stock WHERE item_id = %(i)s ORDER BY warehouse_id""", {"i": item_id})
    zero = Decimal("0.000")
    return {**row_out(it), "barcodes": barcodes,
            "warehouses": [row_out({k: (zero if v is None and k != "oldest_hold" else v) for k, v in r.items()})
                           for r in sums]}
