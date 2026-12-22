"""Foreign labels (Z72): codes already stuck on from the original system are taken over (import_tags) and then act as
TG… tags — initial stock, receipt, putaway into a tag, tag move and issue from it."""
import base64
import re
import uuid
from decimal import Decimal

import pytest

from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check
from tests.test_putaway import _client

S = "stowmesh"


@pytest.fixture(scope="module")
def ti(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt")
    w.set("issue_unannounced", 1)
    return w


def imp(w, codes, ctx=None, source="dochadzka"):
    return w.do("import_tags", ctx=ctx or w.clerk_ctx, codes=codes, source=source)


def save(w, **kw):
    return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, **kw)["item_id"]


def tag(w, code):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.location WHERE code = %(c)s", {"c": code})


def test_import_is_idempotent_and_normalized(ti):
    w = ti
    assert imp(w, ["6a219ibe", " 39116Q0 ", "6A219IBE"]) == {"imported": 2, "skipped": []}
    assert imp(w, ["6A219IBE", "1813EFA1"]) == {"imported": 1, "skipped": ["6A219IBE"]}
    with w.db.connect() as c:
        rows = c.all(f"SELECT code, source, imported_by FROM {S}.tag_import ORDER BY code")
    assert [(r.code, r.source, r.imported_by) for r in rows] == [
        ("1813EFA1", "dochadzka", w.clerk), ("39116Q0", "dochadzka", w.clerk), ("6A219IBE", "dochadzka", w.clerk)]


def test_import_refusals_all_or_nothing(ti):
    w = ti
    save(w, sku="SKU-KOD", name="Artikel s kódom", barcodes=["EAN4455"])
    for codes, code in ((["OK-1", "TG0000000018"], "bad_tag"),             # own tag format
                        (["OK-1", "AB C"], "bad_tag"),                     # character outside a location code
                        (["OK-1", "X" * 21], "bad_tag"),
                        (["OK-1", ""], "bad_tag"),
                        (["OK-1", "a-01"], "duplicate_doc"),               # location code A-01
                        (["OK-1", "EAN4455"], "duplicate_doc"),            # item barcode
                        (["OK-1", "SKU-KOD"], "duplicate_doc"),            # SKU artikla
                        ([], "bad_payload")):
        with pytest.raises(DomainError) as e:
            imp(w, codes)
        assert e.value.code == code, codes
    with pytest.raises(DomainError) as e:
        imp(w, ["OK-1"], source=" ")
    assert e.value.code == "bad_payload"
    with pytest.raises(DomainError) as e:                                   # the worker does not take over codes
        imp(w, ["OK-1"], ctx=w.ctx)
    assert e.value.code == "forbidden"
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = 'OK-1'")


def test_imported_tag_works_like_own_tag(ti):
    w = ti
    senzor = save(w, sku="SENZ-200", name="Tlakový senzor", tag_tracked=True)
    lano = save(w, sku="LANO-10", name="Lano 10 mm")
    imp(w, ["2208D3J8", "2428FLPD", "2919EVV7"])
    # migration: initial stock on a taken-over label (the first occurrence creates a tag)
    r = w.do("opening", ctx=w.boss_ctx, location_id=w.a1, item_id=senzor, qty=1, migration_id=9101,
             tag_code="2208d3j8")
    t = tag(w, "2208D3J8")
    assert (t.kind, t.parent_id, t.tag_item_id, r["location_id"]) == ("tag", w.a1, senzor, t.id)
    # a new delivery into a taken-over label and putaway of another piece into another taken-over label
    got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
        {"item_id": lano, "qty": Decimal("25.5"), "location_id": w.a2, "tag_code": "2428FLPD"},
        {"item_id": lano, "qty": 10, "location_id": w.a2}])
    assert got["lines"][0]["stock"][0]["tag_code"] == "2428FLPD"
    assert tag(w, "2428FLPD").tag_item_id == lano and w.stock(tag(w, "2428FLPD").id, lano) == (Decimal("25.5"), 0)
    w.do("putaway", stock_id=got["lines"][1]["stock"][0]["stock_id"], qty=4, tag_code="2919EVV7")
    assert w.stock(tag(w, "2919EVV7").id, lano) == (4, 0) and tag(w, "2919EVV7").parent_id == w.a2
    with pytest.raises(DomainError) as e:                                   # the label belongs to another item
        w.do("putaway", stock_id=got["lines"][1]["stock"][0]["stock_id"], qty=1, tag_code="2208D3J8")
    assert e.value.code == "wrong_item"
    # moving the whole tag (relocation to a shelf) and issuing from it
    assert w.do("tag_move", tag_code="2208d3j8", to_location_id=w.a3)["moved"] is True
    assert tag(w, "2208D3J8").parent_id == w.a3
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a3])["count_id"]     # count by scanning the label
    w.do("count_scan", count_id=cid, location_id=w.a3, tag_code="2208d3j8", qty=1)
    assert w.do("finish_location", count_id=cid, location_id=w.a3)["status"] == "done"
    w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ",
         issue_lines=[{"location_id": tag(w, "2208D3J8").id, "item_id": senzor, "qty": 1}])
    assert w.stock(tag(w, "2208D3J8").id, senzor) == (0, 0)


