"""Reports on the web (W4): stock status, to reorder, issues, movements, search, item and location detail, CSV."""
import csv
import io
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stowmesh.domain import _insert
from stowmesh.web import reports as WR
from tests.test_web import SK, Web

S = "stowmesh"


@pytest.fixture(scope="module")
def rw(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt", project_required=True)
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-1", name="Hala Senec")
    w.set("issue_unannounced", 1)

    def save(**kw):
        return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=none, **kw)["item_id"]
    w.senzor = save(sku="SENZ", name="Senzor", category="Elektro", min_qty=5, tag_tracked=True)
    w.lano = save(sku="LANO", name="Lano 12 mm", category="Spojovací", min_qty=100)
    w.vzorec = save(sku="VZ-1", name="=HYPERLINK(\"x\")", category="Spojovací")
    got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
        {"item_id": w.senzor, "qty": 3, "location_id": w.a1},
        {"item_id": w.lano, "qty": 1200, "location_id": w.a2},
        {"item_id": w.vzorec, "qty": 1, "location_id": w.a3}])
    w.tag = got["lines"][0]["stock"][0]["tag_code"]
    with w.db.connect() as c:
        w.tag_id = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": w.tag})
    for item, qty, loc in ((w.senzor, 1, w.tag_id), (w.lano, 1150, w.a2)):
        w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ", project="HALA-1",
             issue_lines=[{"location_id": loc, "item_id": item, "qty": qty}])
    web = Web(w)
    w.c = web.client()
    assert web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def ok(w, path, **params):
    r = w.c.get(path, params=params)
    assert r.status_code == 200, r.text
    return r


def table(resp):
    """CSV from the response: BOM, semicolon."""
    assert resp.headers["content-type"].startswith("text/csv") and resp.content.startswith(b"\xef\xbb\xbf")
    assert "attachment" in resp.headers["content-disposition"]
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig")), delimiter=";"))


def test_pages_need_login(rw):
    c = TestClient(rw.c.app, follow_redirects=False, headers=SK)
    for path in ("/web/stock", "/web/to-order", "/web/issues", "/web/movements", "/web/search?q=x",
                 f"/web/item/{rw.lano}", f"/web/location/{rw.a1}"):
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/web/login?next=/web/"), path


def test_stock_page_and_csv(rw):
    r = ok(rw, "/web/stock")
    assert "SENZ" in r.text and "LANO" in r.text and "EUR" not in r.text and "Hodnota" not in r.text   # Z85
    rows = table(ok(rw, "/web/stock", category="Spojovací", format="csv"))
    assert rows[0][:3] == ["Kód", "Názov", "Kategória"]
    by = {x[0]: x for x in rows[1:]}
    assert set(by) == {"LANO", "VZ-1"} and by["LANO"][4] == "50" and len(rows[0]) == 10
    assert by["VZ-1"][1] == "'=HYPERLINK(\"x\")"                                 # the formula does not run in Excel


def test_to_order(rw):
    r = ok(rw, "/web/to-order")
    assert "Treba doobjednať" in r.text and "SENZ" in r.text and "LANO" in r.text and "VZ-1" not in r.text
    by = {x[0]: x for x in table(ok(rw, "/web/to-order", format="csv"))[1:]}
    assert (by["SENZ"][9], by["LANO"][9]) == ("3", "50")                        # minimum − free


def test_issues_by_project_and_item(rw):
    r = ok(rw, "/web/issues", since="")
    assert "HALA-1" in r.text and "Náklady" not in r.text
    assert "/web/movements?kind=issue" in r.text and "project=HALA-1" in r.text
    assert 'href="/web/issues?group=project&amp;since=&amp;format=csv"' in r.text   # CSV for the same period
    rows = table(ok(rw, "/web/issues", group="item", since="", format="csv"))
    assert rows[0] == ["Artikel", "Názov", "Výdajov", "Pohybov", "Množstvo"]
    assert {x[0]: x[4] for x in rows[1:]} == {"LANO": "1150", "SENZ": "1"}
    assert "Za toto obdobie nie sú žiadne výdaje" in ok(rw, "/web/issues", since="2099-01-01").text


def test_movements_filters_and_paging(rw):
    r = ok(rw, "/web/movements", kind="issue", project="hala-1")
    assert r.text.count("<tr class=\"hover:bg-surface align-top\">") == 2 and "Vedúci" in r.text
    r = ok(rw, "/web/movements", location=rw.tag)                               # tag: receipt and issue
    assert "Výdaj" in r.text and "Príjem" in r.text
    assert "Žiadne pohyby" in ok(rw, "/web/movements", user="nikto").text
    rows = table(ok(rw, "/web/movements", item="LANO", format="csv"))
    assert [x[1] for x in rows[1:]] == ["Výdaj", "Príjem"] and rows[1][4] == "1150"
    with rw.db.connect() as c:
        total = c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement")
        first, more = WR.moves(c, {}, WR.ZoneInfo("Europe/Bratislava"), 2)
    assert len(first) == 2 and more == {"before": first[-1].id, "before_tag": 0}   # full page; no tags
    r = ok(rw, "/web/movements", **more)
    assert r.text.count("<tr class=\"hover:bg-surface align-top\">") == total - 2 and "Staršie" not in r.text


