"""Waves, runs, rules and settings of picking over HTTP (docs/behaviour.md 3.5) — only reading and preview.

Writing goes through commands (/v1/commands/release_wave, take_next_run, set_pick_rules …). A run for the scanner:
GET /v1/work/run returns my run in progress with stops in route order; a row of a stop = a place of a task
(an open allocation), a step is done as before with the command pick with task_id.
"""
import json

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import carts, pickrules, route, space, space_csv, waves
from ..core import DEFAULTS, PROFILES, S, default_of
from .auth import Principal, staff, user
from .errors import ApiError
from .warehouse_scope import check_asked, check_row, list_filter
from .reads import LIMIT, TOP, row_out
from .codes import task_codes
from .work import _last

router = APIRouter(prefix="/v1", tags=["vlny a jazdy"], dependencies=[Depends(staff)])

_LIVE = "('open', 'assigned', 'in_progress')"


def _json(v):
    return v if isinstance(v, (dict, list)) or v is None else json.loads(v)


def run_detail(c, run_id):
    r = c.one(f"""
SELECT r.id AS run_id, r.warehouse_id, r.wave_id, w.wave_no, r.method, r.status, r.assigned_to, r.part_no, r.zone_id,
       z.code AS zone_code, r.space_id, sp.code AS space_code, r.after_run_id, r.slots, r.cart_type_code,
       r.cart_location_id, cl.code AS cart_code, r.sort_location_id, sl.code AS sort_code, r.merge_location_id,
       ml.code AS merge_code, r.travel_mode, r.priority, r.due_at, r.planned_s, r.planned_m, r.created_at,
       r.started_at, r.last_seen_at, r.cart_dropped_at, r.done_at, pr.name AS rule_name
  FROM {S}.pick_run r
  JOIN {S}.wave w ON w.id = r.wave_id
  LEFT JOIN {S}.zone z ON z.id = r.zone_id
  LEFT JOIN {S}.space sp ON sp.id = r.space_id
  LEFT JOIN {S}.location cl ON cl.id = r.cart_location_id
  LEFT JOIN {S}.location sl ON sl.id = r.sort_location_id
  LEFT JOIN {S}.location ml ON ml.id = r.merge_location_id
  LEFT JOIN {S}.pick_rule pr ON pr.id = r.rule_id
 WHERE r.id = %(r)s""", {"r": run_id})
    if r is None:
        raise ApiError(404, "not_found", "Run {id} does not exist", id=run_id)
    p = {"r": run_id}
    stops = c.all(f"""
SELECT t.id AS task_id, t.stop_seq, t.slot_no, t.status AS task_status, t.later_at, t.outbound_order_id AS order_id,
       o.erp_doc_no, a.item_id, i.sku, i.name AS item_name, i.uom, s.location_id, l.code AS location_code,
       l.kind AS location_kind, COALESCE(pl.id, l.id) AS place_id, COALESCE(pl.code, l.code) AS place_code,
       a.qty - a.picked_qty - a.short_qty AS qty_to_pick
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
  JOIN {S}.item i ON i.id = a.item_id
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE t.pick_run_id = %(r)s AND a.qty > a.picked_qty + a.short_qty
   AND NOT EXISTS (SELECT 1 FROM {S}.replan_request q WHERE q.allocation_id = a.id AND q.status = 'open')
 ORDER BY CASE WHEN t.later_at IS NULL THEN 0 ELSE 1 END, t.later_at, {_last('t.stop_seq')},
          {_last('COALESCE(pl.walk_seq, l.walk_seq)')}, COALESCE(pl.code, l.code), a.id""", p)
    slots = c.all(f"""
SELECT DISTINCT t.slot_no, t.outbound_order_id AS order_id, o.erp_doc_no, o.status AS order_status, o.customer_ref,
       o.shipment_id
  FROM {S}.task t JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
 WHERE t.pick_run_id = %(r)s""", p)
    # parcels of a slot: own parcels of the order and common parcels of its shipment (W6 parcel)
    parcels, shared = {}, {}
    order_ids = sorted({x.order_id for x in slots})
    if order_ids:
        names = {f"o{k}": v for k, v in enumerate(order_ids)}
        for x in c.all(f"""
SELECT p.id AS parcel_id, p.sscc, p.outbound_order_id, p.shipment_id FROM {S}.parcel p
 WHERE p.status = 'open' AND (p.outbound_order_id IN ({', '.join(f'%({n})s' for n in names)})
    OR p.shipment_id IN (SELECT o.shipment_id FROM {S}.outbound_order o
                          WHERE o.id IN ({', '.join(f'%({n})s' for n in names)})))
 ORDER BY p.id""", names):
            to = parcels.setdefault(x.outbound_order_id, []) if x.outbound_order_id is not None \
                else shared.setdefault(x.shipment_id, [])
            to.append({"parcel_id": x.parcel_id, "sscc": x.sscc, "shared": x.outbound_order_id is None})
    counts = c.one(f"SELECT COUNT(*) AS total, SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done, "
                   f"SUM(CASE WHEN status IN {_LIVE} THEN 1 ELSE 0 END) AS open_tasks "
                   f"FROM {S}.task WHERE pick_run_id = %(r)s", p)
    out = row_out(r)
    out["slots"] = [{**row_out(s), "parcels": parcels.get(s.order_id, []) + shared.get(s.shipment_id, [])}
                    for s in sorted(slots, key=lambda s: ((s.slot_no or 0), s.order_id))]
    out["stops"] = [row_out(s) for s in stops]
    out["codes"] = task_codes(c, {s.item_id for s in stops}, {s.location_id for s in stops})   # B2
    if r.method == "batch" or r.merge_location_id is not None:
        # collecting onto a cart (docs/behaviour.md 3.5): stop = place × item with the sum over the orders of the run (collect_stop)
        groups = {}
        for s in stops:
            if s.location_kind != "cart":
                g = groups.setdefault((s.location_id, s.item_id), {
                    "location_id": s.location_id, "location_code": s.location_code, "place_code": s.place_code,
                    # AI review v19 V10: the stop of goods on a tag is the tag, it lies on the place place_id
                    "location_kind": s.location_kind, "place_id": s.place_id,
                    "item_id": s.item_id, "sku": s.sku, "item_name": s.item_name, "uom": s.uom, "qty": 0,
                    "tasks": 0})
                g["qty"] += s.qty_to_pick
                g["tasks"] += 1
        out["collect"] = list(groups.values())
        # on the cart: collected and not yet sorted / merged pieces by order
        out["cart"] = [{"order_id": s.order_id, "erp_doc_no": s.erp_doc_no, "slot_no": s.slot_no,
                        "item_id": s.item_id, "sku": s.sku, "item_name": s.item_name, "uom": s.uom,
                        "qty": s.qty_to_pick, "task_id": s.task_id}
                       for s in stops if s.location_kind == "cart"]
    out["tasks_total"], out["tasks_done"], out["tasks_left"] = counts.total, counts.done or 0, counts.open_tasks or 0
    return out


