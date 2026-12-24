"""The queue of new goods (Z86): what waits for processing, photos and searching similar items (for MCP too)."""
import re
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core import S, barcode_candidates, in_list, raw_scan
from ..items import code_key
from .auth import Principal, staff, user
from .errors import ApiError
from .warehouse_scope import check_row, list_filter
from .reads import LIMIT, MAX_LIMIT, TOP, out as out_value, row_out

router = APIRouter(prefix="/v1/new-goods", tags=["new goods"], dependencies=[Depends(staff)])

SELECT = f"""
SELECT g.id AS new_goods_id, g.warehouse_id, g.status, g.barcode, g.tag_code, g.qty, g.location_id,
       l.code AS location_code, g.note, g.created_at, uc.display_name AS created_by_name, g.item_id, i.sku, i.name AS item_name,
       g.receipt_id, o.erp_doc_no AS receipt_no, g.resolved_at, ur.display_name AS resolved_by_name, g.resolve_note
  FROM {S}.new_goods g
  JOIN {S}.app_user uc ON uc.id = g.created_by
  LEFT JOIN {S}.location l ON l.id = g.location_id
  LEFT JOIN {S}.item i ON i.id = g.item_id
  LEFT JOIN {S}.inbound_order o ON o.id = g.receipt_id
  LEFT JOIN {S}.app_user ur ON ur.id = g.resolved_by"""


def rows_out(c, rows):
    """Rows with photos (order, size) and the number of further waiting rows with the same code."""
    if not rows:
        return []
    p = {}
    ids = in_list("g", [r.new_goods_id for r in rows], p)
    photos = {}
    for r in c.all(f"SELECT new_goods_id, seq, content_type, size_bytes FROM {S}.new_goods_photo "
                   f"WHERE new_goods_id IN ({ids}) ORDER BY new_goods_id, seq", p):
        photos.setdefault(r.new_goods_id, []).append({"seq": r.seq, "content_type": r.content_type,
                                                      "size_bytes": r.size_bytes})
    same = {}
    codes = sorted({r.barcode for r in rows if r.barcode and r.status == "waiting"})
    if codes:
        q = {}
        for r in c.all(f"SELECT warehouse_id, barcode, COUNT(*) AS n FROM {S}.new_goods WHERE status = 'waiting' "
                       f"AND barcode IN ({in_list('b', codes, q)}) GROUP BY warehouse_id, barcode", q):
            same[(r.warehouse_id, r.barcode)] = r.n
    lines = _open_lines(c, {(r.warehouse_id, r.item_id) for r in rows if r.item_id and r.status == "waiting"})
    return [{**row_out(r), "photos": photos.get(r.new_goods_id, []),
             "same_barcode_waiting": max(same.get((r.warehouse_id, r.barcode), 1) - 1, 0)
             if r.barcode and r.status == "waiting" else 0,
             "receipt_lines": _candidates(lines.get((r.warehouse_id, r.item_id), []), r.receipt_id)
             if r.item_id and r.status == "waiting" else []} for r in rows]


def _open_lines(c, keys):
    """Goods not on a receipt (Z90): lines of receipts (not returns) that still take goods, by (warehouse, item)."""
    out = {}
    if not keys:
        return out
    p = {}
    items = in_list("i", sorted({i for _, i in keys}), p)
    for r in c.all(f"""
SELECT l.id AS inbound_line_id, l.line_no, l.item_id, l.qty_expected, l.qty_received, o.id AS order_id, o.warehouse_id,
       o.erp_doc_no, o.supplier_ref, o.expected_at, o.status AS order_status
  FROM {S}.inbound_line l JOIN {S}.inbound_order o ON o.id = l.order_id
 WHERE l.item_id IN ({items}) AND o.kind IN ('purchase', 'transfer_in') AND o.status IN ('expected', 'receiving', 'received')
   AND l.status IN ('open', 'partial', 'complete')
 ORDER BY o.id, l.line_no""", p):
        if (r.warehouse_id, r.item_id) in keys:
            # #2 A17: how much the line still takes — pairing refuses more (receipt_line_full); None = no expected count
            rest = max(r.qty_expected - r.qty_received, 0) if r.qty_expected > 0 else None
            out.setdefault((r.warehouse_id, r.item_id), []).append({**row_out(r), "remaining": out_value(rest)})
    return out


def _candidates(lines, came_with):
    """The receipt the goods came with first, then the lines still missing goods, the oldest receipt first."""
    return sorted(lines, key=lambda x: (x["order_id"] != came_with,
                                        Decimal(x["qty_received"]) >= Decimal(x["qty_expected"]), x["order_id"]))


