"""Kmeň na webe (W6): artikle skladu bez ERP (založenie, úprava, vyradenie), artikle z ERP iba na čítanie, lokácie
(náhľad, rozloženie regálov, zoznam kódov, všetko alebo nič), tlač štítkov do PDF a oprávnenia."""
import re

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.domain import _insert
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def wm(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.local = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
        w.lok = _insert(c, "app_user", dict(login="web_lok", display_name="Lokácie Web"))
        w.vedko = _insert(c, "app_user", dict(login="web_vedko", display_name="Vedúci Web"))
        for user, role in ((w.lok, "office"), (w.lok, "locations"), (w.vedko, "supervisor")):
            _insert(c, "user_role", dict(user_id=user, role=role), returning=False)
    set_pin(w.db, "web_lok", "112244")
    set_pin(w.db, "web_vedko", "112233")
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def csrf(c):
    return c.cookies.get("sm_csrf")


def step_of(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def logged(w, login, pin):
    c = w.web.client()
    assert w.web.login(c, login, pin).status_code == 303
    return c


def item_row(w, sku):
    with w.db.connect() as c:
        return c.one(f"SELECT id, sku, name, category, min_qty, purchase_price, currency, is_active FROM {S}.item "
                     "WHERE sku = %(s)s", {"s": sku})


def test_create_item_once(wm):
    assert "Nový artikel" in wm.c.get("/web/items").text
    page = wm.c.get("/web/items-new")
    form = {"csrf": csrf(wm.c), "step": step_of(page.text), "sku": "LANO-12", "name": "Lano 12 mm", "uom": "m",
            "category": "Spojovací", "min_qty": "50", "purchase_price": "1,25", "currency": "eur",
            "barcodes": "8590000000017"}
    r = wm.c.post("/web/items-new", data=form)
    it = item_row(wm, "LANO-12")
    assert r.status_code == 303 and r.headers["location"] == f"/web/item/{it.id}?done=item_created"
    assert (it.category, float(it.min_qty), float(it.purchase_price), it.currency) == ("Spojovací", 50, 1.25, "EUR")
    r = wm.c.post("/web/items-new", data=form)                        # druhé odoslanie: nič nové
    assert r.headers["location"].startswith(f"/web/item/{it.id}")
    form["step"] = step_of(wm.c.get("/web/items-new").text)          # nový formulár s tým istým SKU
    r = wm.c.post("/web/items-new", data=form)
    assert r.status_code == 400 and "už existuje" in r.text
    detail = wm.c.get(f"/web/item/{it.id}?done=item_created").text
    assert "Artikel je založený." in detail and f"/web/item/{it.id}/edit" in detail
    page = wm.c.get("/web/items?q=8590000000017")                     # hľadanie aj podľa čiarového kódu
    assert "LANO-12" in page.text and "X-100" not in page.text
    wm.lano = it.id


def test_edit_and_retire_item(wm):
    page = wm.c.get(f"/web/item/{wm.lano}/edit")
    assert 'value="LANO-12"' in page.text and "8590000000017" in page.text
    form = {"csrf": csrf(wm.c), "step": step_of(page.text), "sku": "LANO-12", "name": "Lano 12 mm modré", "uom": "m",
            "min_qty": "x", "barcodes": "8590000000017", "is_active": "1"}
    r = wm.c.post(f"/web/item/{wm.lano}/edit", data=form)
    assert r.status_code == 400 and "nie je číslo" in r.text
    form |= {"min_qty": "", "purchase_price": "", "is_active": ""}
    r = wm.c.post(f"/web/item/{wm.lano}/edit", data=form)
    assert r.headers["location"] == f"/web/item/{wm.lano}?done=item_saved"
    it = item_row(wm, "LANO-12")
    assert (it.name, it.min_qty, it.purchase_price, it.is_active) == ("Lano 12 mm modré", None, None, False)
    assert "LANO-12" not in wm.c.get("/web/items").text                  # vyradený len s „aj vyradené“
    assert "LANO-12" in wm.c.get("/web/items?all=1").text


def test_erp_item_read_only(wm):
    page = wm.c.get("/web/items")
    assert "X-100" in page.text and f"/web/item/{wm.x}/edit" not in page.text
    assert f"/web/item/{wm.x}/edit" not in wm.c.get(f"/web/item/{wm.x}").text
    assert wm.c.get(f"/web/item/{wm.x}/edit").status_code == 404
    r = wm.c.post(f"/web/item/{wm.x}/edit", data={"csrf": csrf(wm.c), "step": step_of(wm.c.get("/web/items-new").text),
                                                  "sku": "X-100", "name": "Zmena"})
    assert r.status_code == 400 and "mení ERP" in r.text and item_row(wm, "X-100").name == "Filter X"


def test_v_p3_item_handling_by_supervisor(wm):
    """V-P3: kusy v balení a kritickú položku nastaví vedúci na webe pri artikli z ERP (ERP ich často nemá);
    zlé číslo sa ukáže pri formulári. Smie každý, kto smie na web (skladník z čítačky nie — test_spec_pick)."""
    c = logged(wm, "web_vedko", "112233")
    page = c.get(f"/web/item/{wm.x}")
    assert 'action="/web/item/%d/handling"' % wm.x in page.text
    form = {"csrf": csrf(c), "step": step_of(page.text), "pack_qty": "8", "critical": "1"}
    r = c.post(f"/web/item/{wm.x}/handling", data=form)
    assert r.status_code == 303 and r.headers["location"] == f"/web/item/{wm.x}?done=handling_saved", r.text
    with wm.db.connect() as k:
        it = k.one(f"SELECT pack_qty, critical FROM {S}.item WHERE id = %(i)s", {"i": wm.x})
    assert (float(it.pack_qty), bool(it.critical)) == (8, True)
    page = c.get(f"/web/item/{wm.x}?done=handling_saved").text
    assert "Vychystávanie artikla je uložené." in page and 'name="pack_qty" value="8"' in page

    for bad, words in (("0", "viac ako 0"), ("osem", "nie je číslo")):
        r = c.post(f"/web/item/{wm.x}/handling", data={**form, "step": step_of(page), "pack_qty": bad})
        assert r.status_code == 400 and words in r.text, bad
    r = c.post(f"/web/item/{wm.x}/handling", data={"csrf": csrf(c), "step": step_of(page), "pack_qty": ""})
    assert r.status_code == 303                                          # prázdne = nebalí sa, bez kritickej
    with wm.db.connect() as k:
        it = k.one(f"SELECT pack_qty, critical FROM {S}.item WHERE id = %(i)s", {"i": wm.x})
    assert (it.pack_qty, bool(it.critical)) == (None, False)


def test_p4_2_short_reasons_codebook(wm):
    """P4.2: vedúci vedie číselník dôvodov manka na webe — pridá, premenuje, vypne; zlý vstup ostane vo formulári;
    opätovné odoslanie toho istého formulára nič nezdvojí."""
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/short-reasons")
    assert page.status_code == 200 and "Číselník je prázdny" in page.text and "/web/short-reasons" in page.text
    form = {"csrf": csrf(c), "step": step_of(page.text), "code": "zly_tovar", "name": "Zlý tovar na mieste",
            "is_active": "1"}
    r = c.post("/web/short-reasons", data=form)
    assert r.status_code == 303 and r.headers["location"] == "/web/short-reasons?done=saved", r.text
    assert c.post("/web/short-reasons", data=form).status_code == 303              # znova: to isté
    page = c.get("/web/short-reasons?done=saved").text
    assert "Uložené." in page and 'value="Zlý tovar na mieste"' in page and "ZLY_TOVAR" in page
    r = c.post("/web/short-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "ZLY_TOVAR",
                                           "name": "Iný tovar"})                     # bez is_active = vypnúť
    assert r.status_code == 303
    with wm.db.connect() as k:
        row = k.one(f"SELECT name, is_active FROM {S}.short_reason WHERE code = 'ZLY_TOVAR'")
    assert (row.name, bool(row.is_active)) == ("Iný tovar", False)
    page = c.get("/web/short-reasons").text
    r = c.post("/web/short-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "", "name": "x"})
    assert r.status_code == 400 and "kód (1–20 znakov)" in r.text


def test_p3_3_items_search_by_other_codes(wm):
    """P3.3: zoznam artiklov na webe nájde artikel aj podľa ďalšieho kódu (OE s medzerami a pomlčkou), karta artikla
    ukáže ďalšie kódy s druhom."""
    w = wm
    with w.db.connect() as k:
        it = k.one(f"SELECT i.sku, i.name, r.erp_system_id, r.erp_code FROM {S}.item i "
                   f"JOIN {S}.erp_item_ref r ON r.item_id = i.id WHERE i.id = %(i)s", {"i": w.x})
    sku, name, erp, erp_code = it.sku, it.name, it.erp_system_id, it.erp_code
    r = w.do("upsert_item", erp_system_id=erp, erp_code=erp_code, sku=sku, name=name,
             other_codes={"oe": ["7M3 698 151"], "lkq": ["LKQ-55"]})
    assert r["item_id"] == w.x
    page = w.c.get("/web/items", params={"q": "7m3-698151"}).text
    assert f"/web/item/{w.x}" in page
    card = w.c.get(f"/web/item/{w.x}").text
    assert "Ďalšie kódy" in card and "LKQ LKQ55" in card and "OE 7M3698151" in card
    w.do("upsert_item", erp_system_id=erp, erp_code=erp_code, sku=sku, name=name, other_codes={})


def test_supervisor_cannot_save_item(wm):
    c = logged(wm, "web_vedko", "112233")
    assert "Nový artikel" not in c.get("/web/items").text
    assert "Artikle zakladá a mení kancelária" in c.get("/web/items-new").text


def test_locations_preview_then_create(wm):
    c = logged(wm, "web_lok", "112244")
    page = c.get("/web/locations-new")
    form = {"csrf": csrf(c), "step": step_of(page.text), "zone": "B", "kind": "storage", "mode": "template",
            "racks": "B C", "sections": "2", "shelves": "3", "action": "preview"}
    r = c.post("/web/locations-new", data=form)
    assert r.status_code == 200 and "12 lokácií v zóne B" in r.text and "B-01-1" in r.text and "C-02-3" in r.text

    def count():
        with wm.db.connect() as conn:
            return conn.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code LIKE 'B-%' OR code LIKE 'C-%'")
    assert count() == 0                                               # náhľad nič nezaložil
    r = c.post("/web/locations-new", data=form | {"action": "create"})
    assert r.status_code == 200 and "Založených 12 lokácií" in r.text and count() == 12
    r = c.post("/web/locations-new", data=form | {"action": "create"})   # druhé odoslanie: ten istý výsledok
    assert r.status_code == 200 and count() == 12
    page = c.get("/web/locations?zone=B")
    assert "B-02-3" in page.text and "A-01" not in page.text
    assert "B-01-1" in c.get("/web/locations?q=b-01").text


def test_locations_all_or_nothing(wm):
    c = logged(wm, "web_lok", "112244")
    form = {"csrf": csrf(c), "step": step_of(c.get("/web/locations-new").text), "zone": "A", "mode": "codes",
            "codes": "NOVA-1\nA-01", "action": "create"}
    r = c.post("/web/locations-new", data=form)
    assert r.status_code == 409 and "už existuje" in r.text
    with wm.db.connect() as conn:
        assert not conn.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = 'NOVA-1'")


def test_office_cannot_create_locations(wm):
    assert "Nové lokácie" not in wm.c.get("/web/locations").text
    assert "Lokácie zakladá" in wm.c.get("/web/locations-new").text
    r = wm.c.post("/web/locations-new", data={"csrf": csrf(wm.c), "step": step_of(wm.c.get("/web/items-new").text),
                                              "zone": "Z", "mode": "codes", "codes": "Z-1", "action": "create"})
    assert r.status_code == 409 and "Lokácie zakladá" in r.text
    with wm.db.connect() as conn:
        assert not conn.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = 'Z-1'")


def is_pdf(r):
    return r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"


def test_labels(wm):
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "locations", "warehouse": str(wm.wh),
                                       "codes": ["A-01", "A-02"], "sheet": "a4_3x8"})
    assert is_pdf(r)
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)], "codes": "lano-12",
                                       "sheet": "roll_62x40", "border": "1"})
    assert is_pdf(r)
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "codes": "NIC-TAKE"})
    assert r.status_code == 400 and "NIC-TAKE" in r.text
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "locations", "warehouse": str(wm.wh), "codes": "ZZ-9"})
    assert r.status_code == 400 and "ZZ-9" in r.text
    r = wm.c.post("/web/labels", data={"kind": "locations", "warehouse": str(wm.wh), "codes": "A-01"})
    assert r.status_code == 400 and "Formulár vypršal" in r.text


