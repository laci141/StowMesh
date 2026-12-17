"""Prehľady na webe (W4): stav skladu s hodnotou, treba doobjednať, pohyby, výdaje podľa projektu, kategórie, dôvodu
alebo artikla, hľadanie nálepky, artikla alebo lokácie a export do CSV, ktoré otvorí Excel (bodkočiarka, desatinná
čiarka, UTF-8 s BOM).

Čísla berú tie isté funkcie ako API (/v1/reports, /v1/stock …), web nič nepočíta po svojom. Vlastný dopyt má iba
zoznam pohybov celého skladu (API ho číta len pre artikel alebo lokáciu): najnovšie prvé, po stránkach. Kto pohyb
urobil, vidia v API iba vedúci, kancelária a inventúra (K23) — do webu smú iba tie roly (a admin), preto ho web
ukazuje vždy. Čas sa zobrazuje v časovom pásme vybraného skladu, bez výberu v pásme prvého skladu.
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
from ..core import NO_ERP, S, barcode_candidates, in_list, raw_scan, scanned_code
from . import current_user, env, render, router, to_login, xlsx

PAGE = 1000            # riadkov na obrazovke
EXPORT_MAX = 50_000    # riadkov v CSV
MOVES_PAGE = 200
FOUND_MAX = 50

KINDS = {
    "receipt": "Príjem", "unreceive": "Zrušený príjem", "putaway": "Zaskladnenie", "move": "Presun",
    "tag": "Nálepka", "pick": "Vychystanie", "unpick": "Vrátenie z vychystania", "ship": "Expedícia",
    "count": "Inventúra", "hold": "Blokovanie", "release": "Uvoľnenie", "return": "Vrátenie",
    "opening": "Počiatočný stav", "issue": "Výdaj", "lend": "Výpožička", "lend_return": "Vrátenie výpožičky",
    "tag_return": "Naskladnenie späť", "tag_move": "Presun",
}
GROUP_LABELS = {"project": "Projekt", "category": "Kategória", "reason": "Dôvod", "item": "Artikel"}


# ------------------------------------------------------------------ pomocné

def api(fn, request, **kw):
    """Zavolá funkciu API priamo: chýbajúce parametre dostanú predvolenú hodnotu z Query(...), Depends = prihlásený."""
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


def num(v, places=None):
    """Číslo po slovensky: medzera medzi tisícami, desatinná čiarka; bez places bez koncových núl."""
    if v is None or v == "":
        return "—"
    d = Decimal(str(v))
    s = f"{d.normalize():,f}" if places is None else f"{d:,.{places}f}"
    return s.replace(",", "\u00a0").replace(".", ",")


def amount(totals):
    return " · ".join(f"{num(v, 2)} {cur}" for cur, v in sorted(totals.items())) or "—"


def when(v, tz, seconds=False):
    if v is None:
        return "—"
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(tz).strftime("%d.%m.%Y %H:%M:%S" if seconds else "%d.%m.%Y %H:%M")


env.filters.update(num=num, amount=amount, when=when)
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
    """Text do CSV: bunka začínajúca =, +, - alebo @ by sa v Exceli spustila ako vzorec."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _dec(v):
    return None if v in (None, "") else Decimal(str(v))


def _csvnum(v):
    return "" if v in (None, "") else format(Decimal(str(v)).normalize(), "f").replace(".", ",")


def csv_response(name, header, rows):
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{date.today():%Y%m%d}.csv"',
                             "Cache-Control": "no-store"})


EXPORTS = ("csv", "xlsx")


def export_response(fmt, name, header, rows):
    """P7: všetky riadky podľa filtra do CSV (bodkočiarka, desatinná čiarka) alebo XLSX (čísla ako čísla).
    rows = surové hodnoty: None prázdne, Decimal/int/float číslo, ostatné text."""
    if fmt == "xlsx":
        return Response(xlsx.workbook(name, header, rows),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}-{date.today():%Y%m%d}.xlsx"',
                                 "Cache-Control": "no-store"})
    return csv_response(name, header, [[_csvnum(v) if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
                                        else _cell(v) for v in r] for r in rows])


