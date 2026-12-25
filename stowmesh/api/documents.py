"""Reading documents over HTTP: receipts (lines, receipt parts), orders (lines, progress, parcels), parcels.

Rules as in reads.py: every logged-in user reads, lists are paged by id, quantities as text.
An ERP adapter token sees only receipts and orders of its ERP system; not shipments and parcels.
"""
import json

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, receipt_location_id, scanned_code
from ..i18n import Msg
from ..parcel_checks import checks_of
from .auth import Principal, erp_scope, staff, user
from .errors import ApiError
from .warehouse_scope import check_row, filter_value
from .reads import MAX_LIMIT, page, row_out
from .codes import task_codes
from .work import _customers

router = APIRouter(prefix="/v1", tags=["reading"])


def _filters(p, **conds):
    """WHERE parts for the given filters; a list of values = IN (…)."""
    where = []
    for col, val in conds.items():
        if val is None or val == []:
            continue
        col = col.replace("__", ".")
        if isinstance(val, list):
            names = []
            for k, v in enumerate(val):
                names.append(f"%({col.replace('.', '_')}{k})s")
                p[f"{col.replace('.', '_')}{k}"] = v
            where.append(f"{col} IN ({', '.join(names)})")
        else:
            where.append(f"{col} = %({col.replace('.', '_')})s")
            p[col.replace(".", "_")] = val
    return where


def _not_found(what, doc_id):
    return ApiError(404, "not_found", "{what} {id} does not exist", what=what, id=doc_id)


def _visible(request, who, head, what, doc_id):
    """An adapter does not see a document of another ERP system — as if it did not exist (K12); a person a document of
    a warehouse they do not work in (B3.4)."""
    if head is None or who.erp_system_id not in (None, head.erp_system_id):
        raise _not_found(what, doc_id)
    check_row(request, who, head.warehouse_id, "{what} {id} does not exist", what=what, id=doc_id)


# ------------------------------------------------------------------ receipts

INBOUND = """o.id AS order_id, o.warehouse_id, o.erp_system_id, o.erp_doc_id, o.erp_doc_no, o.erp_version, o.kind,
       o.supplier_ref, o.expected_at, o.hold_on_receipt, o.origin, o.orig_doc_no, o.status, o.cancel_reason,
       o.created_at"""
INBOUND_SUMS = """COALESCE(t.line_count, 0) AS line_count, COALESCE(t.qty_expected, 0) AS qty_expected,
       COALESCE(t.qty_received, 0) AS qty_received"""
INBOUND_JOIN = f"""LEFT JOIN (SELECT order_id, COUNT(*) AS line_count, SUM(qty_expected) AS qty_expected,
                          SUM(qty_received) AS qty_received
                     FROM {S}.inbound_line WHERE status <> 'cancelled' GROUP BY order_id) t ON t.order_id = o.id"""


@router.get("/inbound-orders", summary="Receipts (filters: warehouse, state, ERP document number)")
def inbound_orders(request: Request, who: Principal = Depends(user),
                   warehouse_id: int | None = None, erp_system_id: int | None = None,
                   erp_doc_no: str | None = None, status: list[str] = Query([], description="One or more states"),
                   kind: list[str] = Query([], description="purchase, customer_return, transfer_in"),
                   after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id}
    where = ["o.id > %(after)s"] + _filters(p, o__warehouse_id=filter_value(request, who, warehouse_id),
                                            o__erp_system_id=erp_scope(who, erp_system_id),
                                            o__erp_doc_no=erp_doc_no, o__status=status, o__kind=kind)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, f"{INBOUND}, {INBOUND_SUMS}",
                         f"FROM {S}.inbound_order o {INBOUND_JOIN} WHERE {' AND '.join(where)}", p,
                         order="o.id", last="order_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


PLACES_NAMED = 3  # receiving places and quarantines of the warehouse the receipt names


@router.get("/inbound-orders/{order_id}", summary="A receipt with lines, receipt parts and the warehouse's ramps and "
                                                   "quarantines")
