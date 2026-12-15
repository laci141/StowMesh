"""Z77: prehľady pre kanceláriu (GET /v1/reports/...): stav skladu s hodnotou, pod minimom (treba doobjednať),
výdaje a ich náklady podľa projektu, kategórie, dôvodu alebo artikla, a história nálepky.

Hodnota zásoby = množstvo × súčasná nákupná cena artikla; náklady výdajov = množstvo × cena uložená pri výdaji (Z74),
takže sa neskoršou zmenou ceny nemenia. Sumy idú za menu zvlášť; výdaj bez ceny sa iba spočíta.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, scanned_code
from .auth import staff
from .errors import ApiError
from .reads import LIMIT, MAX_LIMIT, TOP, row_out

router = APIRouter(prefix="/v1/reports", tags=["prehľady"], dependencies=[Depends(staff)])

ZERO = Decimal("0.000")


def _stock_sql(warehouse_id):
    """Zásoba artikla v sklade (alebo spolu vo všetkých) — aj artikle bez zásoby (pre „pod minimom“)."""
    wh = "AND st.warehouse_id = %(w)s" if warehouse_id is not None else ""
    return f"""
SELECT i.id AS item_id, i.sku, i.name, i.uom, i.category, i.min_qty, i.purchase_price, i.currency, i.is_active,
       COALESCE(SUM(st.on_hand), 0) AS on_hand, COALESCE(SUM(st.available), 0) AS available,
       COALESCE(SUM(st.held), 0) AS held, COALESCE(SUM(st.allocated), 0) AS allocated
  FROM {S}.item i LEFT JOIN {S}.item_stock st ON st.item_id = i.id {wh}"""


@router.get("/stock", summary="Stav skladu po artikloch: na sklade, voľné, blokované, minimum a hodnota")
def stock(request: Request, warehouse_id: int | None = None, category: str | None = None,
          below_min: bool = Query(False, description="Iba artikle s minimom, ktorých voľná zásoba je pod ním"),
          with_zero: bool = Query(False, description="Aj artikle bez zásoby"),
          after_id: int | None = None, limit: int = Query(MAX_LIMIT, ge=1, le=MAX_LIMIT)):
    p, where, having = {"limit": limit}, ["i.is_active = %(t)s"], []
    p["t"] = True
    if warehouse_id is not None:
        p["w"] = warehouse_id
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
SELECT {TOP[c.dialect]} * FROM ({_stock_sql(warehouse_id)}
 WHERE {' AND '.join(where)}
 GROUP BY i.id, i.sku, i.name, i.uom, i.category, i.min_qty, i.purchase_price, i.currency, i.is_active
 {('HAVING ' + ' AND '.join(having)) if having else ''}) x
 ORDER BY x.item_id {LIMIT[c.dialect]}""", p)
    out, totals = [], {}
    for r in rows:
        value = (r.on_hand * r.purchase_price).quantize(Decimal("0.01")) if r.purchase_price is not None else None
        if value is not None:
            totals[r.currency] = totals.get(r.currency, Decimal("0.00")) + value
        missing = max(r.min_qty - r.available, ZERO) if r.min_qty is not None else None
        out.append({**row_out(r), "value": None if value is None else str(value),
                    "to_order": None if missing is None else str(missing)})
    return {"rows": out, "value_totals": {k: str(v) for k, v in sorted(totals.items())},
            "next_after_id": rows[-1].item_id if len(rows) == limit else None}


GROUPS = {
    "project": ("COALESCE(p.code, '')", "COALESCE(MAX(p.name), '')"),
    "category": ("COALESCE(i.category, '')", "COALESCE(MAX(i.category), '')"),
    "reason": ("m.reason_code", "MAX(r.name)"),
    "item": ("i.sku", "MAX(i.name)"),
}


@router.get("/issues", summary="Výdaje za obdobie podľa projektu, kategórie, dôvodu alebo artikla: množstvo a náklady")
def issues(request: Request, group_by: Literal["project", "category", "reason", "item"] = "project",
           since: date | None = None, until: date | None = Query(None, description="Vrátane tohto dňa"),
           warehouse_id: int | None = None, project: str | None = None):
    key, label = GROUPS[group_by]
    p, where = {}, ["m.kind = 'issue'"]
    if since is not None:
        where.append("m.occurred_at >= %(since)s")
        p["since"] = datetime(since.year, since.month, since.day)
    if until is not None:
        where.append("m.occurred_at < %(until)s")
        p["until"] = datetime(until.year, until.month, until.day) + timedelta(days=1)
    if warehouse_id is not None:
        where.append("m.warehouse_id = %(w)s")
        p["w"] = warehouse_id
    if project is not None:
        where.append("p.code = %(pc)s")
        p["pc"] = scanned_code(project)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {key} AS grp, {label} AS name, m.currency, COUNT(*) AS movements, COUNT(DISTINCT m.issue_id) AS issues,
       SUM(m.qty) AS qty, SUM(m.qty * m.unit_price) AS cost,
       SUM(CASE WHEN m.unit_price IS NULL THEN 1 ELSE 0 END) AS without_price
  FROM {S}.stock_movement m
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.stock_issue si ON si.id = m.issue_id
  LEFT JOIN {S}.project p ON p.id = si.project_id
  LEFT JOIN {S}.issue_reason r ON r.code = m.reason_code
 WHERE {' AND '.join(where)}
 GROUP BY {key}, m.currency
 ORDER BY {key}, m.currency""", p)
    groups = {}
    for r in rows:
        g = groups.setdefault(r.grp, {"key": r.grp or None, "name": r.name or None, "issues": 0, "movements": 0,
                                      "without_price": 0, "cost": {}})
        g["issues"] += r.issues
        g["movements"] += r.movements
        g["without_price"] += r.without_price
        if r.currency is not None:
            g["cost"][r.currency] = str(Decimal(r.cost).quantize(Decimal("0.01")))
    return {"group_by": group_by, "rows": list(groups.values())}


@router.get("/tag", summary="Nálepka podľa kódu: čo na nej je, kde je, odkiaľ kód pochádza a jej pohyby")
def tag(request: Request, code: str = Query(..., min_length=1), limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    with request.app.state.db.connect() as c:
        t = c.one(f"""
SELECT l.id AS location_id, l.code, l.warehouse_id, l.parent_id, pl.code AS parent_code, l.tag_item_id AS item_id,
       i.sku, i.name, ti.source AS imported_from, ti.imported_at
  FROM {S}.location l LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  LEFT JOIN {S}.item i ON i.id = l.tag_item_id LEFT JOIN {S}.tag_import ti ON ti.code = l.code
 WHERE l.kind = 'tag' AND l.code = %(c)s""", {"c": scanned_code(code)})
        if t is None:
            raise ApiError(404, "not_found", f"Nálepka {scanned_code(code)} nie je v systéme")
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
