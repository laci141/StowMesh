"""Master data on the web (W6): items without ERP (create, edit, retire), items from ERP read-only, locations
(preview, rack layout, list of codes, all or nothing), printing labels to PDF, and permissions."""
import re

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.core import DomainError, tag_code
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
        return c.one(f"SELECT id, sku, name, category, min_qty, is_active FROM {S}.item "
                     "WHERE sku = %(s)s", {"s": sku})


def test_create_item_once(wm):
    assert "Nový artikel" in wm.c.get("/web/items").text
    page = wm.c.get("/web/items-new")
    form = {"csrf": csrf(wm.c), "step": step_of(page.text), "sku": "LANO-12", "name": "Lano 12 mm", "uom": "m",
            "category": "Spojovací", "min_qty": "50", "barcodes": "8590000000017"}
    r = wm.c.post("/web/items-new", data=form)
    it = item_row(wm, "LANO-12")
    assert r.status_code == 303 and r.headers["location"] == f"/web/item/{it.id}?done=item_created"
    assert (it.category, float(it.min_qty)) == ("Spojovací", 50)
    assert "purchase_price" not in page.text and "Nákupná cena" not in page.text     # Z85: sklad ceny nevedie
    r = wm.c.post("/web/items-new", data=form)                        # second sending: nothing new
    assert r.headers["location"].startswith(f"/web/item/{it.id}")
    form["step"] = step_of(wm.c.get("/web/items-new").text)          # a new form with the same SKU
    r = wm.c.post("/web/items-new", data=form)
    assert r.status_code == 400 and "už existuje" in r.text
    detail = wm.c.get(f"/web/item/{it.id}?done=item_created").text
    assert "Artikel je založený." in detail and f"/web/item/{it.id}/edit" in detail
    page = wm.c.get("/web/items?q=8590000000017")                     # search by barcode too
    assert "LANO-12" in page.text and "X-100" not in page.text
    wm.lano = it.id


def test_edit_and_retire_item(wm):
    page = wm.c.get(f"/web/item/{wm.lano}/edit")
    assert 'value="LANO-12"' in page.text and "8590000000017" in page.text
    form = {"csrf": csrf(wm.c), "step": step_of(page.text), "sku": "LANO-12", "name": "Lano 12 mm modré", "uom": "m",
            "min_qty": "x", "barcodes": "8590000000017", "is_active": "1"}
    r = wm.c.post(f"/web/item/{wm.lano}/edit", data=form)
    assert r.status_code == 400 and "nie je číslo" in r.text
    form |= {"min_qty": "", "is_active": ""}
    r = wm.c.post(f"/web/item/{wm.lano}/edit", data=form)
    assert r.headers["location"] == f"/web/item/{wm.lano}?done=item_saved"
    it = item_row(wm, "LANO-12")
    assert (it.name, it.min_qty, it.is_active) == ("Lano 12 mm modré", None, False)
    assert "LANO-12" not in wm.c.get("/web/items").text                  # a retired one only with "also retired"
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
    """V-P3: pieces in a pack and a critical item are set by the supervisor on the web for an item from ERP (ERP often
    lacks them); a bad number is shown at the form. Anyone allowed on the web may (a picker on the scanner
    may not — test_spec_pick)."""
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
    assert r.status_code == 303                                          # empty = not packed, not critical
    with wm.db.connect() as k:
        it = k.one(f"SELECT pack_qty, critical FROM {S}.item WHERE id = %(i)s", {"i": wm.x})
    assert (it.pack_qty, bool(it.critical)) == (None, False)


