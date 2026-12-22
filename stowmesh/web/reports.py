"""Overviews on the web (W4): stock with value, to reorder, movements, issues by project, category, reason or item,
search for a tag, item or location, and export to CSV that Excel opens (UTF-8 with BOM; semicolon and decimal comma,
in English comma and decimal point) or to XLSX. Texts are in the language of the page (web/__init__.page_lang).

The numbers come from the same functions as the API (/v1/reports, /v1/stock …), the web computes nothing its own way.
Only the movement list of the whole warehouse has its own query (the API reads it only for an item or a location):
newest first, by pages. Who made a movement is shown in the API only to supervisors, the office and counting (K23) —
only those roles (and admin) may enter the web, so the web always shows it. Times are shown in the time zone of the
chosen warehouse, without a choice in the zone of the first warehouse.
"""
import csv
import inspect
import io
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.params import Depends
from fastapi.responses import RedirectResponse, Response
from pydantic.fields import FieldInfo

from ..api import reads as RD
from ..api import reports as RP
from ..api.commands import ROLES
from ..api.errors import ApiError
from ..api.reads import LIMIT, TOP
from ..core import NO_ERP, S, barcode_candidates, in_list, raw_scan, scanned_code, setting
from ..i18n import DECIMAL_POINT, Msg
from . import current_user, env, local, num, page_lang, render, router, to_login, xlsx

PAGE = 1000            # rows on the screen
EXPORT_MAX = 50_000    # rows in a CSV
MOVES_PAGE = 200
FOUND_MAX = 50

KINDS = {
    "receipt": Msg("kind\x04Receipt"), "unreceive": Msg("Cancelled receipt"), "putaway": Msg("Move"),
    "move": Msg("Move"), "tag": Msg("Tag"), "pick": Msg("kind\x04Picking"), "unpick": Msg("Return from picking"),
    "ship": Msg("Shipping"), "count": Msg("Stock count"), "hold": Msg("Hold"), "release": Msg("Release"),
    "return": Msg("kind\x04Return"), "opening": Msg("Opening stock"), "issue": Msg("Issue"), "lend": Msg("Loan"),
    "lend_return": Msg("Return of a loan"), "tag_return": Msg("kind\x04Put back on stock"), "tag_move": Msg("Move"),
}
GROUP_LABELS = {"project": Msg("Project"), "category": Msg("Category"), "reason": Msg("Reason"), "item": Msg("Item")}


# ------------------------------------------------------------------ helpers

def api(fn, request, **kw):
    """Calls an API function directly: missing parameters get the default of Query(...), Depends = signed-in person."""
    for name, p in inspect.signature(fn).parameters.items():
        if name == "request" or name in kw:
            continue
        if isinstance(p.default, Depends):
            kw[name] = request.state.who
        elif isinstance(p.default, FieldInfo):
            kw[name] = p.default.default
        else:
            kw[name] = p.default
    return fn(request=request, **kw)


def when(v, tz, seconds=False):
    if v is None:
        return "—"
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(tz).strftime("%d.%m.%Y %H:%M:%S" if seconds else "%d.%m.%Y %H:%M")


env.filters.update(num=num, when=when)
env.globals.update(kinds=KINDS)


def _int(v):
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def _date(v):
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def _text(v, size=64):
    v = (v or "").strip()
    return v[:size] or None