def query_url(path, params, **over):
    """Odkaz na tú istú stránku s inými parametrami (None a False sa vynechajú, "" ostane)."""
    q = {k: v for k, v in ({**params, **over}).items() if v is not None and v is not False}
    return path + ("?" + urlencode(q) if q else "")


def warehouses(c):
    return c.all(f"SELECT id, code, name, time_zone FROM {S}.warehouse ORDER BY id")


def zone_of(whs, warehouse_id):
    pick = next((w for w in whs if w.id == warehouse_id), whs[0] if whs else None)
    return ZoneInfo(pick.time_zone if pick is not None else "Europe/Bratislava")


def page(request, template, me, **ctx):
    return render(request, template, me=me, **ctx)


# ------------------------------------------------------------------ stav skladu a treba doobjednať

def _stock_all(request, **f):
    rows, totals, after = [], {}, None
    while True:
        r = api(RP.stock, request, after_id=after, **f)
        rows += r["rows"]
        for cur, v in r["value_totals"].items():
            totals[cur] = totals.get(cur, Decimal("0")) + Decimal(v)
        if r["next_after_id"] is None or len(rows) >= EXPORT_MAX:
            return sorted(rows, key=lambda x: x["sku"]), totals, r["next_after_id"] is not None
        after = r["next_after_id"]


def _stock_page(request, below_min, path, template_title, export_name):
    me = current_user(request)
    if me is None:
        return to_login(request)
    q = request.query_params
    f = dict(warehouse_id=_int(q.get("warehouse")), category=_text(q.get("category"), 100))
    with_zero = q.get("zero") == "1" and not below_min
    rows, totals, cut = _stock_all(request, below_min=below_min, with_zero=with_zero, **f)
    if q.get("format") in EXPORTS:
        head = ["Kód", "Názov", "Kategória", "MJ", "Na sklade", "Voľné", "Blokované", "Rezervované", "Minimum",
                "Doobjednať", "Nákupná cena", "Mena", "Hodnota"]
        return export_response(q.get("format"), export_name, head, [
            [r["sku"], r["name"], r["category"], r["uom"], _dec(r["on_hand"]), _dec(r["available"]), _dec(r["held"]),
             _dec(r["allocated"]), _dec(r["min_qty"]), _dec(r["to_order"]), _dec(r["purchase_price"]), r["currency"],
             _dec(r["value"])] for r in rows])
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
        cats = c.column(f"SELECT DISTINCT category FROM {S}.item WHERE category IS NOT NULL AND is_active = %(t)s "
                        "ORDER BY category", {"t": True})
    params = {"warehouse": f["warehouse_id"], "category": f["category"], "zero": "1" if with_zero else None}
    return page(request, "stock.html", me, title=template_title, below_min=below_min, rows=rows[:PAGE],
                total=len(rows), cut=cut, totals=totals, whs=whs, cats=cats, f=params,
                csv_url=query_url(path, params, format="csv"))


@router.get("/stock")
def stock_page(request: Request):
    return _stock_page(request, False, "/web/stock", "Stav skladu", "stav-skladu")


@router.get("/to-order")
def to_order_page(request: Request):
    return _stock_page(request, True, "/web/to-order", "Treba doobjednať", "treba-doobjednat")