def test_unknown_foreign_code_is_not_a_tag(ti):
    w = ti
    it = save(w, sku="MATICA", name="Matica")
    with pytest.raises(DomainError) as e:                                   # code not taken over
        w.do("opening", ctx=w.boss_ctx, location_id=w.a1, item_id=it, qty=1, migration_id=9102, tag_code="ZZ99ZZ99")
    assert e.value.code == "bad_tag"
    assert tag(w, "ZZ99ZZ99") is None


KOD = r"[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}"     # the workshop label: date + tenths of a second


def test_label_printed_outside_is_adopted_on_first_use(ti):
    """Z93 (21.12.): the workers keep printing their own labels (the old code from the date and time) — a code of
    that shape is a tag on its first use, no import needed; another shape, a location, SKU or barcode is not.
    AI review v19 #2 A3: only when the person confirmed it as a new label stuck now (adopt) — a misread code is not a
    tag of the warehouse for good."""
    w = ti
    kabel = save(w, sku="KABEL-3", name="Kábel 3x1,5")
    save(w, sku="6C21K000", name="Artikel s tvarom štítku")
    w.set("foreign_tag_pattern", KOD)
    try:
        client, h = _client(w)                      # the scanner takes such a code as a tag, like TG…
        assert client.get("/v1/auth/me", headers=h).json()["tag_patterns"] == [KOD]
        lines = [{"item_id": kabel, "qty": 50, "location_id": w.a2, "tag_code": "6c21k8a3"}]   # printed 21.12.2026
        with pytest.raises(DomainError) as e:       # not confirmed: refused, nothing adopted, the app asks
            w.do("receive_free", warehouse_id=w.wh, receipt_lines=lines)
        assert e.value.code == "adopt_needed"
        with w.db.connect() as c:
            assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '6C21K8A3'")
        r = client.post("/v1/commands/receive_free", headers=h, json={"step_id": str(uuid.uuid4()),
                                                                      "warehouse_id": w.wh, "receipt_lines": lines})
        assert (r.status_code, r.json()["error"]) == (409, "adopt_needed"), r.text
        got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[{**lines[0], "adopt": True}])
        assert tag(w, "6C21K8A3").parent_id == w.a2 and got["lines"][0]["stock"]
        assert tag(w, "6C21K8A3").tag_item_id == kabel and w.stock(tag(w, "6C21K8A3").id, kabel) == (50, 0)
        with w.db.connect() as c:
            r = c.one(f"SELECT source, imported_by FROM {S}.tag_import WHERE code = '6C21K8A3'")
            assert (r.source, r.imported_by) == ("scan", w.ctx.user_id)
        free = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[{"item_id": kabel, "qty": 5, "location_id": w.a2}])
        w.do("putaway", stock_id=free["lines"][0]["stock"][0]["stock_id"], qty=5, tag_code="6C21K8A4",  # marking
             adopt=True)
        assert w.stock(tag(w, "6C21K8A4").id, kabel) == (5, 0)
        for code in ("6C21K8A3",                    # already a tag of these goods: the second piece needs a new label
                     "6C41K8A5",                    # day 41 — not the shape
                     "6C21K000"):                   # an SKU
            with pytest.raises(DomainError) as e:
                w.do("capture_new_goods", qty=1, warehouse_id=w.wh, barcode="8580000009991", tag_code=code, adopt=True,
                     photos=[{"content_type": "image/png",
                              "data_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode()}])
            assert e.value.code == ("tag_used" if code == "6C21K8A3" else "bad_tag"), code
        with w.db.connect() as c:
            assert c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code IN ('6C41K8A5', '6C21K000')") == 0
            assert check(c).get("21_tag_import") is None
    finally:
        w.set("foreign_tag_pattern", "")
    with pytest.raises(DomainError) as e:                                   # the setting off: only imported codes
        w.do("opening", ctx=w.boss_ctx, location_id=w.a1, item_id=kabel, qty=1, migration_id=9103, tag_code="6C21K8A6")
    assert e.value.code == "bad_tag"


def _new_goods(w, barcode, tag_code=None, **kw):
    return w.do("capture_new_goods", qty=1, warehouse_id=w.wh, barcode=barcode, tag_code=tag_code,
                photos=[{"content_type": "image/png",
                         "data_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode()}], **kw)


def test_the_office_takes_back_an_unused_adopted_code(ti):
    """AI review v19 #2 A3: a code adopted by a scan (a maker's code taken for a new label) is taken back by the office
    while nothing lies in it, no movement went through it and no new goods wait with it; then the ERP may give it to an
    item as a barcode. An adopted code says so to the ERP instead of a misleading "looks like a tag"."""
    w = ti
    ean = save(w, sku="SKRUTKA-6", name="Skrutka M6")
    w.set("foreign_tag_pattern", KOD)
    try:
        got = _new_goods(w, "8580000009984", tag_code="6C21K9B1", adopt=True)
        with w.db.connect() as c:
            assert c.scalar(f"SELECT source FROM {S}.tag_import WHERE code = '6C21K9B1'") == "scan"
        for code, ctx, err in (("6C21K9B1", w.clerk_ctx, "bad_state"),     # new goods wait with it
                               ("6C21K8A3", w.clerk_ctx, "bad_state"),     # goods were received into it
                               ("2208D3J8", w.clerk_ctx, "bad_state"),     # imported from the old system
                               ("6C21K9B2", w.clerk_ctx, "not_found"),
                               ("6C21K9B1", w.ctx, "forbidden")):          # not the floor worker
            with pytest.raises(DomainError) as e:
                w.do("undo_tag_adoption", ctx=ctx, code=code)
            assert e.value.code == err, code
        with pytest.raises(DomainError) as e:       # the ERP learns why the code cannot be a barcode
            w.do("add_item_barcodes", ctx=w.clerk_ctx, erp_system_id=w.none, erp_code="SKRUTKA-6", barcodes=["6C21K9B1"])
        assert (e.value.code, e.value.data) == ("code_taken", {"codes": ["6C21K9B1"]})
        w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=got["new_goods_id"], note="kód výrobcu, nie nálepka")
        assert w.do("undo_tag_adoption", ctx=w.clerk_ctx, code="6c21k9b1") == {"code": "6C21K9B1", "undone": True}
        with w.db.connect() as c:
            assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '6C21K9B1'")
        assert w.do("add_item_barcodes", ctx=w.clerk_ctx, erp_system_id=w.none, erp_code="SKRUTKA-6",
                    barcodes=["6C21K9B1"])["added"] == ["6C21K9B1"]
        with w.db.connect() as c:
            assert c.scalar(f"SELECT item_id FROM {S}.item_barcode WHERE barcode = '6C21K9B1'") == ean
            assert check(c) == {}
    finally:
        w.set("foreign_tag_pattern", "")


def test_ean8_of_the_label_shape_stays_a_barcode(ti):
    """Review v19 H2 (T13): the workshop shape matches about every fourth 8-digit number, so also an EAN-8 — a code with
    a correct GS1 check digit is a maker's barcode: New goods learns it, no tag is adopted from it."""
    from stowmesh.core import gtin_valid
    w = ti
    ean8 = "21011238"                               # day 01, a valid EAN-8
    assert gtin_valid(ean8) and re.fullmatch(KOD, ean8)
    w.set("foreign_tag_pattern", KOD)
    try:
        r = _new_goods(w, ean8)
        with w.db.connect() as c:
            row = c.one(f"SELECT barcode, tag_code FROM {S}.new_goods WHERE id = %(i)s", {"i": r["new_goods_id"]})
            assert (row.barcode, row.tag_code) == (ean8, None)
            assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": ean8})
        with pytest.raises(DomainError) as e:       # not taken as a label in receiving either
            w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
                {"item_id": save(w, sku="EAN8-TEST", name="EAN-8"), "qty": 1, "location_id": w.a2, "tag_code": ean8}])
        assert e.value.code == "bad_tag"
        assert not gtin_valid("21011239") and re.fullmatch(KOD, "21011239")   # a wrong check digit: still a label
    finally:
        w.set("foreign_tag_pattern", "")


def test_foreign_pattern_is_a_setting_of_one_warehouse(ti):
    """Review v19 H2: set_setting checks the pattern and reports overlaps; the pattern of another warehouse does not
    adopt codes here."""
    w = ti
    with pytest.raises(DomainError) as e:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="foreign_tag_pattern", value="[0-9")
    assert e.value.code == "bad_setting"
    with pytest.raises(DomainError) as e:            # would match an empty code
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="foreign_tag_pattern", value="[0-9]*")
    assert e.value.code == "bad_setting"
    try:
        r = w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="foreign_tag_pattern", value=KOD)
        assert r["value"] == KOD and set(r["matches"]) == {"adopted", "locations", "skus", "barcodes"}
        assert r["matches"]["skus"] >= 1            # 6C21K000 from the test above has the shape
    finally:
        w.set("foreign_tag_pattern", "")
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="WKOD", name="Iný sklad"))
        _insert(c, "setting", dict(warehouse_id=wh2, name="foreign_tag_pattern", value=KOD), returning=False)
    try:
        kabel = save(w, sku="KABEL-5", name="Kábel 5")
        with pytest.raises(DomainError) as e:
            w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
                {"item_id": kabel, "qty": 1, "location_id": w.a2, "tag_code": "6C21K8B1"}])
        assert e.value.code == "bad_tag"
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.setting WHERE warehouse_id = %(w)s", {"w": wh2})
            c.execute(f"DELETE FROM {S}.warehouse WHERE id = %(w)s", {"w": wh2})