def _cell(v):
    """Text for CSV: a cell starting with =, +, - or @ would run as a formula in Excel."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _dec(v):
    return None if v in (None, "") else Decimal(str(v))


def _csvnum(v, point=False):
    return "" if v in (None, "") else format(Decimal(str(v)).normalize(), "f").replace(".", "." if point else ",")


def csv_response(name, header, rows, point=False):
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf, delimiter="," if point else ";", lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{date.today():%Y%m%d}.csv"',
                             "Cache-Control": "no-store"})


EXPORTS = ("csv", "xlsx")


def export_response(request, fmt, name, header, rows):
    """P7: all rows by the filter to CSV (semicolon, decimal comma; in English comma, decimal point) or XLSX (numbers
    as numbers). rows = raw values: None empty, Decimal/int/float a number, a Msg in the language of the page, the
    rest text."""
    lang = page_lang(request)
    name, header, rows = local(name, lang), local(header, lang), local(rows, lang)
    point = lang in DECIMAL_POINT
    if fmt == "xlsx":
        rows = [[local(Msg("yes") if v else Msg("no"), lang) if isinstance(v, bool) else v for v in r] for r in rows]
        return Response(xlsx.workbook(name, header, rows),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}-{date.today():%Y%m%d}.xlsx"',
                                 "Cache-Control": "no-store"})
    return csv_response(name, header, [[_csvnum(v, point) if isinstance(v, (int, float, Decimal))
                                        and not isinstance(v, bool) else _cell(v) for v in r] for r in rows], point)


def query_url(path, params, **over):
    """Link to the same page with other parameters (None and False are left out, "" stays)."""
    q = {k: v for k, v in ({**params, **over}).items() if v is not None and v is not False}
    return path + ("?" + urlencode(q) if q else "")


def scope(me):
    """B3.4: the warehouses of the signed-in person (frozenset), None = every warehouse."""
    return me.who.warehouses if me.who.user_id is not None else None


def warehouses(c, me):
    """The warehouses the person works in — the choice of every page, so a page never offers another warehouse."""
    whs, mine = c.all(f"SELECT id, code, name, time_zone FROM {S}.warehouse ORDER BY id"), scope(me)
    return whs if mine is None else [w for w in whs if w.id in mine]


def own(me, warehouse_id):
    """A document of another warehouse does not exist for the person (M22), the same as on the API."""
    mine = scope(me)
    return mine is None or warehouse_id is None or warehouse_id in mine


def asked(me, warehouse_id):
    """The warehouse of the page's filter: the asked one when it is the person's, else None (= the person's ones)."""
    return warehouse_id if own(me, warehouse_id) else None


def wh_where(me, column, wh, p, key="wh"):
    """The condition on the warehouse of a list: the chosen one, else the person's warehouses, else none ("")."""
    if wh is not None:
        p[key] = wh
        return f"{column} = %({key})s"
    mine = scope(me)
    return "" if mine is None else f"{column} IN ({in_list(key, sorted(mine), p)})"


def zone_of(whs, warehouse_id):
    pick = next((w for w in whs if w.id == warehouse_id), whs[0] if whs else None)
    return ZoneInfo(pick.time_zone if pick is not None else "Europe/Bratislava")


def page(request, template, me, **ctx):
    return render(request, template, me=me, **ctx)


# ------------------------------------------------------------------ stock and to reorder

def _stock_all(request, **f):
    rows, after = [], None
    while True:
        r = api(RP.stock, request, after_id=after, **f)
        rows += r["rows"]
        if r["next_after_id"] is None or len(rows) >= EXPORT_MAX:
            return sorted(rows, key=lambda x: x["sku"]), r["next_after_id"] is not None
        after = r["next_after_id"]


def _stock_page(request, below_min, path, template_title, export_name):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    f = dict(warehouse_id=asked(me, _int(q.get("warehouse"))), category=_text(q.get("category"), 100))
    with_zero = q.get("zero") == "1" and not below_min
    rows, cut = _stock_all(request, below_min=below_min, with_zero=with_zero, **f)
    if q.get("format") in EXPORTS:
        head = [Msg("Code"), Msg("Name"), Msg("Category"), Msg("UoM"), Msg("On stock"), Msg("Free"), Msg("Held"),
                Msg("col\x04Allocated"), Msg("Minimum"), Msg("To reorder")]
        return export_response(request, q.get("format"), export_name, head, [
            [r["sku"], r["name"], r["category"], r["uom"], _dec(r["on_hand"]), _dec(r["available"]), _dec(r["held"]),
             _dec(r["allocated"]), _dec(r["min_qty"]), _dec(r["to_order"])] for r in rows])
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        cats = c.column(f"SELECT DISTINCT category FROM {S}.item WHERE category IS NOT NULL AND is_active = %(t)s "
                        "ORDER BY category", {"t": True})
    params = {"warehouse": f["warehouse_id"], "category": f["category"], "zero": "1" if with_zero else None}
    return page(request, "stock.html", me, title=template_title, below_min=below_min, rows=rows[:PAGE],
                total=len(rows), cut=cut, whs=whs, cats=cats, f=params,
                csv_url=query_url(path, params, format="csv"))


@router.get("/stock")
def stock_page(request: Request):
    return _stock_page(request, False, "/web/stock", Msg("Stock"), Msg("stock"))


@router.get("/to-order")
def to_order_page(request: Request):
    return _stock_page(request, True, "/web/to-order", Msg("To reorder"), Msg("to-reorder"))


# ------------------------------------------------------------------ issues

@router.get("/issues")
def issues_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    group = q.get("group") if q.get("group") in GROUP_LABELS else "project"
    today = date.today()
    since = _date(q.get("since")) if "since" in q else today.replace(day=1)
    until = _date(q.get("until"))
    wh, project = asked(me, _int(q.get("warehouse"))), _text(q.get("project"), 20)
    r = api(RP.issues, request, group_by=group, since=since, until=until, warehouse_id=wh, project=project)
    rows = sorted(r["rows"], key=lambda x: (x["key"] is None, x["key"] or ""))
    if q.get("format") in EXPORTS:
        head = [GROUP_LABELS[group], Msg("Name"), Msg("Issues count"), Msg("Movements count")] + (
            [Msg("Quantity")] if group == "item" else [])
        return export_response(request, q.get("format"), Msg("issues-{group}", group=group), head, [
            [x["key"] or Msg("(none)"), x["name"], _dec(x["issues"]), _dec(x["movements"])]
            + ([_dec(x["qty"])] if group == "item" else []) for x in rows])
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        projects = c.all(f"SELECT code, name FROM {S}.project WHERE is_active = %(t)s ORDER BY code", {"t": True})
    params = {"group": group, "since": since.isoformat() if since else "",        # "" = from the start (not this month)
              "until": until.isoformat() if until else None, "warehouse": wh, "project": project}
    drill = {"kind": "issue", "since": since and params["since"], "until": params["until"], "warehouse": wh,
             "project": project}
    key = group if group != "category" else None      # link to issue movements (they do not filter by category)
    for x in rows:
        x["href"] = query_url("/web/movements", drill, **{key: x["key"]}) if key and x["key"] else None
    return page(request, "issues.html", me, rows=rows, groups=GROUP_LABELS,
                group=group, whs=whs, projects=projects, f=params,
                csv_url=query_url("/web/issues", params, format="csv"))


# ------------------------------------------------------------------ movements

TAG_MOVE = "tag_move"


def moves(c, f, tz, limit):
    """Stock movements and tag moves (tag_move) together, newest first by the filter f.

    Moving a tag is not a stock movement (it only changes the tag's parent, Z29), but it is work of a picker the
    supervisor wants to see. Each source is read by id descending and both are merged by time; the next page continues
    in each source from its last shown id (0 = source used up). The quantity of a tag move is the tag's content now.
    Returns (rows, cursor of the next page {"before", "before_tag"} or None)."""
    f = {**f, "tz": tz}
    kind, cur_m, cur_t = f.get("kind"), f.get("before"), f.get("before_tag")
    mrows = [] if kind == TAG_MOVE or cur_m == 0 else _stock_moves(c, f, limit)
    trows = [] if (kind and kind not in ("move", TAG_MOVE)) or f.get("project") or f.get("reason") or cur_t == 0 \
        else _tag_moves(c, f, limit)
    merged = sorted(mrows + trows, key=lambda r: (r.occurred_at, r.kind == TAG_MOVE, r.id), reverse=True)
    rows = merged[:limit]
    if len(merged) <= limit and len(mrows) < limit and len(trows) < limit:
        return rows, None

    def cursor(src, shown, cur):
        ids = [r.id for r in shown]
        if ids:
            return min(ids) if len(src) == limit or len(ids) < len(src) else 0
        return cur if src else 0
    return rows, {"before": cursor(mrows, [r for r in rows if r.kind != TAG_MOVE], cur_m),
                  "before_tag": cursor(trows, [r for r in rows if r.kind == TAG_MOVE], cur_t)}


def _tag_moves(c, f, limit):
    p, where = {"limit": limit}, []
    if f.get("item_id") is not None:
        where.append("tg.tag_item_id = %(i)s")
        p["i"] = f["item_id"]
    if f.get("location_id") is not None:
        inside = f"(SELECT x.id FROM {S}.location x WHERE x.id = %(l)s OR x.parent_id = %(l)s)"
        where.append(f"(t.tag_id IN {inside} OR t.from_parent_id IN {inside} OR t.to_parent_id IN {inside})")
        p["l"] = f["location_id"]
    if f.get("item"):
        p["c"] = raw_scan(f["item"])
        where.append(f"tg.tag_item_id IN (SELECT x.id FROM {S}.item x WHERE x.sku = %(c)s UNION "
                     f"SELECT b.item_id FROM {S}.item_barcode b WHERE b.barcode IN "
                     f"({in_list('bc', barcode_candidates(f['item']), p)}))")
    if f.get("location"):
        p["lc"] = scanned_code(f["location"])
        inside = (f"(SELECT x.id FROM {S}.location x WHERE x.code = %(lc)s UNION ALL SELECT x.id FROM {S}.location x "
                  f"JOIN {S}.location px ON px.id = x.parent_id WHERE px.code = %(lc)s)")
        where.append(f"(t.tag_id IN {inside} OR t.from_parent_id IN {inside} OR t.to_parent_id IN {inside})")
    for col, name in (("t.warehouse_id", "warehouse"), ("u.login", "user")):
        if f.get(name):
            where.append(f"{col} = %({name})s")
            p[name] = f[name]
    if not f.get("warehouse") and f.get("mine") is not None:            # B3.4: only the person's warehouses
        where.append(f"t.warehouse_id IN ({in_list('mine', sorted(f['mine']), p)})")
    if f.get("before_tag") is not None:
        where.append("t.id < %(before)s")
        p["before"] = f["before_tag"]
    _period(where, p, f, "t.moved_at")
    return c.all(f"""
SELECT {TOP[c.dialect]} t.id, t.moved_at AS occurred_at, t.warehouse_id, '{TAG_MOVE}' AS kind,
       (SELECT SUM(s.qty) FROM {S}.stock s WHERE s.location_id = t.tag_id) AS qty, NULL AS reason_code,
       'scan' AS entry_method, i.id AS item_id, i.sku, i.name AS item_name, i.uom,
       tg.id AS from_id, tg.code AS from_code, pf.code AS from_parent, tg.id AS to_id, tg.code AS to_code,
       pt.code AS to_parent, u.login, u.display_name, NULL AS project
  FROM {S}.tag_move t
  JOIN {S}.location tg ON tg.id = t.tag_id
  JOIN {S}.location pf ON pf.id = t.from_parent_id
  JOIN {S}.location pt ON pt.id = t.to_parent_id
  LEFT JOIN {S}.item i ON i.id = tg.tag_item_id
  LEFT JOIN {S}.app_user u ON u.id = t.user_id
 {('WHERE ' + ' AND '.join(where)) if where else ''}
 ORDER BY t.id DESC {LIMIT[c.dialect]}""", p)


def _period(where, p, f, col):
    tz = f.get("tz")
    if f.get("since"):
        where.append(f"{col} >= %(since)s")
        p["since"] = datetime(f["since"].year, f["since"].month, f["since"].day, tzinfo=tz)
    if f.get("until"):
        where.append(f"{col} < %(until)s")
        p["until"] = datetime(f["until"].year, f["until"].month, f["until"].day, tzinfo=tz) + timedelta(days=1)


def _stock_moves(c, f, limit):
    p, where = {"limit": limit}, []
    if f.get("item_id") is not None:
        where.append("m.item_id = %(i)s")
        p["i"] = f["item_id"]
    if f.get("location_id") is not None:
        inside = f"(SELECT x.id FROM {S}.location x WHERE x.id = %(l)s OR x.parent_id = %(l)s)"
        where.append(f"(m.from_location_id IN {inside} OR m.to_location_id IN {inside})")
        p["l"] = f["location_id"]
    if f.get("item"):
        p["c"] = raw_scan(f["item"])
        where.append(f"m.item_id IN (SELECT x.id FROM {S}.item x WHERE x.sku = %(c)s UNION "
                     f"SELECT b.item_id FROM {S}.item_barcode b WHERE b.barcode IN "
                     f"({in_list('bc', barcode_candidates(f['item']), p)}))")
    if f.get("location"):
        p["lc"] = scanned_code(f["location"])
        inside = (f"(SELECT x.id FROM {S}.location x WHERE x.code = %(lc)s UNION ALL SELECT x.id FROM {S}.location x "
                  f"JOIN {S}.location px ON px.id = x.parent_id WHERE px.code = %(lc)s)")
        where.append(f"(m.from_location_id IN {inside} OR m.to_location_id IN {inside})")
    if f.get("kind"):       # putaway is a move too (21.12.2026): the filter Move shows both
        if f["kind"] == "move":
            where.append("m.kind IN ('move', 'putaway')")
        else:
            where.append("m.kind = %(kind)s")
            p["kind"] = f["kind"]
    for col, name in (("m.warehouse_id", "warehouse"), ("u.login", "user"),
                      ("p.code", "project"), ("m.reason_code", "reason")):
        if f.get(name):
            where.append(f"{col} = %({name})s")
            p[name] = scanned_code(f[name]) if name == "project" else f[name]
    if not f.get("warehouse") and f.get("mine") is not None:            # B3.4: only the person's warehouses
        where.append(f"m.warehouse_id IN ({in_list('mine', sorted(f['mine']), p)})")
    if f.get("before") is not None:
        where.append("m.id < %(before)s")
        p["before"] = f["before"]
    _period(where, p, f, "m.occurred_at")
    return c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.occurred_at, m.warehouse_id, m.kind, m.qty, m.reason_code, m.entry_method,
       i.id AS item_id, i.sku, i.name AS item_name, i.uom,
       lf.id AS from_id, lf.code AS from_code, pf.code AS from_parent, lt.id AS to_id, lt.code AS to_code,
       pt.code AS to_parent, u.login, u.display_name, p.code AS project
  FROM {S}.stock_movement m
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id
  LEFT JOIN {S}.location pf ON pf.id = lf.parent_id
  LEFT JOIN {S}.location lt ON lt.id = m.to_location_id
  LEFT JOIN {S}.location pt ON pt.id = lt.parent_id
  LEFT JOIN {S}.app_user u ON u.id = m.user_id
  LEFT JOIN {S}.stock_issue si ON si.id = m.issue_id
  LEFT JOIN {S}.project p ON p.id = si.project_id
 {('WHERE ' + ' AND '.join(where)) if where else ''}
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", p)


def _where(r, side):
    code, parent = r[f"{side}_code"], r[f"{side}_parent"]
    return None if code is None else (f"{parent} › {code}" if parent else code)


@router.get("/movements")
def movements_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    f = dict(warehouse=asked(me, _int(q.get("warehouse"))), kind=q.get("kind") if q.get("kind") in KINDS else None,
             item=_text(q.get("item")), location=_text(q.get("location")), user=_text(q.get("user")),
             project=_text(q.get("project"), 20), reason=_text(q.get("reason"), 20),
             since=_date(q.get("since")), until=_date(q.get("until")))
    export = q.get("format") in EXPORTS
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        tz = zone_of(whs, f["warehouse"])
        page_at = {} if export else {"before": _int(q.get("before")), "before_tag": _int(q.get("before_tag"))}
        rows, more = moves(c, {**f, **page_at, "mine": scope(me)}, tz, EXPORT_MAX if export else MOVES_PAGE)
    params = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in f.items()}
    if export:
        head = [Msg("Time"), Msg("Kind"), Msg("Code"), Msg("Name"), Msg("Quantity"), Msg("UoM"), Msg("From"),
                Msg("To"), Msg("Reason"), Msg("Project"), Msg("Who"), Msg("Entry")]
        return export_response(request, q.get("format"), Msg("movements"), head, [
            [when(r.occurred_at, tz, True), KINDS.get(r.kind, r.kind), r.sku, r.item_name, _dec(r.qty), r.uom,
             _where(r, "from"), _where(r, "to"), r.reason_code, r.project, r.display_name,
             Msg("by hand") if r.entry_method == "manual" else Msg("scan")] for r in rows])
    return page(request, "movements.html", me, rows=rows, where=_where, tz=tz, whs=whs, f=params,
                older_url=query_url("/web/movements", params, **more) if more else None,
                csv_url=query_url("/web/movements", params, format="csv"))