# ------------------------------------------------------------------ výdaje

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
    wh, project = _int(q.get("warehouse")), _text(q.get("project"), 20)
    r = api(RP.issues, request, group_by=group, since=since, until=until, warehouse_id=wh, project=project)
    rows = sorted(r["rows"], key=lambda x: (x["key"] is None, x["key"] or ""))
    currencies = sorted({cur for x in rows for cur in x["cost"]})
    totals = {cur: sum((Decimal(x["cost"][cur]) for x in rows if cur in x["cost"]), Decimal("0")) for cur in currencies}
    if q.get("format") in EXPORTS:
        head = [GROUP_LABELS[group], "Názov", "Výdajov", "Pohybov", "Bez ceny"] + [f"Náklady {c}" for c in currencies]
        return export_response(q.get("format"), f"vydaje-{group}", head, [
            [x["key"] or "(bez)", x["name"], _dec(x["issues"]), _dec(x["movements"]), _dec(x["without_price"])]
            + [_dec(x["cost"].get(cur)) for cur in currencies] for x in rows])
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
        projects = c.all(f"SELECT code, name FROM {S}.project WHERE is_active = %(t)s ORDER BY code", {"t": True})
    params = {"group": group, "since": since.isoformat() if since else "",        # "" = od začiatku (nie tento mesiac)
              "until": until.isoformat() if until else None, "warehouse": wh, "project": project}
    drill = {"kind": "issue", "since": since and params["since"], "until": params["until"], "warehouse": wh,
             "project": project}
    key = group if group != "category" else None      # preklik na pohyby výdaja (kategóriu pohyby nefiltrujú)
    for x in rows:
        x["href"] = query_url("/web/movements", drill, **{key: x["key"]}) if key and x["key"] else None
    return page(request, "issues.html", me, rows=rows, currencies=currencies, totals=totals, groups=GROUP_LABELS,
                group=group, whs=whs, projects=projects, f=params,
                csv_url=query_url("/web/issues", params, format="csv"))


# ------------------------------------------------------------------ pohyby

TAG_MOVE = "tag_move"