def test_foreign_pattern_is_a_simple_shape(ti):
    """The pattern of foreign labels is only a simple shape and long codes are never compared with it."""
    import time
    from stowmesh.core import foreign_tag_shape, simple_pattern
    w = ti
    for ok in (KOD, "[A-Z0-9]{8}", r"\d{6}[A-Z]{2}", "AB-[0-9]{4}|CD-[0-9]{5}", "^X[0-9]+$"):
        assert simple_pattern(ok), ok
    for bad in ("(a+)+", "(a|aa)*", "([A-Z]{2})+", r"(\d+)*X", r"(a)\1", "(?=A)A", "(?i)a", "a**", "a{1,2}{3}",
                "a*" * 3, "(" * 7 + "a" + ")" * 7):
        assert not simple_pattern(bad), bad
        with pytest.raises(DomainError) as e:
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="foreign_tag_pattern", value=bad)
        assert e.value.code == "bad_setting"
    with w.db.begin() as c:                          # a slow pattern written before the check is ignored
        c.execute(f"DELETE FROM {S}.setting WHERE warehouse_id = %(w)s AND name = 'foreign_tag_pattern'", {"w": w.wh})
        _insert(c, "setting", dict(warehouse_id=w.wh, name="foreign_tag_pattern", value="(A+)+B"), returning=False)
    try:
        with w.db.connect() as c:
            t0 = time.perf_counter()
            assert not foreign_tag_shape(c, "A" * 40 + "C", w.wh)
            assert time.perf_counter() - t0 < 1
    finally:
        w.set("foreign_tag_pattern", "")
    try:
        w.set("foreign_tag_pattern", "[A-Z]+")
        with w.db.connect() as c:
            assert foreign_tag_shape(c, "A" * 20, w.wh) and not foreign_tag_shape(c, "A" * 21, w.wh)
    finally:
        w.set("foreign_tag_pattern", "")