# ------------------------------------------------------------------ search and detail

def _like(text):
    return "%" + text.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_").replace("[", "![") + "%"


@router.get("/search")
def search_page(request: Request, q: str = ""):
    me = current_user(request)
    if me is None:
        return to_login(request)
    text = q.strip()[:100]
    places, items = [], []
    if text:
        with request.app.state.db.connect() as c:
            p = {"c": scanned_code(text)}
            mine = wh_where(me, "l.warehouse_id", None, p)
            places = c.all(f"""
SELECT l.id, l.code, l.kind, l.warehouse_id, p.code AS parent_code, i.sku, i.name AS item_name
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE l.code = %(c)s {'AND ' + mine if mine else ''} ORDER BY l.warehouse_id, l.id""", p)
            p = {"p": _like(text), "limit": FOUND_MAX}
            exact = [r["item_id"] for r in api(RD.items, request, code=text)["rows"]]   # code or barcode
            also = f"OR i.id IN ({in_list('ex', exact, p)})" if exact else ""
            items = c.all(f"""
SELECT {TOP[c.dialect]} i.id, i.sku, i.name, i.category, i.uom, i.is_active FROM {S}.item i
 WHERE LOWER(i.sku) LIKE %(p)s ESCAPE '!' OR LOWER(i.name) LIKE %(p)s ESCAPE '!' {also}
 ORDER BY i.sku {LIMIT[c.dialect]}""", p)
        if len(places) + len(items) == 1:
            return RedirectResponse(f"/web/location/{places[0].id}" if places else f"/web/item/{items[0].id}", 303)
    return page(request, "search.html", me, q=text, places=places, items=items, cut=len(items) == FOUND_MAX)


def _stock_rows(request, **f):
    return api(RD.stock, request, limit=RD.MAX_LIMIT, **f)["rows"]


def _roll_sheet(c, wh):
    """One label of an item or a location: on the roll the warehouse prints on (label_sheet), else 62 × 40 mm."""
    s = setting(c, wh, "label_sheet") if wh is not None else None
    return s if s and s.startswith("roll_") else "roll_62x40"


@router.get("/item/{item_id}")
def item_page(request: Request, item_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return item_view(request, me, item_id)


def item_view(request, me, item_id, status=200, errors=None, form=None):
    """Item card; errors + form = unsaved pieces in a pack / critical (V-P3) with an error."""
    try:
        summary = api(RD.item_stock, request, item_id=item_id)
    except ApiError:
        return page(request, "notfound.html", me, status=404, what=Msg("Item {id} does not exist.", id=item_id))
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT category, min_qty, pack_qty, critical FROM {S}.item "
                   "WHERE id = %(i)s", {"i": item_id})
        own = c.scalar(f"SELECT COUNT(*) FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id "
                       "WHERE r.item_id = %(i)s AND e.adapter = %(n)s", {"i": item_id, "n": NO_ERP})
        codes = [f"{r.kind.upper()} {r.code}" for r in c.all(          # P3.3: OE, PLU, TecDoc … z ERP
            f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s ORDER BY kind, code", {"i": item_id})]
        whs = warehouses(c, me)
        tz = zone_of(whs, None)
        recent, more = moves(c, {"item_id": item_id, "mine": scope(me)}, tz, 50)
        roll = _roll_sheet(c, whs[0].id if whs else None)
    if form is None:
        form = {"pack_qty": "" if it.pack_qty is None else format(Decimal(str(it.pack_qty)).normalize(), "f"),
                "critical": "1" if it.critical else ""}
    return page(request, "item.html", me, status=status, item=summary, extra=it, codes=codes,
                stock=_stock_rows(request, item_id=item_id),
                whs={w.id: w for w in whs}, recent=recent, more=more, where=_where, tz=tz,
                editable=bool(own) and bool(request.state.who.roles & set(ROLES["save_item"])),
                errors=errors or [], form=form, step=str(uuid.uuid4()), roll=roll,
                done={"item_created": Msg("The item is created."), "item_saved": Msg("The item is saved."),
                      "handling_saved": Msg("Picking of the item is saved.")}.get(request.query_params.get("done")))


@router.get("/location/{location_id}")
def location_page(request: Request, location_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    with request.app.state.db.connect() as c:
        loc = c.one(f"""
SELECT l.id, l.code, l.kind, l.warehouse_id, l.is_active, l.parent_id, p.code AS parent_code, z.code AS zone_code,
       z.name AS zone_name, w.code AS warehouse_code, w.name AS warehouse_name, i.id AS item_id, i.sku,
       i.name AS item_name, ti.source AS imported_from, ti.imported_at
  FROM {S}.location l JOIN {S}.warehouse w ON w.id = l.warehouse_id
  LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.zone z ON z.id = l.zone_id
  LEFT JOIN {S}.item i ON i.id = l.tag_item_id
  LEFT JOIN {S}.tag_import ti ON ti.code = l.code AND l.kind = 'tag'
 WHERE l.id = %(l)s""", {"l": location_id})
        if loc is None or not own(me, loc.warehouse_id):
            return page(request, "notfound.html", me, status=404, what=Msg("Location {id} does not exist.", id=location_id))
        tz = zone_of(warehouses(c, me), loc.warehouse_id)
        recent, more = moves(c, {"location_id": location_id}, tz, 50)
        roll = _roll_sheet(c, loc.warehouse_id)
    return page(request, "location.html", me, loc=loc, is_tag=loc.kind == "tag", roll=roll,
                stock=_stock_rows(request, location_id=location_id),
                recent=recent, more=more, where=_where, tz=tz,
                done=request.query_params.get("done") == "location_saved" and Msg("The location is saved."))