def test_new_tags_once_per_form(wm):
    assert "Nálepky — nové čísla" not in wm.c.get("/web/labels").text            # kancelária nálepky nepridelí
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "step": step_of(wm.c.get("/web/labels").text),
                                       "kind": "new_tags", "count": "3", "warehouse": str(wm.wh)})
    assert r.status_code == 400 and "oprávnenie" in r.text
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/labels")
    assert "Nálepky — nové čísla" in page.text
    form = {"csrf": csrf(c), "step": step_of(page.text), "kind": "new_tags", "count": "3", "warehouse": str(wm.wh)}

    def printed():
        with wm.db.connect() as conn:
            return conn.scalar(f"SELECT COALESCE(SUM(last_no - first_no + 1), 0) FROM {S}.tag_print")
    assert is_pdf(c.post("/web/labels", data=form)) and printed() == 3
    assert is_pdf(c.post("/web/labels", data=form)) and printed() == 3    # to isté odoslanie = tie isté čísla


def test_pages_need_login(wm):
    c = wm.web.client()
    for path in ("/web/items", "/web/items-new", f"/web/item/{wm.x}/edit", "/web/locations", "/web/locations-new",
                 "/web/labels"):
        assert c.get(path).status_code == 303, path
    assert c.post("/web/labels", data={}).status_code == 303