def test_live_is_a_setting(ti):
    """Review v19 M5: live is switched by set_setting (not by SQL); then the opening balance is refused."""
    w = ti
    it = save(w, sku="LIVE-1", name="Ostrá prevádzka")
    try:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="live", value="1")
        with pytest.raises(DomainError) as e:
            w.do("opening", ctx=w.boss_ctx, location_id=w.a1, item_id=it, qty=1, migration_id=9201)
        assert e.value.code == "live"
        with pytest.raises(DomainError) as e:
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="live", value="2")
        assert e.value.code == "bad_setting"
        with pytest.raises(DomainError) as e:       # a warehouse in operation does not go back
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="live", value="0")
        assert e.value.code == "bad_setting"
        with w.db.connect() as c:
            assert c.scalar(f"SELECT value FROM {S}.setting WHERE warehouse_id = %(w)s AND name = 'live'",
                            {"w": w.wh}) == "1"
    finally:
        w.set("live", "0")


def test_imported_code_is_never_a_barcode_or_location(ti):
    w = ti
    imp(w, ["5519FFAOP"])
    it = save(w, sku="PODLOZKA", name="Podložka")
    with w.db.connect() as c:
        ref = c.scalar(f"SELECT erp_code FROM {S}.erp_item_ref WHERE item_id = %(i)s", {"i": it})
    r = w.do("add_item_barcodes", ctx=w.clerk_ctx, erp_system_id=w.none, erp_code=ref,
             barcodes=["5519FFAOP", "8580000000024"])
    assert (r["added"], r["skipped_barcodes"]) == (["8580000000024"], ["5519FFAOP"])
    assert save(w, item_id=it, sku="PODLOZKA", name="Podložka", barcodes=["5519FFAOP"]) == it
    with w.db.connect() as c:
        assert c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": it}) == ["8580000000024"]
    # a location with a taken-over code (written outside commands) is a deviation for the invariant checker
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        bad = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="5519FFAOP", kind="storage"))
    try:
        with w.db.connect() as c:
            assert check(c).get("21_tag_import") == [bad]
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.location WHERE id = %(l)s", {"l": bad})