@router.get("/work/run", summary="My run in progress with stops in route order (or run = null)")
def my_run(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None):
    wh, p = list_filter(request, who, warehouse_id, "warehouse_id", "w")
    p["u"] = who.user_id
    with request.app.state.db.connect() as c:
        ids = c.column(f"SELECT id FROM {S}.pick_run WHERE assigned_to = %(u)s "
                       f"AND status IN ('assigned', 'in_progress') AND cart_dropped_at IS NULL {wh} "
                       "ORDER BY CASE WHEN status = 'in_progress' THEN 0 ELSE 1 END, id", p)
        return {"run": run_detail(c, ids[0]) if ids else None}


@router.get("/work/merge", summary="Orders whose parts are merged at the merge place (docs/behaviour.md 3.5)")
def merge_work(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
               location_id: int | None = None):
    """An order with parts on carts that go to the merge place: how many parts are handed over (ready = all),
    the carts of the parts and open parcels of the order or its shipment. Merged with the command merge_order."""
    wh, p = list_filter(request, who, warehouse_id, "r.warehouse_id", "w")
    where = [f"t.kind = 'pick' AND t.status IN {_LIVE} AND r.merge_location_id IS NOT NULL" + wh]
    for col, name, val in (("r.merge_location_id", "l", location_id),):
        if val is not None:
            where.append(f"{col} = %({name})s")
            p[name] = val
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT DISTINCT o.id AS order_id, o.erp_doc_no, o.customer_ref, o.priority, o.due_at, o.shipment_id,
       sh.merge_level, r.id AS run_id, r.part_no, r.status AS run_status, r.merge_location_id, ml.code AS merge_code,
       cl.code AS cart_code, r.cart_dropped_at
  FROM {S}.task t
  JOIN {S}.pick_run r ON r.id = t.pick_run_id
  JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
  LEFT JOIN {S}.shipment sh ON sh.id = o.shipment_id
  LEFT JOIN {S}.location ml ON ml.id = r.merge_location_id
  LEFT JOIN {S}.location cl ON cl.id = r.cart_location_id
 WHERE {' AND '.join(where)}""", p)
        orders = {}
        for x in rows:
            o = orders.setdefault(x.order_id, {
                "order_id": x.order_id, "erp_doc_no": x.erp_doc_no, "customer_ref": x.customer_ref,
                "priority": x.priority, "due_at": x.due_at, "shipment_id": x.shipment_id,
                "merge_level": x.merge_level, "merge_location_id": x.merge_location_id, "merge_code": x.merge_code,
                "parts": []})
            o["parts"].append({"run_id": x.run_id, "part_no": x.part_no, "status": x.run_status,
                               "cart_code": x.cart_code, "ready": x.cart_dropped_at is not None})
        for o in orders.values():
            o["parts"].sort(key=lambda x: (x["part_no"] or 0, x["run_id"]))
            o["ready"] = all(x["ready"] for x in o["parts"])
            o["parcels"] = [{"parcel_id": x.id, "sscc": x.sscc, "shared": x.outbound_order_id is None}
                            for x in c.all(f"""
