"""Orders and waves on the web (W5): a manual order in a warehouse without ERP, an ERP order read-only, allocation,
a wave from selected orders, release, return and cancellation, permissions and repeated form submission."""
import re
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api.auth import set_pin
from stowmesh.domain import _insert
from stowmesh.i18n import tr
from stowmesh.web.orders import parse_lines
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def wo(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.local = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
        w.vedko = _insert(c, "app_user", dict(login="web_vedko", display_name="Vedúci Web"))
        _insert(c, "user_role", dict(user_id=w.vedko, role="supervisor"), returning=False)
    set_pin(w.db, "web_vedko", "112233")

    def save(**kw):
        return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.local, **kw)["item_id"]
    w.lano = save(sku="LANO-12", name="Lano 12 mm", barcodes=["8590000000017"])
    w.senzor = save(sku="SENZ", name="Senzor")
    w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
        {"item_id": w.lano, "qty": 100, "location_id": w.a1}, {"item_id": w.senzor, "qty": 5, "location_id": w.a2}])
    w.received_stock("X100", 10, to=w.a3)
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def csrf(w, client=None):
    return (client or w.c).cookies.get("sm_csrf")


def step_of(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def orders_of(w, erp):
    with w.db.connect() as c:
        return c.all(f"SELECT id, erp_doc_no, status, wave_id, customer_ref, priority FROM {S}.outbound_order "
                     "WHERE erp_system_id = %(e)s ORDER BY id", {"e": erp})


def new_order(w, lines, **extra):
    r = w.c.get("/web/orders-new")
    assert r.status_code == 200
    form = {"csrf": csrf(w), "step": step_of(r.text), "lines": lines, "allocate": "1"} | extra
    return form, w.c.post("/web/orders-new", data=form)


def test_parse_lines():
    rows, errors = parse_lines("LANO-12 5\n\nSENZ;1,5\nKÓD S MEDZEROU\t2\nZLE\nX abc\nY -1\nZ 0.0001")
    assert [(c, q) for _, c, q in rows] == [("LANO-12", Decimal("5")), ("SENZ", Decimal("1.5")),
                                            ("KÓD S MEDZEROU", Decimal("2"))]
    assert len(errors) == 4 and tr(errors[0], "sk").startswith("Riadok 5: chýba množstvo")


def test_manual_order_validation(wo):
    _, r = new_order(wo, "LANO-12 5\nNEZNAMY 2")
    assert r.status_code == 400 and "neznámy kód artikla „NEZNAMY“" in r.text
    _, r = new_order(wo, "")
    assert r.status_code == 400
    r = wo.c.post("/web/orders-new", data={"lines": "LANO-12 1"})                    # bez CSRF
    assert r.status_code == 400 and "Formulár vypršal" in r.text
    assert orders_of(wo, wo.local) == []


def test_english_browser_gets_english_pages(wo):
    """The office web in the language of the person: the user's language, else the browser's (Accept-Language)."""
    c = TestClient(wo.web.app, follow_redirects=False, headers={"Accept-Language": "en-GB,en;q=0.9"})
    r = wo.web.login(c, "web_kancel", "000000")
    assert r.status_code == 401 and "Wrong name or PIN." in r.text and '<html lang="en"' in r.text
    assert wo.web.login(c, "web_kancel", "246810").status_code == 303
    r = c.get("/web/orders")
    assert r.status_code == 200 and "No orders for this selection." in r.text and "Výdajky" not in r.text
    r = c.get("/web/orders-new")
    form = {"csrf": csrf(wo, c), "step": step_of(r.text), "lines": "LANO-12 5\nNEZNAMY 2"}
    r = c.post("/web/orders-new", data=form)
    assert r.status_code == 400 and "Line 2: unknown item code “NEZNAMY”" in r.text and "Create the order" in r.text
    with wo.db.begin() as x:
        x.execute(f"UPDATE {S}.app_user SET lang = 'sk' WHERE login = 'web_kancel'")
    try:
        r = c.get("/web/orders-new")
        assert '<html lang="sk"' in r.text and "Založiť výdajku" in r.text
    finally:
        with wo.db.begin() as x:
            x.execute(f"UPDATE {S}.app_user SET lang = NULL WHERE login = 'web_kancel'")
    assert orders_of(wo, wo.local) == []


def test_manual_order_created_once_and_allocated(wo):
    form, r = new_order(wo, "lano-12 5\n8590000000017;2,5\nSENZ 1", customer="Hala Senec", priority="80",
                        due=(datetime.now().date() + timedelta(days=7)).isoformat())
    assert r.status_code == 303 and r.headers["location"].endswith("?done=created")
    rows = orders_of(wo, wo.local)
    assert len(rows) == 1 and re.fullmatch(r"V\d{6}-001", rows[0].erp_doc_no)
    assert (rows[0].status, rows[0].customer_ref, rows[0].priority) == ("allocated", "Hala Senec", 80)
    again = wo.c.post("/web/orders-new", data=form)                                  # the same submission again
    assert again.headers["location"] == r.headers["location"] and len(orders_of(wo, wo.local)) == 1
    page = wo.c.get(r.headers["location"])
    assert "Výdajka je založená" in page.text and "Ručná výdajka" in page.text and "Zrušiť výdajku" in page.text
    assert page.text.count("/web/item/%d" % wo.lano) == 2 and "2,5" in page.text      # second line via barcode
    wo.order = rows[0].id


def test_wave_from_selected_orders(wo):
    r = wo.c.get("/web/orders", params={"view": "pool"})
    assert f'name="order_id" value="{wo.order}"' in r.text and "Zostaviť vlnu" in r.text
    r = wo.c.post("/web/waves", data={"csrf": csrf(wo), "step": step_of(r.text), "order_id": [str(wo.order)],
                                      "release": "1", "back": "/web/orders?view=pool"})
    assert r.status_code == 303 and r.headers["location"].endswith("?done=released")
    wid = int(r.headers["location"].split("/")[-1].split("?")[0])
    page = wo.c.get(r.headers["location"])
    assert "Uvoľnená" in page.text and 'http-equiv="refresh"' in page.text and "Vrátiť" in page.text
    with wo.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s", {"w": wid}) >= 1
    r = wo.c.post(f"/web/waves/{wid}", data={"csrf": csrf(wo), "step": step_of(page.text), "action": "unrelease"})
    assert r.headers["location"].endswith("?done=unreleased")
    page = wo.c.get(f"/web/waves/{wid}")
    assert "Uvoľniť skladníkom" in page.text and "Zrušiť vlnu" in page.text
    r = wo.c.post(f"/web/waves/{wid}", data={"csrf": csrf(wo), "step": step_of(page.text), "action": "cancel",
                                             "reason": "skúška"})
    assert r.headers["location"].endswith("?done=wave_cancelled")
    o = orders_of(wo, wo.local)[0]
    assert (o.status, o.wave_id) == ("allocated", None)                               # back in the pool
    assert "Zrušená" in wo.c.get("/web/waves").text


def test_wave_refuses_unallocated(wo):
    oid = wo.do("create_outbound_order", ctx=wo.clerk_ctx, warehouse_id=wo.wh, erp_system_id=wo.erp,
                erp_doc_id="ERP-W5-1", erp_doc_no="ERP-W5-1", lines=[("1", "X100", 2)])["order_id"]
    r = wo.c.get("/web/orders")
    r = wo.c.post("/web/waves", data={"csrf": csrf(wo), "step": step_of(r.text), "order_id": [str(oid)]})
    assert r.status_code == 409 and "rezervované výdajky" in r.text
    r = wo.c.post("/web/orders/allocate", data={"csrf": csrf(wo), "order_id": [str(oid)], "back": "/web/orders"})
    assert r.headers["location"] == "/web/orders?done=allocated"
    assert orders_of(wo, wo.erp)[-1].status == "allocated"
    wo.erp_order = oid
    for path in ("/web/orders/allocate", "/web/waves"):                     # nothing w/o CSRF, back only to /web/orders
        r = wo.c.post(path, data={"csrf": "zle", "order_id": [str(oid)], "back": "https://evil.example/web/orders"})
        assert r.status_code == 400 and "Formulár vypršal" in r.text and 'href="/web/orders"' in r.text
        assert "evil.example" not in r.text
    assert orders_of(wo, wo.erp)[-1].wave_id is None


def test_p9_1_priority_on_web(wo):
    """P9.1: the office changes priority of ERP orders too; detail shows who/when, nothing w/o CSRF, not off-list."""
    page = wo.c.get(f"/web/orders/{wo.erp_order}")
    assert "Zmeniť prioritu" in page.text and "z dokladu" in page.text
    r = wo.c.post(f"/web/orders/{wo.erp_order}", data={"csrf": csrf(wo), "step": step_of(page.text),
                                                       "action": "priority", "priority": "77"})
    assert r.status_code == 409 and "Vyberte prioritu" in r.text
    r = wo.c.post(f"/web/orders/{wo.erp_order}", data={"csrf": "zle", "step": step_of(page.text),
                                                       "action": "priority", "priority": "80"})
    assert r.status_code == 400 and orders_of(wo, wo.erp)[-1].priority == 50
    r = wo.c.post(f"/web/orders/{wo.erp_order}", data={"csrf": csrf(wo), "step": step_of(page.text),
                                                       "action": "priority", "priority": "80"})
    assert r.headers["location"].endswith("?done=priority")
    assert orders_of(wo, wo.erp)[-1].priority == 80
    page = wo.c.get(r.headers["location"])
    assert "Priorita je zmenená" in page.text and "Vysoká" in page.text and "ručná — zmenil " in page.text
    # P9.6: cancelling a manual priority restores the document priority; the button is only on a manual one
    r = wo.c.post(f"/web/orders/{wo.erp_order}", data={"csrf": csrf(wo), "step": step_of(page.text),
                                                       "action": "priority_clear"})
    assert r.headers["location"].endswith("?done=priority_clear")
    assert orders_of(wo, wo.erp)[-1].priority == 50
    page = wo.c.get(r.headers["location"])
    assert "Ručná priorita je zrušená" in page.text and "z dokladu" in page.text
    assert "Zrušiť ručnú prioritu" not in page.text


def _sheet(body):
    """Cells of the first .xlsx sheet: [[value…]…] — text as str, number as float."""
    import io
    import zipfile
    from xml.etree import ElementTree as ET
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    z = zipfile.ZipFile(io.BytesIO(body))
    assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/styles.xml"} <= set(z.namelist())
    ET.fromstring(z.read("xl/workbook.xml"))
    out = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iterfind(".//s:row", ns):
        cells = []
        for cell in row.iterfind("s:c", ns):
            t = cell.find("s:is/s:t", ns)
            cells.append(t.text if t is not None else float(cell.find("s:v", ns).text))
        out.append(cells)
    return out


def test_p6_p7_orders_filters_and_export(wo):
    """P6.1 filters period and worker, P6.2 (WMS part) when it arrived, worker and status, P6.4 large list, P7 export
    of all rows by filter to Excel and CSV."""
    from stowmesh.web.orders import LIST_MAX
    assert LIST_MAX >= 1200
    page = wo.c.get("/web/orders", params={"view": "all"})
    assert "Stiahnuť Excel" in page.text and "Prišla" in page.text and "Skladník" in page.text
    r = wo.c.get("/web/orders", params={"view": "all", "erp": wo.erp, "format": "xlsx"})
    assert r.status_code == 200 and r.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    rows = _sheet(r.content)
    assert rows[0][:4] == ["Číslo", "Zdroj", "Odberateľ", "Prišlo"]
    mine = [x for x in rows[1:] if x[0] == "ERP-W5-1"]
    assert len(mine) == 1 and 2.0 in mine[0]                                         # ordered as a number
    csv = wo.c.get("/web/orders", params={"view": "all", "erp": wo.erp, "format": "csv"}).content.decode("utf-8-sig")
    assert csv.splitlines()[0].startswith("Číslo;Zdroj;Odberateľ;Prišlo") and "ERP-W5-1" in csv
    future = wo.c.get("/web/orders", params={"view": "all", "since": "2099-01-01", "format": "xlsx"})
    assert len(_sheet(future.content)) == 1                                         # header only
    from stowmesh.core import S
    from stowmesh.web.reports import zone_of
    with wo.db.connect() as c:                       # the filter takes days of the warehouse, not of the test machine
        today = datetime.now(zone_of(c.all(f"SELECT id, time_zone FROM {S}.warehouse ORDER BY id"), None)).date().isoformat()
    assert "ERP-W5-1" in wo.c.get("/web/orders", params={"view": "all", "since": today, "until": today}).text
    with wo.db.connect() as c:
        nobody = c.scalar(f"SELECT MAX(id) FROM {S}.app_user") + 1
    assert "ERP-W5-1" not in wo.c.get("/web/orders", params={"view": "all", "picker": nobody}).text


def test_p7_stock_and_movements_xlsx(wo):
    for path in ("/web/stock", "/web/movements", "/web/issues"):
        page = wo.c.get(path)
        assert "Stiahnuť Excel" in page.text or path == "/web/issues", path
        r = wo.c.get(path, params={"format": "xlsx"})
        assert r.status_code == 200 and r.headers["content-disposition"].endswith('.xlsx"'), path
        assert _sheet(r.content)[0], path
    rows = _sheet(wo.c.get("/web/stock", params={"format": "xlsx"}).content)
    lano = next(x for x in rows if x[0] == "LANO-12")
    assert isinstance(lano[4], float)                                               # in stock = number


def test_erp_order_read_only(wo):
    page = wo.c.get(f"/web/orders/{wo.erp_order}")
    assert "Výdajka z ERP ERP" in page.text and "Zrušiť výdajku" not in page.text
    r = wo.c.post(f"/web/orders/{wo.erp_order}", data={"csrf": csrf(wo), "step": step_of(page.text),
                                                       "action": "cancel", "reason": "x"})
    assert r.status_code == 409 and "ruší ERP" in r.text
    assert orders_of(wo, wo.erp)[-1].status == "allocated"
    wo.do("cancel_order", ctx=wo.boss_ctx, order_id=wo.erp_order, reason="koniec testu")


def test_cancel_manual_order(wo):
    page = wo.c.get(f"/web/orders/{wo.order}")
    r = wo.c.post(f"/web/orders/{wo.order}", data={"csrf": csrf(wo), "step": step_of(page.text), "action": "cancel",
                                                   "reason": ""})
    assert r.status_code == 409 and "dôvod" in r.text
    r = wo.c.post(f"/web/orders/{wo.order}", data={"csrf": csrf(wo), "step": step_of(page.text), "action": "cancel",
                                                   "reason": "zákazník nechce"})
    assert r.headers["location"].endswith("?done=cancelled")
    assert orders_of(wo, wo.local)[0].status == "cancelled"
    assert wo.stock(wo.a1, wo.lano)[1] == 0                                            # allocation released


def test_supervisor_no_manual_order(wo):
    c = wo.web.client()
    assert wo.web.login(c, "web_vedko", "112233").status_code == 303
    r = c.get("/web/orders-new")
    assert "Ručnú výdajku zakladá kancelária" in r.text
    r = c.post("/web/orders-new", data={"csrf": csrf(wo, c), "step": step_of(wo.c.get("/web/orders-new").text),
                                        "lines": "SENZ 1"})
    assert r.status_code == 400 and "zakladá kancelária" in r.text                    # create_outbound_order command
    assert "Nová výdajka" not in c.get("/web/orders").text
    assert len(orders_of(wo, wo.local)) == 1


def test_pages_need_login(wo):
    c = wo.web.client()
    for path in ("/web/orders", "/web/orders-new", f"/web/orders/{wo.order}", "/web/waves", "/web/waves/1"):
        assert c.get(path).status_code == 303, path
    assert c.post("/web/waves", data={}).status_code == 303