@router.get("", summary="The queue of new goods: waiting (by default), processed or rejected rows")
def new_goods(request: Request, status: Literal["waiting", "done", "rejected", "all"] = "waiting",
              warehouse_id: int | None = None, barcode: str | None = None,
              limit: int = Query(200, ge=1, le=MAX_LIMIT), who: Principal = Depends(user)):
    p, where = {"limit": limit}, []
    if status != "all":
        where.append("g.status = %(st)s")
        p["st"] = status
    wh, scope = list_filter(request, who, warehouse_id, "g.warehouse_id", "w")
    if wh:
        where.append(wh[len(" AND "):])
        p.update(scope)
    if barcode is not None:
        where.append("g.barcode = %(b)s")
        p["b"] = raw_scan(barcode)
    order = "g.id" if status == "waiting" else "g.id DESC"       # waiting ones from the oldest
    with request.app.state.db.connect() as c:
        rows = c.all(SELECT.replace("SELECT", f"SELECT {TOP[c.dialect]}", 1)
                     + (f" WHERE {' AND '.join(where)}" if where else "") + f" ORDER BY {order} {LIMIT[c.dialect]}", p)
        return {"rows": rows_out(c, rows)}


SIMILAR_MAX = 20
_WORD = re.compile(r"\w{2,}", re.UNICODE)


@router.get("/similar", summary="Items similar to a text from a photo: words in the SKU or name, barcode, further codes")
def similar(request: Request, q: str = Query(..., min_length=1, max_length=200), who: Principal = Depends(user)):
    """For recognizing new goods (MCP, web): an item whose SKU or name contains all words of the text,
    or whose barcode, SKU or further code (order number, OE…) equals one of the words."""
    words = [w.lower() for w in _WORD.findall(q)][:8]
    if not words:
        return {"rows": []}
    p = {"limit": SIMILAR_MAX}
    like = " AND ".join(f"(LOWER(i.sku) LIKE %(w{n})s ESCAPE '!' OR LOWER(i.name) LIKE %(w{n})s ESCAPE '!')"
                        for n in range(len(words)))
    for n, w in enumerate(words):
        p[f"w{n}"] = "%" + w.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    exact = [t for t in q.replace(",", " ").split() if len(t) >= 3][:8]
    bcs = in_list("bc", sorted({b for t in exact for b in barcode_candidates(t)}) or [""], p)
    keys = in_list("k", sorted({code_key(t) for t in exact}) or [""], p)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} i.id AS item_id, i.sku, i.name, i.uom, i.category, i.is_active,
       (SELECT MIN(b.barcode) FROM {S}.item_barcode b WHERE b.item_id = i.id) AS barcode,
       (SELECT COUNT(*) FROM {S}.item_image m WHERE m.item_id = i.id) AS images
  FROM {S}.item i
 WHERE ({like})
    OR i.id IN (SELECT b.item_id FROM {S}.item_barcode b WHERE b.barcode IN ({bcs}))
    OR i.id IN (SELECT k.item_id FROM {S}.item_code k WHERE k.code IN ({keys}))
    OR UPPER(i.sku) IN ({keys})
 ORDER BY i.is_active DESC, i.sku {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/{new_goods_id}", summary="A row of the queue of new goods with photos")
def new_goods_one(new_goods_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        rows = c.all(SELECT + " WHERE g.id = %(g)s", {"g": new_goods_id})
        if not rows:
            raise ApiError(404, "not_found", "New goods {id} do not exist", id=new_goods_id)
        check_row(request, who, rows[0].warehouse_id, "New goods {id} do not exist", id=new_goods_id)
        return rows_out(c, rows)[0]


@router.get("/{new_goods_id}/photos/{seq}", summary="A photo of new goods (an image; ETag = sha256)",
            response_class=Response)
def photo(new_goods_id: int, seq: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT content_type, data, sha256 FROM {S}.new_goods_photo WHERE new_goods_id = %(g)s "
                  "AND seq = %(q)s", {"g": new_goods_id, "q": seq})
        check_row(request, who, c.scalar(f"SELECT warehouse_id FROM {S}.new_goods WHERE id = %(g)s", {"g": new_goods_id}),
                  "New goods {id} do not exist", id=new_goods_id)
    if r is None:
        raise ApiError(404, "not_found", "New goods {id} have no photo {seq}", id=new_goods_id, seq=seq)
    etag = f'"{r.sha256.strip()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(content=bytes(r.data), media_type=r.content_type,
                    headers={"ETag": etag, "Cache-Control": "private, max-age=86400"})