def test_p4_2_short_reasons_codebook(wm):
    """P4.2: the supervisor keeps shortage reasons on the web — adds, renames, turns off; bad input stays in the
    form; sending the same form again duplicates nothing."""
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/short-reasons")
    assert page.status_code == 200 and "Číselník je prázdny" in page.text and "/web/short-reasons" in page.text
    form = {"csrf": csrf(c), "step": step_of(page.text), "code": "zly_tovar", "name": "Zlý tovar na mieste",
            "is_active": "1"}
    r = c.post("/web/short-reasons", data=form)
    assert r.status_code == 303 and r.headers["location"] == "/web/short-reasons?done=saved", r.text
    assert c.post("/web/short-reasons", data=form).status_code == 303              # again: the same
    page = c.get("/web/short-reasons?done=saved").text
    assert "Uložené." in page and 'value="Zlý tovar na mieste"' in page and "ZLY_TOVAR" in page
    r = c.post("/web/short-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "ZLY_TOVAR",
                                           "name": "Iný tovar"})                     # without is_active = turn off
    assert r.status_code == 303
    with wm.db.connect() as k:
        row = k.one(f"SELECT name, is_active FROM {S}.short_reason WHERE code = 'ZLY_TOVAR'")
    assert (row.name, bool(row.is_active)) == ("Iný tovar", False)
    page = c.get("/web/short-reasons").text
    r = c.post("/web/short-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "", "name": "x"})
    assert r.status_code == 400 and "kód (1–20 znakov)" in r.text


def test_issue_reasons_codebook(wm):
    """Dielňa 21.12.: without issue reasons the scanner could issue nothing — the supervisor keeps them on the web:
    adds one (with "needs a project"), renames it; sending the same form again duplicates nothing."""
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/issue-reasons")
    assert page.status_code == 200 and "Číselník je prázdny" in page.text and "/web/issue-reasons" in page.text
    form = {"csrf": csrf(c), "step": step_of(page.text), "code": "likvidacia", "name": "Likvidácia (spáliť)"}
    r = c.post("/web/issue-reasons", data=form)
    assert r.status_code == 303 and r.headers["location"] == "/web/issue-reasons?done=saved", r.text
    assert c.post("/web/issue-reasons", data=form).status_code == 303
    page = c.get("/web/issue-reasons?done=saved").text
    assert "Uložené." in page and 'value="Likvidácia (spáliť)"' in page and "LIKVIDACIA" in page
    r = c.post("/web/issue-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "LIKVIDACIA",
                                           "name": "Zničené", "project_required": "1"})
    assert r.status_code == 303
    with wm.db.connect() as k:
        rows = k.all(f"SELECT name, project_required FROM {S}.issue_reason")
    assert [(x.name, bool(x.project_required)) for x in rows] == [("Zničené", True)]
    page = c.get("/web/issue-reasons").text
    r = c.post("/web/issue-reasons", data={"csrf": csrf(c), "step": step_of(page), "code": "", "name": "x"})
    assert r.status_code == 400


def test_p3_3_items_search_by_other_codes(wm):
    """P3.3: the item list on the web finds an item by another code too (OE with spaces and a dash), the item card
    shows the other codes with their kind."""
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
    assert count() == 0                                               # the preview created nothing
    r = c.post("/web/locations-new", data=form | {"action": "create"})
    assert r.status_code == 200 and "Založených 12 lokácií" in r.text and count() == 12
    r = c.post("/web/locations-new", data=form | {"action": "create"})   # second sending: the same result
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


def is_pdf(r, c=None):
    if c is not None:       # the form sends to the PDF's own GET address (the browser's "Save" fetches that one again)
        if r.status_code != 303 or not r.headers["location"].startswith("/web/labels/pdf/"):
            return False
        r = c.get(r.headers["location"])
    return r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"


