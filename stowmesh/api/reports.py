"""Z77: overviews for the office (GET /v1/reports/...): warehouse stock, below minimum (to reorder), issues by
project, category, reason or item, and the history of a tag. Z85: the warehouse keeps no prices — overviews are in quantities.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, scanned_code
from .auth import staff
from .errors import ApiError
from .warehouse_scope import check_row, list_filter
from .reads import LIMIT, MAX_LIMIT, TOP, row_out

router = APIRouter(prefix="/v1/reports", tags=["overviews"], dependencies=[Depends(staff)])

ZERO = Decimal("0.000")


def _stock_sql(wh):
    """Stock of an item in a warehouse (or together in all; wh = the condition of list_filter) — items without stock
    too (for "below minimum")."""
    return f"""
SELECT i.id AS item_id, i.sku, i.name, i.uom, i.category, i.min_qty, i.is_active,
       COALESCE(SUM(st.on_hand), 0) AS on_hand, COALESCE(SUM(st.available), 0) AS available,
       COALESCE(SUM(st.held), 0) AS held, COALESCE(SUM(st.allocated), 0) AS allocated
  FROM {S}.item i LEFT JOIN {S}.item_stock st ON st.item_id = i.id {wh}"""


@router.get("/stock", summary="Warehouse stock by item: in stock, free, held and minimum")
def stock(request: Request, warehouse_id: int | None = None, category: str | None = None,
          below_min: bool = Query(False, description="Only items with a minimum whose free stock is below it"),
          with_zero: bool = Query(False, description="Items without stock too"),
          after_id: int | None = None, limit: int = Query(MAX_LIMIT, ge=1, le=MAX_LIMIT)):
    wh, scope = list_filter(request, request.state.who, warehouse_id, "st.warehouse_id", "w")
    p, where, having = {"limit": limit, **scope}, ["i.is_active = %(t)s"], []
    p["t"] = True
    if category is not None:
        where.append("i.category = %(cat)s")
        p["cat"] = category.strip()
    if after_id is not None:
        where.append("i.id > %(after)s")
        p["after"] = after_id
    if below_min:
        where.append("i.min_qty IS NOT NULL")
        having.append("COALESCE(SUM(st.available), 0) < i.min_qty")
    elif not with_zero:
        having.append("COALESCE(SUM(st.on_hand), 0) > 0")
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} * FROM ({_stock_sql(wh)}
 WHERE {' AND '.join(where)}
 GROUP BY i.id, i.sku, i.name, i.uom, i.category, i.min_qty, i.is_active
 {('HAVING ' + ' AND '.join(having)) if having else ''}) x
 ORDER BY x.item_id {LIMIT[c.dialect]}""", p)
    out = []
    for r in rows:
        missing = max(r.min_qty - r.available, ZERO) if r.min_qty is not None else None
        out.append({**row_out(r), "to_order": None if missing is None else str(missing)})
    return {"rows": out, "next_after_id": rows[-1].item_id if len(rows) == limit else None}


GROUPS = {
    "project": ("COALESCE(p.code, '')", "COALESCE(MAX(p.name), '')"),
    "category": ("COALESCE(i.category, '')", "COALESCE(MAX(i.category), '')"),
    "reason": ("m.reason_code", "MAX(r.name)"),
    "item": ("i.sku", "MAX(i.name)"),
}


@router.get("/issues", summary="Issues over a period by project, category, reason or item: counts and quantity")
def issues(request: Request, group_by: Literal["project", "category", "reason", "item"] = "project",
           since: date | None = None, until: date | None = Query(None, description="Including this day"),
           warehouse_id: int | None = None, project: str | None = None):
    key, label = GROUPS[group_by]
    p, where = {}, ["m.kind = 'issue'"]
    if since is not None:
        where.append("m.occurred_at >= %(since)s")
        p["since"] = datetime(since.year, since.month, since.day)
    if until is not None:
        where.append("m.occurred_at < %(until)s")
        p["until"] = datetime(until.year, until.month, until.day) + timedelta(days=1)
    wh, scope = list_filter(request, request.state.who, warehouse_id, "m.warehouse_id", "w")
    if wh:
        where.append(wh[len(" AND "):])
        p.update(scope)
    if project is not None:
        where.append("p.code = %(pc)s")
        p["pc"] = scanned_code(project)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {key} AS grp, {label} AS name, COUNT(*) AS movements, COUNT(DISTINCT m.issue_id) AS issues,
       SUM(m.qty) AS qty
  FROM {S}.stock_movement m
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.stock_issue si ON si.id = m.issue_id
  LEFT JOIN {S}.project p ON p.id = si.project_id
  LEFT JOIN {S}.issue_reason r ON r.code = m.reason_code
 WHERE {' AND '.join(where)}
 GROUP BY {key}
 ORDER BY {key}""", p)
    # quantity only by item — different units of measure are not added up
    return {"group_by": group_by, "rows": [{"key": r.grp or None, "name": r.name or None, "issues": r.issues,
                                            "movements": r.movements,
                                            **({"qty": str(Decimal(r.qty))} if group_by == "item" else {})}
                                           for r in rows]}


@router.get("/tag", summary="A tag by code: what is on it, where it is, where the code comes from and its movements")
def tag(request: Request, code: str = Query(..., min_length=1), limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    with request.app.state.db.connect() as c:
        t = c.one(f"""
SELECT l.id AS location_id, l.code, l.warehouse_id, l.parent_id, pl.code AS parent_code, l.tag_item_id AS item_id,
       i.sku, i.name, ti.source AS imported_from, ti.imported_at
  FROM {S}.location l LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  LEFT JOIN {S}.item i ON i.id = l.tag_item_id LEFT JOIN {S}.tag_import ti ON ti.code = l.code
 WHERE l.kind = 'tag' AND l.code = %(c)s""", {"c": scanned_code(code)})
        if t is None:
            raise ApiError(404, "not_found", "Tag {code} is not in the system", code=scanned_code(code))
        check_row(request, request.state.who, t.warehouse_id, "Tag {code} is not in the system", code=scanned_code(code))
        stock = c.all(f"""
SELECT st.item_id, st.lot_id, lt.received_at, st.qty, st.hold_code FROM {S}.stock st
  JOIN {S}.lot lt ON lt.id = st.lot_id WHERE st.location_id = %(l)s AND st.qty > 0 ORDER BY st.id""",
                      {"l": t.location_id})
        moves = c.all(f"""
SELECT {TOP[c.dialect]} m.id AS movement_id, m.occurred_at, m.kind, m.qty, m.reason_code, m.issue_id,
       lf.code AS from_location_code, lt.code AS to_location_code
  FROM {S}.stock_movement m
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id
  LEFT JOIN {S}.location lt ON lt.id = m.to_location_id
 WHERE m.from_location_id = %(l)s OR m.to_location_id = %(l)s
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", {"l": t.location_id, "limit": limit})
    return {**row_out(t), "stock": [row_out(r) for r in stock], "movements": [row_out(r) for r in moves]}