SELECT id, sscc, outbound_order_id FROM {S}.parcel
 WHERE status = 'open' AND (outbound_order_id = %(o)s OR shipment_id = %(s)s) ORDER BY id""",
                                           {"o": o["order_id"], "s": o["shipment_id"] or -1})]
    out = sorted(orders.values(), key=lambda o: (not o["ready"], -(o["priority"] or 0), o["order_id"]))
    return {"rows": [row_out(o) for o in out]}


@router.get("/runs/{run_id}", summary="A run: slots, stops, state of tasks")
def run(run_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        _run_visible(c, request, who, run_id)
        return run_detail(c, run_id)


def _run_visible(c, request, who, run_id):
    check_row(request, who, c.scalar(f"SELECT warehouse_id FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id}),
              "Run {id} does not exist", id=run_id)


@router.get("/runs/{run_id}/sort", summary="Sorting: where an item from the cart of a run belongs (order, slot, parcels)")
def run_sort(run_id: int, item_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        _run_visible(c, request, who, run_id)
        return {"targets": carts.sort_targets(c, run_id, item_id)}


@router.get("/runs", summary="Runs of a warehouse (live or by state)")
def runs(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
         status: str | None = None, wave_id: int | None = None, limit: int = Query(200, ge=1, le=1000)):
    wh, p = list_filter(request, who, warehouse_id, "r.warehouse_id", "w")
    where, p["limit"] = [wh[len(" AND "):]] if wh else [], limit
    for col, name, val in (("r.status", "s", status),
                           ("r.wave_id", "wv", wave_id)):
        if val is not None:
            where.append(f"{col} = %({name})s")
            p[name] = val
    if status is None and wave_id is None:
        where.append(f"r.status IN {_LIVE}")
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} r.id AS run_id, r.wave_id, r.method, r.status, r.assigned_to, u.display_name AS assigned_name,
       r.part_no, r.after_run_id, r.slots, r.priority, r.due_at, r.planned_s, r.planned_m, r.started_at,
       r.last_seen_at, (SELECT COUNT(*) FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN {_LIVE}) AS tasks_left
  FROM {S}.pick_run r LEFT JOIN {S}.app_user u ON u.id = r.assigned_to
 WHERE {' AND '.join(where) or '1 = 1'}
 ORDER BY r.priority DESC, {_last('r.due_at')}, r.id {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/waves", summary="Waves of a warehouse (newest first)")
def wave_list(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
              status: str | None = None, limit: int = Query(100, ge=1, le=1000)):
    wh, p = list_filter(request, who, warehouse_id, "w.warehouse_id")
    where, p["limit"] = [wh[len(" AND "):]] if wh else [], limit
    if status is not None:
        where.append("w.status = %(s)s")
        p["s"] = status
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} w.id AS wave_id, w.wave_no, w.warehouse_id, w.status, w.release_mode, t.code AS template_code,
       w.cutoff_at, w.created_at, w.released_at, w.done_at,
       (SELECT COUNT(*) FROM {S}.outbound_order o WHERE o.wave_id = w.id) AS orders,
       (SELECT COUNT(*) FROM {S}.pick_run r WHERE r.wave_id = w.id AND r.status <> 'cancelled') AS runs,
       (SELECT COUNT(*) FROM {S}.pick_run r WHERE r.wave_id = w.id AND r.status = 'done') AS runs_done
  FROM {S}.wave w LEFT JOIN {S}.wave_template t ON t.id = w.template_id
 WHERE {' AND '.join(where) or '1 = 1'}
 ORDER BY w.id DESC {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/waves/{wave_id}", summary="A wave: orders and runs")
def wave(wave_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        w = c.one(f"SELECT w.id AS wave_id, w.wave_no, w.warehouse_id, w.status, w.release_mode, w.cancel_reason, "
                  f"w.cutoff_at, w.created_at, w.released_at, w.done_at, t.code AS template_code FROM {S}.wave w "
                  f"LEFT JOIN {S}.wave_template t ON t.id = w.template_id WHERE w.id = %(w)s", {"w": wave_id})
        if w is None:
            raise ApiError(404, "not_found", "Wave {id} does not exist", id=wave_id)
        check_row(request, who, w.warehouse_id, "Wave {id} does not exist", id=wave_id)
        orders = c.all(f"SELECT id AS order_id, erp_doc_no, status, priority, due_at, customer_ref, carrier_code, "
                       f"channel FROM {S}.outbound_order WHERE wave_id = %(w)s ORDER BY id", {"w": wave_id})
        rs = c.all(f"SELECT id AS run_id, method, status, assigned_to, part_no, after_run_id, slots, planned_s, "
                   f"planned_m FROM {S}.pick_run WHERE wave_id = %(w)s ORDER BY id", {"w": wave_id})
    return {**row_out(w), "orders": [row_out(o) for o in orders], "runs": [row_out(r) for r in rs]}


@router.get("/pick-rules", summary="Picking rules: the valid set (history=true older sets too)")
def pick_rules(request: Request, warehouse_id: int, who: Principal = Depends(user), history: bool = False):
    with request.app.state.db.connect() as c:
        if history:
            rows = c.all(f"SELECT id, rule_set, seq, name, conditions, method, params, valid_from, valid_to, reason, "
                         f"created_by, created_at FROM {S}.pick_rule WHERE warehouse_id = %(w)s "
                         "ORDER BY rule_set DESC, seq", {"w": warehouse_id})
        else:
            rows = pickrules.active(c, warehouse_id)
    return {"rows": [{**row_out(r), "conditions": _json(r["conditions"]), "params": _json(r["params"])}
                     for r in rows]}


@router.get("/wave-templates", summary="Wave templates of a warehouse and the departure plan of carriers")
def templates(request: Request, warehouse_id: int, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s ORDER BY code", {"w": warehouse_id})
        deps = c.all(f"SELECT carrier_code, days, depart_time, lead_min FROM {S}.carrier_departure "
                     "WHERE warehouse_id = %(w)s ORDER BY carrier_code, depart_time", {"w": warehouse_id})
    return {"rows": [row_out(r) for r in rows], "departures": [row_out(d) for d in deps]}


@router.get("/settings", summary="Warehouse settings (given and default)")
def settings(request: Request, warehouse_id: int, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        own = {r.name: r.value for r in c.all(f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s",
                                              {"w": warehouse_id})}
        prof = own.get("profile")          # B4: the default of a setting comes from the profile of the warehouse
        return {"rows": [{"name": n, "value": own.get(n, default_of(prof, n)), "default": default_of(prof, n),
                          "set": n in own, "from_profile": n not in own and n in PROFILES.get(prof or "", {})}
                         for n in sorted(DEFAULTS)]}


@router.get("/space/model", tags=["priestor a trasa"],
            summary="The space model of a warehouse in the shape for import_space_model; format=csv → {part: CSV}, "
                    "with part=… one table as text/csv")
def space_model(request: Request, warehouse_id: int, who: Principal = Depends(user),
                format: str = Query("json", pattern="^(json|csv)$"),
                part: str | None = Query(None, pattern="^(" + "|".join(space_csv.COLUMNS) + ")$")):
    with request.app.state.db.connect() as c:
        model = space.export_model(c, warehouse_id)
    if format == "json":
        return model
    parts = space_csv.to_csv(model)
    if part:
        return Response(parts[part], media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="space_{warehouse_id}_{part}.csv"'})
    return parts


@router.get("/space/check", tags=["space and route"], summary="Checks of the space model (empty = fine)")
def space_check(request: Request, warehouse_id: int, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        return {"findings": space.check_model(c, warehouse_id)}


@router.get("/space/route", tags=["priestor a trasa"],
            summary="Order and estimate of the route through the given locations (codes separated by a comma)")
def space_route(request: Request, warehouse_id: int, codes: str, who: Principal = Depends(user),
                start: str | None = None, end: str | None = None, travel_mode: str | None = None):
    names = [x.strip() for x in codes.split(",") if x.strip()][:200]
    with request.app.state.db.connect() as c:
        ids = {}
        for code in names + [x for x in (start, end) if x]:
            i = c.scalar(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                         {"w": warehouse_id, "c": code})
            if i is None:
                raise ApiError(404, "not_found", "Location {code} does not exist", code=code)
            ids[code] = i
        order, sec, meters = route.sequence(c, warehouse_id, [ids[x] for x in names],
                                            start=ids.get(start), end=ids.get(end), travel_mode=travel_mode)
        code_of = {v: k for k, v in ids.items()}
        return {"order": [code_of[i] for i in order], "seconds": sec, "meters": meters}


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: int
    template_code: str | None = None
    rules: list[dict] | None = Field(None, max_length=1000)


@router.post("/waves/preview", summary="Preview: how the rules (valid or given) would split the pool into runs")
def preview(body: PreviewRequest, request: Request, who: Principal = Depends(user)):
    check_asked(request, who, body.warehouse_id)
    with request.app.state.db.connect() as c:
        return waves.preview(c, body.warehouse_id, template_code=body.template_code, rules=body.rules)