def test_labels(wm):
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "locations", "warehouse": str(wm.wh),
                                       "codes": ["A-01", "A-02"], "sheet": "a4_3x8"})
    assert is_pdf(r, wm.c)
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)], "codes": "lano-12",
                                       "sheet": "roll_62x40", "border": "1"})
    at = r.headers["location"]
    assert is_pdf(r, wm.c) and at.endswith(".pdf") and "/stitky-items-" in at
    assert 'filename="stitky-items-' in wm.c.get(at).headers["content-disposition"]
    assert is_pdf(wm.c.get(at)) and wm.web.client().get(at).status_code == 303          # again (Save); not without login
    assert wm.c.get("/web/labels/pdf/" + "0" * 32 + "/x.pdf").headers["location"] == "/web/labels"     # gone → the form
    assert '<option value="a4_3x8" selected>' in wm.c.get("/web/labels").text     # Z94: the warehouse's sheet, not the last
    with pytest.raises(DomainError):
        wm.do("set_setting", ctx=wm.boss_ctx, warehouse_id=wm.wh, name="label_sheet", value="a5")
    wm.do("set_setting", ctx=wm.boss_ctx, warehouse_id=wm.wh, name="label_sheet", value="roll_62x40")
    try:                                            # the warehouse prints on a Brother roll: the roll is offered first
        page = wm.c.get("/web/labels").text
        assert '<option value="roll_62x40" selected>' in page and '<option value="a4_3x8" selected>' not in page
        assert 'name="sheet" value="roll_62x40"' in wm.c.get(f"/web/item/{wm.x}").text
        wm.set("label_sheet", "roll_62x29")         # the Brother driver offers 62 × 29, not 62 × 40: one label follows it
        assert 'name="sheet" value="roll_62x29"' in wm.c.get(f"/web/item/{wm.x}").text
        r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)],
                                           "sheet": "roll_62x29"})
        assert r.status_code == 303, r.text
        pdf = wm.c.get(r.headers["location"]).content
        assert re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf)[0] == (b"175.75", b"82.20")
    finally:
        wm.set("label_sheet", "a4_3x8")
    # the file for OpenOffice (Dielňa 21.12.2026): only for a roll, downloaded as an attachment
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)],
                                       "sheet": "roll_62x29", "fmt": "ods"})
    at = r.headers["location"]
    assert r.status_code == 303 and at.startswith("/web/labels/pdf/") and at.endswith(".ods")
    f = wm.c.get(at)
    assert f.headers["content-type"] == "application/vnd.oasis.opendocument.spreadsheet" and f.content[:2] == b"PK"
    assert f.headers["content-disposition"].startswith("attachment;")
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)],
                                       "sheet": "a4_3x8", "fmt": "ods"})
    assert r.status_code == 400 and "OpenOffice" in r.text
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "items", "codes": "NIC-TAKE"})
    assert r.status_code == 400 and "NIC-TAKE" in r.text
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "kind": "locations", "warehouse": str(wm.wh), "codes": "ZZ-9"})
    assert r.status_code == 400 and "ZZ-9" in r.text
    r = wm.c.post("/web/labels", data={"kind": "locations", "warehouse": str(wm.wh), "codes": "A-01"})
    assert r.status_code == 400 and "Formulár vypršal" in r.text


def test_new_tags_once_per_form(wm):
    assert "Vytlačiť nové nálepky" not in wm.c.get("/web/labels").text            # the office does not give out tags
    r = wm.c.post("/web/labels", data={"csrf": csrf(wm.c), "step": step_of(wm.c.get("/web/labels").text),
                                       "kind": "new_tags", "count": "3", "warehouse": str(wm.wh)})
    assert r.status_code == 400 and "oprávnenie" in r.text
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/labels")
    assert "Vytlačiť nové nálepky" in page.text and 'value="24"' in page.text   # its own form, 24 by default
    assert '<option value="a4_3x8" selected>' in page.text                      # the default sheet of a warehouse: A4
    form = {"csrf": csrf(c), "step": step_of(page.text), "kind": "new_tags", "count": "3", "warehouse": str(wm.wh)}

    def printed():
        with wm.db.connect() as conn:
            return conn.scalar(f"SELECT COALESCE(SUM(last_no - first_no + 1), 0) FROM {S}.tag_print")
    r = c.post("/web/labels", data=form)          # back to a fresh form with the PDF and the series
    assert r.status_code == 303 and r.headers["location"].startswith("/web/labels?pdf=") and printed() == 3
    done = c.get(r.headers["location"])
    pdf = re.search(r'href="(/web/labels/pdf/[^"]+)"', done.text).group(1)
    assert is_pdf(c.get(pdf)) and "Hotovo — 3 nových nálepiek" in done.text
    assert step_of(done.text) != form["step"]
    with wm.db.connect() as conn:
        last = conn.all(f"SELECT id, first_no FROM {S}.tag_print ORDER BY id")[-1]
    first, sid = last.first_no, last.id
    assert tag_code(first) in done.text
    location = r.headers["location"]
    r = c.post("/web/labels", data=form)          # the same form again (Back, V14): its batch, never further numbers
    assert r.status_code == 303 and r.headers["location"].split("&")[0] == location.split("&")[0] and printed() == 3
    form["step"] = step_of(done.text)
    r = c.post("/web/labels", data=form)
    assert r.status_code == 303 and printed() == 6                           # a fresh form gives further numbers
    again = c.get(f"/web/labels?series={sid}").text                          # the same sheet once more: known codes
    assert '<option value="tags" selected>' in again and tag_code(first) in again.split("<textarea")[1]
    wm.set("label_sheet", "roll_62x40")         # Print again offers the sheet of the series' warehouse
    try:
        assert '<option value="roll_62x40" selected>' in c.get(f"/web/labels?series={sid}").text
    finally:
        wm.set("label_sheet", "a4_3x8")


