"""Counting and count differences on the web (review v19 #287).

Counts: the open rounds of a warehouse with their progress, a new round from location codes or of a whole zone and/or
aisle (create_count, B3.5), ending a round (close_count), the daily recount list from suspicious places (recount_list)
and the open stock checks with a round for them (count_checks) — the counter does them on the scanner.

Differences: a count difference corrects the stock in the WMS at once; to the ERP it goes only in a batch confirmed by
a person (Z69, never by itself): create a batch from the differences not in one yet, give its lines a category (e.g.
the kind of correction document), confirm it (one message stock.adjusted) or cancel it (the lines go to the next
batch). Everything through the domain commands with the permissions of the API."""
import re
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import S, in_list, normalize_code
from ..differences import batch_version
from ..i18n import Msg, tr
from . import csrf_ok, current_user, page_lang, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .refused import places_of
from .reports import EXPORTS, _int, export_response, own, warehouses, zone_of

ROUNDS_MAX = 200
CLOSED_MAX = 20                # the last closed rounds under the open ones
DIFFS_MAX = 1000
LINES_PAGE = 500               # lines of a batch on one page
SUMS_MAX = 300                 # items in the sums of a batch
BATCHES_MAX = 30
CODES_MAX = 500                # a round from codes; a whole zone or aisle has no such limit (B3.5)
CHECKS_MAX = 300
CHECK_REASON = {"not_found": Msg("Not found in picking"), "incomplete_count": Msg("an unfinished count")}
COUNT_KIND = {"cyclic": Msg("cycle count"), "adhoc": Msg("ad hoc count"), "short_pick": Msg("count after a shortage"),
              "recount": Msg("recount"), "pick_count": Msg("count during picking")}
ROUND_STATUS = {"planned": Msg("waiting"), "counting": Msg("being counted"), "closed": Msg("closed"),
                "cancelled": Msg("cancelled")}
BATCH_STATUS = {"draft": Msg("in progress"), "confirmed": Msg("confirmed — sent to ERP"), "cancelled": Msg("cancelled")}
DONE = {"count": Msg("The count round is created — counters see it on the scanner."),
        "recount": Msg("The recount list is created."),
        "closed": Msg("The round is ended — places not finished are cancelled, the differences of finished places stay."),
        "checks": Msg("The round for the open checks is created — counters see it on the scanner."),
        "batch": Msg("The batch is created — check it, give categories and confirm it."),
        "categories": Msg("Categories are saved."), "confirmed": Msg("The batch is confirmed and goes to the ERP."),
        "cancelled": Msg("The batch is cancelled — its differences go into the next batch.")}


def _wh(c, me, q, wh):
    whs = warehouses(c, me)
    ids = [w.id for w in whs]
    wh = wh if wh in ids else _int(q.get("warehouse"))
    return whs, wh if wh in ids else next(iter(ids), None)


# ------------------------------------------------------------------ counts

