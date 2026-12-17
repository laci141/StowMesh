"""Výdajky a vlny na webe (W5): ručná výdajka v sklade bez ERP, výdajka z ERP iba na čítanie, rezervovanie,
vlna z vybraných výdajok, uvoľnenie, vrátenie a zrušenie, oprávnenia a opakované odoslanie formulára."""
import re
from decimal import Decimal

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.domain import _insert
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
    assert len(errors) == 4 and errors[0].startswith("Riadok 5: chýba množstvo")


def test_manual_order_validation(wo):
    _, r = new_order(wo, "LANO-12 5\nNEZNAMY 2")
    assert r.status_code == 400 and "neznámy kód artikla „NEZNAMY“" in r.text
    _, r = new_order(wo, "")
    assert r.status_code == 400
    r = wo.c.post("/web/orders-new", data={"lines": "LANO-12 1"})                    # bez CSRF
    assert r.status_code == 400 and "Formulár vypršal" in r.text
    assert orders_of(wo, wo.local) == []


def test_manual_order_created_once_and_allocated(wo):
    form, r = new_order(wo, "lano-12 5\n8590000000017;2,5\nSENZ 1", customer="Hala Senec", priority="80",
                        due="2026-12-20")
    assert r.status_code == 303 and r.headers["location"].endswith("?done=created")
    rows = orders_of(wo, wo.local)
    assert len(rows) == 1 and re.fullmatch(r"V\d{6}-001", rows[0].erp_doc_no)
    assert (rows[0].status, rows[0].customer_ref, rows[0].priority) == ("allocated", "Hala Senec", 80)
    again = wo.c.post("/web/orders-new", data=form)                                  # to isté odoslanie znova
    assert again.headers["location"] == r.headers["location"] and len(orders_of(wo, wo.local)) == 1
    page = wo.c.get(r.headers["location"])
    assert "Výdajka je založená" in page.text and "Ručná výdajka" in page.text and "Zrušiť výdajku" in page.text
    assert page.text.count("/web/item/%d" % wo.lano) == 2 and "2,5" in page.text      # druhý riadok cez čiarový kód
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
    assert (o.status, o.wave_id) == ("allocated", None)                               # späť v zásobníku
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
    for path in ("/web/orders/allocate", "/web/waves"):                     # bez CSRF nič, späť iba na /web/orders
        r = wo.c.post(path, data={"csrf": "zle", "order_id": [str(oid)], "back": "https://evil.example/web/orders"})
        assert r.status_code == 400 and "Formulár vypršal" in r.text and 'href="/web/orders"' in r.text
        assert "evil.example" not in r.text
    assert orders_of(wo, wo.erp)[-1].wave_id is None


def test_p9_1_priority_on_web(wo):
    """P9.1: kancelária zmení prioritu aj výdajky z ERP; detail ukáže kto a kedy, bez CSRF nič, mimo zoznamu nie."""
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
    assert "Priorita je zmenená" in page.text and "Vysoká" in page.text and "zmenil " in page.text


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
    assert wo.stock(wo.a1, wo.lano)[1] == 0                                            # rezervácia uvoľnená


def test_supervisor_no_manual_order(wo):
    c = wo.web.client()
    assert wo.web.login(c, "web_vedko", "112233").status_code == 303
    r = c.get("/web/orders-new")
    assert "Ručnú výdajku zakladá kancelária" in r.text
    r = c.post("/web/orders-new", data={"csrf": csrf(wo, c), "step": step_of(wo.c.get("/web/orders-new").text),
                                        "lines": "SENZ 1"})
    assert r.status_code == 400 and "zakladá kancelária" in r.text                    # príkaz create_outbound_order
    assert "Nová výdajka" not in c.get("/web/orders").text
    assert len(orders_of(wo, wo.local)) == 1


def test_pages_need_login(wo):
    c = wo.web.client()
    for path in ("/web/orders", "/web/orders-new", f"/web/orders/{wo.order}", "/web/waves", "/web/waves/1"):
        assert c.get(path).status_code == 303, path
    assert c.post("/web/waves", data={}).status_code == 303