def test_T15_rolls_series_and_print_again(wm):
    """Review v19 T15: the page of a PDF and of an ODS is exactly the chosen roll (mm to pt), two print_tags at the same time
    never get the same numbers, and Print again of a series gives the very codes of the series."""
    import io
    import threading
    import xml.etree.ElementTree as ET
    import zipfile

    from stowmesh.web.master import SHEETS
    from tests.test_labels import parse, texts
    fo = "{urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0}"
    for key, (_, (wmm, hmm), cols, rows, _) in SHEETS.items():
        if (cols, rows) != (1, 1):
            continue
        base = {"csrf": csrf(wm.c), "kind": "items", "item_id": [str(wm.x)], "sheet": key}
        pdf = wm.c.get(wm.c.post("/web/labels", data=base).headers["location"]).content
        assert re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf)[0] == (
            b"%.2f" % (wmm * 72 / 25.4), b"%.2f" % (hmm * 72 / 25.4)), key
        ods = wm.c.get(wm.c.post("/web/labels", data={**base, "fmt": "ods"}).headers["location"]).content
        page = ET.fromstring(zipfile.ZipFile(io.BytesIO(ods)).read("styles.xml")).find(
            ".//{urn:oasis:names:tc:opendocument:xmlns:style:1.0}page-layout-properties")
        assert (page.get(f"{fo}page-width"), page.get(f"{fo}page-height")) == (f"{wmm:.2f}mm", f"{hmm:.2f}mm"), key

    got, errors, start = [], [], threading.Barrier(2)
    with wm.db.connect() as conn:
        before = conn.scalar(f"SELECT COALESCE(MAX(id), 0) FROM {S}.tag_print")

    def give():
        try:
            start.wait(10)
            got.append(wm.do("print_tags", ctx=wm.boss_ctx, warehouse_id=wm.wh, count=40)["codes"])
        except Exception as e:          # noqa: BLE001 - reported by the assert below
            errors.append(e)
    threads = [threading.Thread(target=give) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors and len(got) == 2 and len(set(got[0]) | set(got[1])) == 80
    with wm.db.connect() as conn:
        spans = sorted((r.first_no, r.last_no) for r in conn.all(f"SELECT first_no, last_no FROM {S}.tag_print"))
        sid = conn.scalar(f"SELECT MAX(id) FROM {S}.tag_print")
        batches = conn.column(f"SELECT DISTINCT batch_id FROM {S}.tag_print WHERE id > %(b)s", {"b": before})
    assert all(a[1] < b[0] for a, b in zip(spans, spans[1:]))              # no number written in two series
    assert len(batches) == 2                  # AI review v19 S10: however the numbers interleave, two prints = two batches
    c = logged(wm, "web_vedko", "112233")
    page = c.get("/web/labels").text
    for b in batches:                          # one row per print with its pieces, Print again gives all its codes
        assert f"/web/labels?series={b}#" in page
        again = c.get(f"/web/labels?series={b}").text
        assert re.search(r"<textarea[^>]*>([^<]*)</textarea>", again).group(1).split() in got
    again = c.get(f"/web/labels?series={max(batches)}").text
    codes = re.search(r"<textarea[^>]*>([^<]*)</textarea>", again).group(1).split()
    r = c.post("/web/labels", data={"csrf": csrf(c), "kind": "tags", "codes": "\n".join(codes), "sheet": "roll_62x40"})
    streams, _ = parse(c.get(r.headers["location"]).content)
    assert [texts(s)[0] for s in streams] == codes                         # one label per code, the same codes
    with wm.db.connect() as conn:
        assert conn.scalar(f"SELECT MAX(id) FROM {S}.tag_print") == sid        # printing again gives out no numbers


def test_new_tags_sent_twice_at_once_give_one_file(wm, monkeypatch, tmp_path):
    """AI review v19 V14: the same new-tags form sent twice at the same moment (both pass the check of the form before
    either writes) gives out its numbers once, and both answers show the one file of that step — never two sheets."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from stowmesh.web import master
    c = logged(wm, "web_vedko", "112233")
    form = {"csrf": csrf(c), "step": step_of(c.get("/web/labels").text), "kind": "new_tags", "count": "3",
            "warehouse": str(wm.wh)}
    both, check = threading.Barrier(2, timeout=15), master._tags_given

    def at_once(*args):
        given = check(*args)
        both.wait()
        return given
    monkeypatch.setattr(master, "_tags_given", at_once)
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path))
    with wm.db.connect() as conn:
        before = conn.scalar(f"SELECT COALESCE(SUM(last_no - first_no + 1), 0) FROM {S}.tag_print")
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: c.post("/web/labels", data=form), range(2)))
    assert [a.status_code for a in answers] == [303, 303]
    assert len({a.headers["location"].split("&")[0] for a in answers}) == 1
    with wm.db.connect() as conn:
        assert conn.scalar(f"SELECT COALESCE(SUM(last_no - first_no + 1), 0) FROM {S}.tag_print") == before + 3
    assert len(list(tmp_path.glob("*.pdf"))) == 1 and not list(tmp_path.glob("*.part"))


def test_new_tags_sent_again_later_show_the_same_batch(wm, monkeypatch, tmp_path):
    """AI review v19 V14: the same step sent again after its answer came (a lost answer, Back, a resubmit) shows the
    file of the batch it gave out — also when that file has expired — and never gives out new numbers."""
    from stowmesh.web import master
    from tests.test_labels import parse, texts
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path))
    c = logged(wm, "web_vedko", "112233")
    form = {"csrf": csrf(c), "step": step_of(c.get("/web/labels").text), "kind": "new_tags", "count": "3",
            "warehouse": str(wm.wh), "sheet": "roll_62x40"}

    def printed():
        with wm.db.connect() as conn:
            return conn.scalar(f"SELECT COALESCE(SUM(last_no - first_no + 1), 0) FROM {S}.tag_print")
    before = printed()
    first = c.post("/web/labels", data=form)
    second = c.post("/web/labels", data=form)
    assert [first.status_code, second.status_code] == [303, 303]
    assert first.headers["location"].split("&")[0] == second.headers["location"].split("&")[0]
    assert printed() == before + 3 and len(list(tmp_path.glob("*.pdf"))) == 1
    token = first.headers["location"].split("pdf=")[1].split("/")[0]
    codes = [texts(s)[0] for s in parse((tmp_path / f"{token}.pdf").read_bytes())[0]]
    (tmp_path / f"{token}.pdf").unlink()                 # the kept file expired: rebuilt from the given codes
    third = c.post("/web/labels", data={**form, "count": "7"})
    assert third.status_code == 303 and third.headers["location"].split("&")[0] == first.headers["location"].split("&")[0]
    assert third.headers["location"].endswith("&n=3") and printed() == before + 3
    assert [texts(s)[0] for s in parse((tmp_path / f"{token}.pdf").read_bytes())[0]] == codes


def test_sku_of_more_owners_needs_the_item(wm, monkeypatch, tmp_path):
    """AI review v19 S9: a SKU that items of two owners have never prints the label of one of them by guess — the
    office ticks the item in Items (item_id), which prints."""
    from stowmesh.web import master
    other = wm.do("save_item", wm.clerk_ctx, erp_system_id=wm.local, sku="X-100", name="ALTERNATE")["item_id"]
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path))
    r = wm.c.post("/web/labels", data=dict(csrf=csrf(wm.c), kind="items", codes="x-100", sheet="roll_62x40"))
    assert r.status_code == 400 and "viacerých vlastníkov: X-100" in r.text and not list(tmp_path.glob("*.pdf"))
    r = wm.c.post("/web/labels", data=dict(csrf=csrf(wm.c), kind="items", item_id=[str(other)], sheet="roll_62x40"))
    assert r.status_code == 303 and is_pdf(wm.c.get(r.headers["location"]))


def test_pages_need_login(wm):
    c = wm.web.client()
    for path in ("/web/items", "/web/items-new", f"/web/item/{wm.x}/edit", "/web/locations", "/web/locations-new",
                 "/web/labels"):
        assert c.get(path).status_code == 303, path
    assert c.post("/web/labels", data={}).status_code == 303