def _counts_page(request, me, status=200, errors=None, wh=None, form=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs, wh = _wh(c, me, q, wh)
        rounds = []
        for states, limit in ((("planned", "counting"), ROUNDS_MAX), (("closed", "cancelled"), CLOSED_MAX)):
            if wh is not None:
                p = {"w": wh, "limit": limit}
                rounds += c.all(f"""
SELECT {TOP[c.dialect]} d.id, d.kind, d.status, d.created_at, d.closed_at, u.display_name AS created_name,
       (SELECT COUNT(*) FROM {S}.count_location l WHERE l.count_id = d.id AND l.parent_id IS NULL) AS places,
       (SELECT COUNT(*) FROM {S}.count_location l WHERE l.count_id = d.id AND l.parent_id IS NULL
           AND l.status IN ('done', 'incomplete', 'cancelled')) AS places_done
  FROM {S}.count_doc d LEFT JOIN {S}.app_user u ON u.id = d.created_by
 WHERE d.warehouse_id = %(w)s AND d.status IN ({in_list('s', states, p)})
 ORDER BY d.id DESC {LIMIT[c.dialect]}""", p)
        zones, checks = [], []
        if wh is not None:
            zones = c.all(f"SELECT code, name FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code", {"w": wh})
            checks = c.all(f"""
SELECT {TOP[c.dialect]} k.id, k.reason, k.opened_at, u.display_name AS opened_name, l.id AS location_id,
       l.code AS location_code, i.id AS item_id, i.sku, i.name AS item_name,
       (SELECT MIN(cl.count_id) FROM {S}.count_location cl WHERE cl.location_id = k.location_id AND cl.parent_id IS NULL
           AND cl.status IN ('pending', 'counting') AND (cl.scope = 'full' OR cl.item_id = k.item_id)) AS count_id
  FROM {S}.stock_check k JOIN {S}.location l ON l.id = k.location_id JOIN {S}.item i ON i.id = k.item_id
  LEFT JOIN {S}.app_user u ON u.id = k.opened_by
 WHERE k.warehouse_id = %(w)s AND k.status = 'open'
 ORDER BY k.opened_at, k.id {LIMIT[c.dialect]}""", {"w": wh, "limit": CHECKS_MAX + 1})
        tz = zone_of(whs, wh)
    return render(request, "counts.html", status, me=me, whs=whs, wh=wh, rounds=rounds, tz=tz, kinds=COUNT_KIND,
                  round_status=ROUND_STATUS, zones=zones, checks=checks[:CHECKS_MAX],
                  checks_cut=len(checks) > CHECKS_MAX, check_reason=CHECK_REASON,
                  errors=errors or [], form=form or {}, step=str(uuid.uuid4()), can_count=can(me, "create_count"),
                  can_recount=can(me, "recount_list"), can_close=can(me, "close_count"),
                  can_checks=can(me, "count_checks"), new_step=lambda: str(uuid.uuid4()), done=DONE.get(q.get("done")))


@router.get("/counts")
def counts_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _counts_page(request, me)


def _codes(text):
    return list(dict.fromkeys(normalize_code(x) for x in re.split(r"[\s,;]+", text or "") if x.strip()))


def _counts_act(request, me, form):
    wh, step = _int(form.get("warehouse")), form.get("step")
    action = form.get("action")
    if action in ("recount", "checks"):
        _, err = do(request, me, "recount_list" if action == "recount" else "count_checks", step, warehouse_id=wh)
        return back(f"/web/counts?warehouse={wh}", action) if err is None else _counts_page(request, me, 409, [err], wh)
    if action == "close":
        _, err = do(request, me, "close_count", step, count_id=_int(form.get("count")), reason=form.get("reason") or "")
        return back(f"/web/counts?warehouse={wh}", "closed") if err is None else _counts_page(request, me, 409, [err], wh)
    kind = form.get("kind") if form.get("kind") in ("cyclic", "adhoc") else "cyclic"
    codes = _codes(form.get("codes"))
    zone, prefix = (form.get("zone") or "").strip(), (form.get("prefix") or "").strip()
    if not codes and (zone or prefix):                  # B3.5: a whole zone and/or aisle, without a limit of codes
        _, err = do(request, me, "create_count", step, warehouse_id=wh, zone_code=zone or None,
                    code_prefix=prefix or None, kind=kind)
        return back(f"/web/counts?warehouse={wh}", "count") if err is None else _counts_page(request, me, 409, [err], wh, form)
    if not codes:
        return _counts_page(request, me, 400, [Msg("Give the codes of the places, or a zone or the start of the code.")],
                            wh, form)
    if len(codes) > CODES_MAX:
        return _counts_page(request, me, 400, [Msg("At most {n} places in one round.", n=CODES_MAX)], wh, form)
    with request.app.state.db.connect() as c:
        p = {"w": wh}
        found = {r.code: r.id for r in c.all(
            f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s AND code IN ({in_list('c', codes, p)})", p)}
    unknown = [x for x in codes if x not in found]
    if unknown:
        return _counts_page(request, me, 400, [Msg("Unknown places: {codes}", codes=", ".join(unknown[:20]))], wh, form)
    _, err = do(request, me, "create_count", step, warehouse_id=wh, location_ids=[found[x] for x in codes], kind=kind)
    if err:
        return _counts_page(request, me, 409, [err], wh, form)
    return back(f"/web/counts?warehouse={wh}", "count")


@router.post("/counts")
async def counts_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_counts_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_counts_act, request, me, form)


# ------------------------------------------------------------------ differences and batches

_DIFF = f"""d.id, d.created_at, d.expected_qty, d.counted_qty, d.delta, d.held_qty, d.deferred_qty,
       loc.id AS location_id, loc.code AS location_code, it.id AS item_id, it.sku, it.name AS item_name, it.uom,
       u.display_name AS counted_name"""
_DIFF_FROM = f"""{S}.stock_difference d JOIN {S}.location loc ON loc.id = d.location_id
  JOIN {S}.item it ON it.id = d.item_id LEFT JOIN {S}.app_user u ON u.id = d.user_id"""


def _draft_view(c, batch_id, after):
    """A batch in progress page by page (AI review v19 V6): LINES_PAGE lines from after on, the sums of the whole batch
    per category and per item, and the version of the batch the confirmation must match."""
    p = {"b": batch_id, "a": after, "limit": LINES_PAGE + 1}
    rows = c.all(f"""
SELECT {TOP[c.dialect]} bl.category, {_DIFF} FROM {S}.difference_batch_line bl JOIN {_DIFF_FROM} ON d.id = bl.stock_difference_id
 WHERE bl.batch_id = %(b)s AND d.id > %(a)s ORDER BY d.id {LIMIT[c.dialect]}""", p)
    whole = f"""FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d ON d.id = bl.stock_difference_id
  JOIN {S}.item it ON it.id = d.item_id WHERE bl.batch_id = %(b)s"""
    by_cat = sorted(c.all(f"SELECT bl.category, COUNT(*) AS n, SUM(d.delta) AS qty {whole} GROUP BY bl.category",
                          {"b": batch_id}), key=lambda r: r.category or "")
    by_item = c.all(f"""SELECT {TOP[c.dialect]} it.sku, it.name, it.uom, COUNT(*) AS n, SUM(d.delta) AS qty {whole}
 GROUP BY it.sku, it.name, it.uom ORDER BY it.sku {LIMIT[c.dialect]}""", {"b": batch_id, "limit": SUMS_MAX + 1})
    return {"lines": rows[:LINES_PAGE], "after": after, "next": rows[LINES_PAGE - 1].id if len(rows) > LINES_PAGE else None,
            "by_cat": by_cat, "by_item": by_item[:SUMS_MAX], "items_cut": len(by_item) > SUMS_MAX,
            "version": batch_version(c, batch_id)}


def _batch_export(request, me, batch_id):
    fmt = request.query_params.get("format")
    fmt = fmt if fmt in EXPORTS else "csv"
    with request.app.state.db.connect() as c:
        wh = c.scalar(f"SELECT warehouse_id FROM {S}.difference_batch WHERE id = %(b)s", {"b": batch_id})
        if wh is None or not own(me, wh):
            return render(request, "notfound.html", 404, me=me, what=Msg("Batch {id} does not exist.", id=batch_id))
        rows = c.all(f"""SELECT bl.category, {_DIFF} FROM {S}.difference_batch_line bl
  JOIN {_DIFF_FROM} ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s ORDER BY d.id""", {"b": batch_id})
    head = [Msg("Difference"), Msg("Time"), Msg("Place"), Msg("SKU"), Msg("Item"), Msg("Expected"), Msg("Counted"),
            Msg("Difference"), Msg("Unit"), Msg("Who"), Msg("Category")]
    return export_response(request, fmt, Msg("batch-{id}", id=batch_id), head, [
        [r.id, r.created_at, r.location_code, r.sku, r.item_name, r.expected_qty, r.counted_qty, r.delta, r.uom,
         r.counted_name, r.category] for r in rows])


@router.get("/differences/{batch_id}/export")
def batch_export(request: Request, batch_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _batch_export(request, me, batch_id)


def _diff_page(request, me, status=200, errors=None, wh=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs, wh = _wh(c, me, q, wh)
        free, batches, lines, systems, refused = [], [], {}, [], {}
        if wh is not None:
            p = {"w": wh, "limit": DIFFS_MAX}
            free = c.all(f"""
SELECT {TOP[c.dialect]} {_DIFF}, e.code AS erp_code FROM {_DIFF_FROM} JOIN {S}.erp_system e ON e.owner_id = it.owner_id
 WHERE d.warehouse_id = %(w)s AND NOT EXISTS (SELECT 1 FROM {S}.difference_batch_line bl
                                               WHERE bl.stock_difference_id = d.id)
 ORDER BY d.id {LIMIT[c.dialect]}""", p)
            systems = sorted({r.erp_code for r in free})
            batches = c.all(f"""
SELECT {TOP[c.dialect]} b.id, b.status, b.note, b.cancel_reason, b.created_at, b.confirmed_at, e.code AS erp_code,
       cu.display_name AS created_name, fu.display_name AS confirmed_name,
       (SELECT COUNT(*) FROM {S}.difference_batch_line bl WHERE bl.batch_id = b.id) AS line_count
  FROM {S}.difference_batch b JOIN {S}.erp_system e ON e.id = b.erp_system_id
  LEFT JOIN {S}.app_user cu ON cu.id = b.created_by LEFT JOIN {S}.app_user fu ON fu.id = b.confirmed_by
 WHERE b.warehouse_id = %(w)s ORDER BY CASE WHEN b.status = 'draft' THEN 0 ELSE 1 END, b.id DESC {LIMIT[c.dialect]}""",
                            {"w": wh, "limit": BATCHES_MAX})
            opened, after = _int(q.get("batch")), _int(q.get("after")) or 0
            refused = places_of(c, me, wh)
            for b in batches:
                if b.status == "draft":
                    lines[b.id] = _draft_view(c, b.id, after if b.id == opened else 0)
                    p = {"b": b.id}
                    lines[b.id]["refused"] = c.column(
                        f"SELECT DISTINCT loc.code FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d "
                        f"ON d.id = bl.stock_difference_id JOIN {S}.location loc ON loc.id = d.location_id WHERE bl.batch_id = %(b)s "
                        f"AND loc.id IN ({in_list('p', refused, p)}) ORDER BY loc.code", p) if refused else []
        tz = zone_of(whs, wh)
    return render(request, "differences.html", status, me=me, whs=whs, wh=wh, free=free, systems=systems,
                  batches=batches, lines=lines, refused=refused, tz=tz, batch_status=BATCH_STATUS, errors=errors or [],
                  step=str(uuid.uuid4()), can_batch=can(me, "create_difference_batch"),
                  cut=len(free) == DIFFS_MAX, done=DONE.get(q.get("done")))


@router.get("/differences")
def differences_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _diff_page(request, me)


def _cats(form):
    return [{"stock_difference_id": int(k[4:]), "category": (v or "").strip() or None}
            for k, v in form.items() if k.startswith("cat_") and k[4:].isdigit()]


def _diff_act(request, me, form):
    wh, step, action = _int(form.get("warehouse")), form.get("step"), form.get("action")
    batch = _int(form.get("batch")) or 0
    if action == "create":
        erp = None
        if form.get("erp"):
            with request.app.state.db.connect() as c:
                erp = c.scalar(f"SELECT id FROM {S}.erp_system WHERE code = %(c)s", {"c": form.get("erp")})
        _, err = do(request, me, "create_difference_batch", step, warehouse_id=wh, erp_system_id=erp,
                    note=(form.get("note") or "").strip() or None)
        done = "batch"
    elif action == "categories":
        _, err = do(request, me, "set_difference_category", step, batch_id=batch, categories=_cats(form))
        done = "categories"
    elif action == "confirm":
        # V6: only the version the person was shown; V7: the categories of the form are saved in the same transaction
        if not form.get("version"):
            return _diff_page(request, me, 409, [Msg("The page is old — check the batch again and confirm it then.")], wh)
        _, err = do(request, me, "confirm_difference_batch", step, batch_id=batch, version=form.get("version"),
                    categories=_cats(form))
        done = "confirmed"
    elif action == "cancel":
        reason = (form.get("reason") or "").strip()[:200] or tr(Msg("cancelled on the web"), page_lang(request))
        _, err = do(request, me, "cancel_difference_batch", step, batch_id=batch, reason=reason)
        done = "cancelled"
    else:
        err, done = Msg("Unknown step."), None
    if err:
        return _diff_page(request, me, 409, [err], wh)
    return back(f"/web/differences?warehouse={wh}", done)


@router.post("/differences")
async def differences_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_diff_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_diff_act, request, me, form)