def inbound_order(order_id: int, request: Request, who: Principal = Depends(user)):
    p = {"o": order_id}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {INBOUND}, {INBOUND_SUMS} FROM {S}.inbound_order o {INBOUND_JOIN} WHERE o.id = %(o)s", p)
        _visible(request, who, head, Msg("Receipt"), order_id)
        lines = c.all(f"""
SELECT l.id AS line_id, l.line_no, l.erp_line_id, l.erp_item_code, l.item_id, i.sku, i.name AS item_name, i.uom,
       l.qty_expected, l.qty_received, l.status, l.error_text, l.cancel_reason, l.return_reason, l.return_condition
  FROM {S}.inbound_line l LEFT JOIN {S}.item i ON i.id = l.item_id
 WHERE l.order_id = %(o)s ORDER BY l.line_no""", p)
        parts = c.all(f"""
SELECT rp.id AS part_id, rp.part_no, rp.send_no, rp.status, rp.cancel_reason, rp.created_at, rp.queued_at, rp.confirmed_at,
       COALESCE(q.qty, 0) AS qty_received
  FROM {S}.receipt_part rp
  LEFT JOIN (SELECT m.receipt_part_id, SUM(CASE WHEN m.kind = 'receipt' THEN m.qty ELSE -m.qty END) AS qty
               FROM {S}.stock_movement m JOIN {S}.receipt_part x ON x.id = m.receipt_part_id
              WHERE x.order_id = %(o)s AND m.kind IN ('receipt', 'unreceive')
              GROUP BY m.receipt_part_id) q ON q.receipt_part_id = rp.id
 WHERE rp.order_id = %(o)s ORDER BY rp.part_no""", p)
        # the scanner names them in its prompts: "scan the ramp, e.g. …", "take the damaged piece to the quarantine …"
        places = c.all(f"SELECT kind, code FROM {S}.location WHERE warehouse_id = %(w)s AND kind IN ('receiving', "
                       f"'quarantine') AND is_active = %(a)s ORDER BY kind, code", {"w": head.warehouse_id, "a": True})
        rl = receipt_location_id(c, head.warehouse_id)     # Z92: received there without a scanned place
        rl_code = c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": rl}) if rl else None
        codes = task_codes(c, {r.item_id for r in lines}, codes=[r.code for r in places] + [rl_code])   # B2
    named = {k: [r.code for r in places if r.kind == k][:PLACES_NAMED] for k in ("receiving", "quarantine")}
    return {**row_out(head), "lines": [row_out(r) for r in lines], "parts": [row_out(r) for r in parts],
            "receiving_places": named["receiving"], "quarantine_places": named["quarantine"],
            "receipt_location": {"location_id": rl, "code": rl_code} if rl else None, "codes": codes}