def moves(c, f, tz, limit):
    """Pohyby zásoby a preloženia nálepok (tag_move) spolu, od najnovších podľa filtra f.

    Preloženie nálepky nie je pohyb zásoby (mení iba rodiča nálepky, Z29), ale je to práca skladníka, ktorú vedúci
    chce vidieť. Každý zdroj sa číta po id zostupne a obe sa zlúčia podľa času; ďalšia stránka pokračuje v každom
    zdroji od jeho posledného zobrazeného id (0 = zdroj je vyčerpaný). Množstvo pri preložení je súčasný obsah nálepky.
    Vráti (riadky, kurzor ďalšej stránky {"before", "before_tag"} alebo None)."""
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
    if f.get("before_tag") is not None:
        where.append("t.id < %(before)s")
        p["before"] = f["before_tag"]
    _period(where, p, f, "t.moved_at")
    return c.all(f"""
SELECT {TOP[c.dialect]} t.id, t.moved_at AS occurred_at, t.warehouse_id, '{TAG_MOVE}' AS kind,
       (SELECT SUM(s.qty) FROM {S}.stock s WHERE s.location_id = t.tag_id) AS qty, NULL AS reason_code,
       'scan' AS entry_method, NULL AS unit_price, NULL AS currency, i.id AS item_id, i.sku, i.name AS item_name, i.uom,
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
    for col, name in (("m.warehouse_id", "warehouse"), ("m.kind", "kind"), ("u.login", "user"),
                      ("p.code", "project"), ("m.reason_code", "reason")):
        if f.get(name):
            where.append(f"{col} = %({name})s")
            p[name] = scanned_code(f[name]) if name == "project" else f[name]
    if f.get("before") is not None:
        where.append("m.id < %(before)s")
        p["before"] = f["before"]
    _period(where, p, f, "m.occurred_at")
    return c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.occurred_at, m.warehouse_id, m.kind, m.qty, m.reason_code, m.entry_method,
       m.unit_price, m.currency, i.id AS item_id, i.sku, i.name AS item_name, i.uom,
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
    f = dict(warehouse=_int(q.get("warehouse")), kind=q.get("kind") if q.get("kind") in KINDS else None,
             item=_text(q.get("item")), location=_text(q.get("location")), user=_text(q.get("user")),
             project=_text(q.get("project"), 20), reason=_text(q.get("reason"), 20),
             since=_date(q.get("since")), until=_date(q.get("until")))
    export = q.get("format") in EXPORTS
    with request.app.state.db.connect() as c:
        whs = warehouses(c)
        tz = zone_of(whs, f["warehouse"])
        page_at = {} if export else {"before": _int(q.get("before")), "before_tag": _int(q.get("before_tag"))}
        rows, more = moves(c, {**f, **page_at}, tz, EXPORT_MAX if export else MOVES_PAGE)
    params = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in f.items()}
    if export:
        head = ["Čas", "Druh", "Kód", "Názov", "Množstvo", "MJ", "Odkiaľ", "Kam", "Dôvod", "Projekt", "Kto", "Zadanie"]
        return export_response(q.get("format"), "pohyby", head, [
            [when(r.occurred_at, tz, True), KINDS.get(r.kind, r.kind), r.sku, r.item_name, _dec(r.qty), r.uom,
             _where(r, "from"), _where(r, "to"), r.reason_code, r.project, r.display_name,
             "ručne" if r.entry_method == "manual" else "sken"] for r in rows])
    return page(request, "movements.html", me, rows=rows, where=_where, tz=tz, whs=whs, f=params,
                older_url=query_url("/web/movements", params, **more) if more else None,
                csv_url=query_url("/web/movements", params, format="csv"))


# ------------------------------------------------------------------ hľadanie a detail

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
            places = c.all(f"""
SELECT l.id, l.code, l.kind, l.warehouse_id, p.code AS parent_code, i.sku, i.name AS item_name
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE l.code = %(c)s ORDER BY l.warehouse_id, l.id""", {"c": scanned_code(text)})
            p = {"p": _like(text), "limit": FOUND_MAX}
            exact = [r["item_id"] for r in api(RD.items, request, code=text)["rows"]]   # kód alebo čiarový kód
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


@router.get("/item/{item_id}")
def item_page(request: Request, item_id: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return item_view(request, me, item_id)


def item_view(request, me, item_id, status=200, errors=None, form=None):
    """Karta artikla; errors + form = neuložené kusy v balení / kritická (V-P3) s chybou."""
    try:
        summary = api(RD.item_stock, request, item_id=item_id)
    except ApiError:
        return page(request, "notfound.html", me, status=404, what=f"Artikel {item_id} neexistuje.")
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT category, min_qty, purchase_price, currency, pack_qty, critical FROM {S}.item "
                   "WHERE id = %(i)s", {"i": item_id})
        own = c.scalar(f"SELECT COUNT(*) FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id "
                       "WHERE r.item_id = %(i)s AND e.adapter = %(n)s", {"i": item_id, "n": NO_ERP})
        codes = [f"{r.kind.upper()} {r.code}" for r in c.all(          # P3.3: OE, PLU, TecDoc … z ERP
            f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s ORDER BY kind, code", {"i": item_id})]
        whs = warehouses(c)
        tz = zone_of(whs, None)
        recent, more = moves(c, {"item_id": item_id}, tz, 50)
    if form is None:
        form = {"pack_qty": "" if it.pack_qty is None else format(Decimal(str(it.pack_qty)).normalize(), "f"),
                "critical": "1" if it.critical else ""}
    return page(request, "item.html", me, status=status, item=summary, extra=it, codes=codes,
                stock=_stock_rows(request, item_id=item_id),
                whs={w.id: w for w in whs}, recent=recent, more=more, where=_where, tz=tz,
                editable=bool(own) and bool(request.state.who.roles & set(ROLES["save_item"])),
                errors=errors or [], form=form, step=str(uuid.uuid4()),
                done={"item_created": "Artikel je založený.", "item_saved": "Artikel je uložený.",
                      "handling_saved": "Vychystávanie artikla je uložené."}.get(request.query_params.get("done")))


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
        if loc is None:
            return page(request, "notfound.html", me, status=404, what=f"Lokácia {location_id} neexistuje.")
        tz = zone_of(warehouses(c), loc.warehouse_id)
        recent, more = moves(c, {"location_id": location_id}, tz, 50)
    return page(request, "location.html", me, loc=loc, is_tag=loc.kind == "tag",
                stock=_stock_rows(request, location_id=location_id),
                recent=recent, more=more, where=_where, tz=tz)