def test_search_and_details(rw):
    r = rw.c.get("/web/search", params={"q": rw.tag.lower()})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/location/{rw.tag_id}")
    r = rw.c.get("/web/search", params={"q": "lano 12"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/item/{rw.lano}")
    r = ok(rw, "/web/search", q="n")                                            # Senzor, Lano … more matches
    assert "SENZ" in r.text and "LANO" in r.text and "<h2" in r.text
    assert "Nič sa nenašlo" in ok(rw, "/web/search", q="100%_[x").text
    r = ok(rw, f"/web/item/{rw.lano}")
    assert "Lano 12 mm" in r.text and "Spojovací" in r.text and "A-02" in r.text and "Výdaj" in r.text
    r = ok(rw, f"/web/location/{rw.tag_id}")
    assert "Nálepka " + rw.tag in r.text and "SENZ" in r.text and "A-01" in r.text
    r = ok(rw, f"/web/location/{rw.a2}")
    assert "Lokácia A-02" in r.text and "LANO" in r.text
    assert rw.c.get("/web/item/999999").status_code == 404
    assert rw.c.get("/web/location/999999").status_code == 404


def test_number_format():
    from stowmesh.web import _LANG
    assert WR.num("1200.000") == "1,200" and WR.num("1.500") == "1.5" and WR.num("1925", 2) == "1,925.00"
    token = _LANG.set("sk")                         # the page is rendered in Slovak
    try:
        assert WR.num("1200.000") == "1\u00a0200" and WR.num("1.500") == "1,5" and WR.num("100") == "100"
        assert WR.num("1925", 2) == "1\u00a0925,00" and WR.num(None) == "—"
    finally:
        _LANG.reset(token)
    assert WR._csvnum("1200.000") == "1200" and WR._cell("-1") == "'-1" and WR._cell("Lano") == "Lano"


def test_template_classes_exist_in_css():
    """The web has compiled CSS from Dochádzka — a class missing in it would silently not display."""
    web = Path(WR.__file__).parent
    css = (web / "static" / "app.css").read_text(encoding="utf-8")
    known = {re.sub(r"\\(.)", r"\1", s) for s in re.findall(r"\.((?:[\w-]|\\.)+)", css)}
    missing = set()
    for t in (web / "templates").glob("*.html"):
        text = t.read_text(encoding="utf-8")
        own = {s for block in re.findall(r"<style>(.*?)</style>", text, re.S) for s in re.findall(r"\.([\w-]+)", block)}
        for attr in re.findall(r'class="([^"]*)"', text):
            attr = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", " ", attr)
            missing |= {f"{t.name}: {k}" for k in attr.split() if k not in known | own}
    assert not missing, sorted(missing)


def test_movements_show_tag_moves_newest_first(rw):
    """A worker relabelling a tag (the lead wants to see who scanned what and at what pace) is in movements with whom
    and when, merged with stock movements by time; paging goes through both sources without gaps or repeats."""
    rw.do("tag_move", tag_code=rw.tag, to_location_id=rw.a3)
    rw.do("tag_move", tag_code=rw.tag, to_location_id=rw.a1)
    with rw.db.connect() as c:
        total = c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement") + 2
    rows = table(ok(rw, "/web/movements", format="csv"))[1:]
    assert len(rows) == total
    assert [x[1] for x in rows[:2]] == ["Presun"] * 2 and rows[0][10] == "Jano"
    assert len(rows[0][0]) == 19                                                   # time with seconds
    assert (rows[0][6], rows[0][7]) == (f"A-03 › {rw.tag}", f"A-01 › {rw.tag}") and rows[0][2] == "SENZ"
    assert [x[0] for x in rows] == sorted((x[0] for x in rows), key=lambda s: (s[6:10], s[3:5], s[:2], s[11:]),
                                          reverse=True)
    r = ok(rw, "/web/movements", user="jano", kind="move")                     # the Move filter includes tags too
    assert r.text.count("<tr class=\"hover:bg-surface align-top\">") == 2 and '<option value="tag_move"' not in r.text
    cell = '<td class="px-3 py-2 whitespace-nowrap">Presun</td>'
    assert cell not in ok(rw, "/web/movements", kind="issue").text
    assert cell in ok(rw, f"/web/location/{rw.a3}").text                       # location and item detail
    assert cell in ok(rw, f"/web/item/{rw.senzor}").text
    tz, seen, f = WR.ZoneInfo("Europe/Bratislava"), [], {}
    with rw.db.connect() as c:
        while True:
            page, more = WR.moves(c, f, tz, 3)
            seen += [(r.kind == WR.TAG_MOVE, r.id) for r in page]
            if more is None:
                break
            f = more
    assert len(seen) == total and len(set(seen)) == total


def test_putaway_is_shown_and_filtered_as_a_move(rw):
    """Putaway is a move (21.12.2026): history names it Presun, the filter Move finds it, it has no own option."""
    with rw.db.connect() as c:
        stock = c.scalar(f"SELECT id FROM {S}.stock WHERE item_id = %(i)s AND location_id = %(l)s",
                         {"i": rw.lano, "l": rw.a2})
    rw.do("putaway", stock_id=stock, qty=1, to_location_id=rw.a3)
    with rw.db.connect() as c:                     # shelf -> shelf is a move (review v19 H3)
        assert c.scalar(f"SELECT kind FROM {S}.stock_movement WHERE id = (SELECT MAX(id) FROM {S}.stock_movement)"
                        ) == "move"
    rows = table(ok(rw, "/web/movements", format="csv", item="LANO", kind="move"))[1:]
    assert [(x[1], x[4], x[6], x[7]) for x in rows] == [("Presun", "1", "A-02", "A-03")]
    page = ok(rw, "/web/movements").text
    assert "Zaskladnenie" not in page and '<option value="putaway"' not in page