@router.get("/return-reasons", summary="Reasons of goods returned by customers")
def return_reasons(request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name FROM {S}.return_reason ORDER BY code")
    return {"rows": [row_out(r) for r in rows]}


@router.get("/short-reasons", summary="Shortage reasons the scanner offers with \"Not found\" (P4.2)")
def short_reasons(request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name FROM {S}.short_reason WHERE is_active = %(a)s ORDER BY name", {"a": True})
    return {"rows": [row_out(r) for r in rows]}


# ------------------------------------------------------------------ orders

OUTBOUND = """o.id AS order_id, o.warehouse_id, o.erp_system_id, o.erp_doc_id, o.erp_doc_no, o.erp_version, o.kind,
       o.customer_ref, o.carrier_code, o.priority, o.due_at, o.wave_id, o.shipment_id, o.status, o.cancel_reason,
       o.picker_id, o.priority_set_by, o.priority_set_at,
       o.created_at, o.updated_at,
       COALESCE(pr.line_count, 0) AS line_count, COALESCE(pr.qty_ordered, 0) AS qty_ordered,
       COALESCE(pr.qty_allocated, 0) AS qty_allocated, COALESCE(pr.qty_picked, 0) AS qty_picked,
       COALESCE(pr.qty_short, 0) AS qty_short, COALESCE(pr.fill_pct, 0) AS fill_pct"""
OUTBOUND_FROM = f"FROM {S}.outbound_order o LEFT JOIN {S}.outbound_order_progress pr ON pr.order_id = o.id"


@router.get("/outbound-orders", summary="Orders with progress (filters: warehouse, state, wave, ERP document number)")
def outbound_orders(request: Request, who: Principal = Depends(user),
                    warehouse_id: int | None = None, erp_system_id: int | None = None, wave_id: int | None = None,
                    erp_doc_no: str | None = None, status: list[str] = Query([], description="One or more states"),
                    after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id}
    where = ["o.id > %(after)s"] + _filters(p, o__warehouse_id=filter_value(request, who, warehouse_id),
                                            o__erp_system_id=erp_scope(who, erp_system_id),
                                            o__wave_id=wave_id, o__erp_doc_no=erp_doc_no, o__status=status)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, OUTBOUND, f"{OUTBOUND_FROM} WHERE {' AND '.join(where)}", p,
                         order="o.id", last="order_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


@router.get("/outbound-orders/{order_id}", summary="An order with lines, allocations and parcels")
def outbound_order(order_id: int, request: Request, who: Principal = Depends(user)):
    p = {"o": order_id}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {OUTBOUND}, o.ship_to, o.attrs, o.note {OUTBOUND_FROM} WHERE o.id = %(o)s", p)
        _visible(request, who, head, Msg("Order"), order_id)
        lines = c.all(f"""
SELECT l.id AS line_id, l.line_no, l.erp_line_id, l.erp_item_code, l.item_id, i.sku, i.name AS item_name,
       i.uom, l.qty_ordered, l.qty_allocated, l.qty_picked, l.qty_short, l.status, l.error_text, l.cancel_reason,
       l.note, l.short_reason, r.name AS short_reason_name
  FROM {S}.outbound_line l LEFT JOIN {S}.item i ON i.id = l.item_id
  LEFT JOIN {S}.short_reason r ON r.code = l.short_reason
 WHERE l.order_id = %(o)s ORDER BY l.line_no""", p)
        allocs = c.all(f"""
SELECT a.id AS allocation_id, a.outbound_line_id AS line_id, a.stock_id, a.item_id, s.location_id,
       loc.code AS location_code, a.qty, a.picked_qty, a.short_qty, a.status, a.task_id
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  LEFT JOIN {S}.location loc ON loc.id = s.location_id
 WHERE a.order_id = %(o)s AND a.status = 'open' ORDER BY a.id""", p)
        parcels = c.all(f"""
SELECT ps.parcel_id, ps.sscc, ps.status, ps.units, ps.weight_kg, pc.parcel_type_code, pc.tracking_no, ps.shipment_id,
       (SELECT COUNT(DISTINCT s2.item_id) FROM {S}.stock s2
         WHERE s2.parcel_id = ps.parcel_id AND s2.qty > 0) AS item_count
  FROM {S}.parcel_summary ps JOIN {S}.parcel pc ON pc.id = ps.parcel_id
 WHERE ps.outbound_order_id = %(o)s
    OR ps.parcel_id IN (SELECT parcel_id FROM {S}.stock WHERE outbound_order_id = %(o)s)
 ORDER BY ps.parcel_id""", p)
        checks = checks_of(c, [r.parcel_id for r in parcels])            # V-C1
        parts = c.all(f"""
SELECT r.id AS run_id, r.part_no, r.status, r.assigned_to, r.cart_location_id, cl.code AS cart_code,
       r.merge_location_id, ml.code AS merge_code, r.cart_dropped_at,
       (SELECT COUNT(*) FROM {S}.task t2 JOIN {S}.allocation a ON a.task_id = t2.id AND a.status = 'open'
          JOIN {S}.stock s ON s.id = a.stock_id
         WHERE t2.pick_run_id = r.id AND t2.outbound_order_id = %(o)s AND a.qty > a.picked_qty + a.short_qty
           AND (r.cart_location_id IS NULL OR s.location_id <> r.cart_location_id)) AS on_shelves
  FROM {S}.pick_run r
  LEFT JOIN {S}.location cl ON cl.id = r.cart_location_id
  LEFT JOIN {S}.location ml ON ml.id = r.merge_location_id
 WHERE r.id IN (SELECT t.pick_run_id FROM {S}.task t WHERE t.outbound_order_id = %(o)s)
 ORDER BY r.part_no, r.id""", p)
    out = row_out(head)
    for k in ("ship_to", "attrs"):
        if isinstance(out[k], str):                          # JSON comes as text (db.py)
            out[k] = json.loads(out[k])
    # parts of the order (runs); with a merge (docs/behaviour.md 3.5) a part is ready when everything is on the cart and the cart
    # is handed over at the merge place
    out_parts = [{**row_out(r), "ready": r.status in ("done", "cancelled") or (
                  r.on_shelves == 0 and r.cart_dropped_at is not None)} for r in parts]
    return {**out, "lines": [row_out(r) for r in lines], "allocations": [row_out(r) for r in allocs],
            "parcels": [{**row_out(r), "checks": [row_out(k) for k in checks.get(r.parcel_id, [])]} for r in parcels], "parts": out_parts}


# ------------------------------------------------------------------ issues without a document

ISSUE_LINES = f"""m.id AS movement_id, m.occurred_at, si.id AS issue_id, si.issue_no, si.warehouse_id, si.erp_system_id,
       si.reason_code, p.code AS project, p.external_ref AS project_ref, m.item_id, i.sku,
       (SELECT MIN(r.erp_code) FROM {S}.erp_item_ref r
         WHERE r.item_id = m.item_id AND r.erp_system_id = si.erp_system_id) AS erp_item_code,
       lf.code AS from_location_code, lf.kind AS from_location_kind, ti.source AS tag_source,
       m.qty, si.recipient, si.note"""
ISSUE_LINES_FROM = f"""FROM {S}.stock_movement m
  JOIN {S}.stock_issue si ON si.id = m.issue_id
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.project p ON p.id = si.project_id
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id
  LEFT JOIN {S}.tag_import ti ON ti.code = lf.code AND lf.kind = 'tag'"""


@router.get("/issue-lines", summary="Movements of issues without a document one by one (for another system, e.g. project costs)")
def issue_lines(request: Request, who: Principal = Depends(user), erp_system_id: int | None = None,
                warehouse_id: int | None = None, project: str | None = None,
                after_id: int = Query(0, description="Only movements with a greater movement_id (paging)"),
                limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    """Z78: every movement of an issue with the project, the tag it left from (tag_source = adopted code, Z72), and the price
    from the time of the issue (Z74). An ERP adapter token sees only issues of its ERP system (K12)."""
    p = {"after": after_id}
    where = ["m.kind = 'issue'", "m.id > %(after)s"] + _filters(
        p, si__erp_system_id=erp_scope(who, erp_system_id), si__warehouse_id=filter_value(request, who, warehouse_id),
        p__code=scanned_code(project) if project is not None else None)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, ISSUE_LINES, f"{ISSUE_LINES_FROM} WHERE {' AND '.join(where)}", p,
                         order="m.id", last="movement_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


# ------------------------------------------------------------------ shipments

@router.get("/shipments/{shipment_id}", summary="A shipment (docs/behaviour.md 3.5): orders and parcels that leave together")
def shipment(shipment_id: int, request: Request, who: Principal = Depends(staff)):
    p = {"s": shipment_id}
    with request.app.state.db.connect() as c:
        head = c.one(f"""
SELECT id AS shipment_id, warehouse_id, merge_level, carrier_code, status, cancel_reason, carrier_doc_no, created_at,
       shipped_at FROM {S}.shipment WHERE id = %(s)s""", p)
        if head is None:
            raise _not_found(Msg("Shipment"), shipment_id)
        check_row(request, who, head.warehouse_id, "{what} {id} does not exist", what=Msg("Shipment"), id=shipment_id)
        orders = c.all(f"SELECT {OUTBOUND} {OUTBOUND_FROM} WHERE o.shipment_id = %(s)s ORDER BY o.id", p)
        parcels = c.all(f"""
SELECT ps.parcel_id, ps.sscc, ps.status, ps.units, ps.weight_kg, pc.parcel_type_code, pc.tracking_no,
       pc.outbound_order_id
  FROM {S}.parcel_summary ps JOIN {S}.parcel pc ON pc.id = ps.parcel_id
 WHERE pc.shipment_id = %(s)s
    OR pc.outbound_order_id IN (SELECT id FROM {S}.outbound_order WHERE shipment_id = %(s)s)
 ORDER BY ps.parcel_id""", p)
    return {**row_out(head), "orders": [row_out(r) for r in orders], "parcels": [row_out(r) for r in parcels]}


# ------------------------------------------------------------------ parcels

@router.get("/parcels/{ref}", summary="A parcel by id or SSCC (18 digits) with its content")
def parcel(ref: str, request: Request, who: Principal = Depends(staff)):
    if not (ref.isascii() and ref.isdigit()) or len(ref) > 18:      # "²" is isdigit too (K24)
        raise ApiError(422, "invalid_request", "A parcel is looked up by id or SSCC")
    col, val = ("p.sscc", ref) if len(ref) == 18 else ("p.id", int(ref))
    with request.app.state.db.connect() as c:
        head = c.one(f"""
SELECT p.id AS parcel_id, p.sscc, p.outbound_order_id, o.erp_doc_no, p.shipment_id, p.warehouse_id,
       p.parcel_type_code, p.status, p.cancel_reason, p.tracking_no, p.created_at, p.closed_at, p.shipped_at,
       p.cancelled_at, ps.units, ps.weight_kg, p.order_part_id, op.pick_area, op.picker_id AS part_picker_id
  FROM {S}.parcel p
  JOIN {S}.parcel_summary ps ON ps.parcel_id = p.id
  LEFT JOIN {S}.outbound_order o ON o.id = p.outbound_order_id
  LEFT JOIN {S}.order_part op ON op.id = p.order_part_id
 WHERE {col} = %(v)s""", {"v": val})
        if head is None:
            raise _not_found(Msg("Parcel"), ref)
        check_row(request, who, head.warehouse_id, "{what} {id} does not exist", what=Msg("Parcel"), id=ref)
        content = c.all(f"""
SELECT s.id AS stock_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id, s.qty, s.outbound_order_id
  FROM {S}.stock s JOIN {S}.item i ON i.id = s.item_id
 WHERE s.parcel_id = %(p)s AND s.qty > 0 ORDER BY s.id""", {"p": head.parcel_id})
        # whom the parcel belongs to, as the worker knows it (V-B7: "Parcel …0100 belongs to the order Moto Baláž")
        customer = _customers(c, [head.outbound_order_id]).get(head.outbound_order_id) \
            if head.outbound_order_id is not None else None
        checks = [row_out(k) for k in checks_of(c, [head.parcel_id]).get(head.parcel_id, [])]
    return {**row_out(head), "customer": customer, "content": [row_out(r) for r in content], "checks": checks}

