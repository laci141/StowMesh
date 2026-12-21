"""Foreign labels (Z72): codes already stuck on from the original system are taken over (import_tags) and then act as
TG… tags — initial stock, receipt, putaway into a tag, tag move and issue from it."""
import base64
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
    """Z93 (Peter 21.12.): the workers keep printing their own labels (the old code from the date and time) — a code of
    that shape is a tag on its first use, no import needed; another shape, a location, SKU or barcode is not."""
    w = ti
    kabel = save(w, sku="KABEL-3", name="Kábel 3x1,5")
    save(w, sku="6C21K000", name="Artikel s tvarom štítku")
    w.set("foreign_tag_pattern", KOD)
    try:
        client, h = _client(w)                      # the scanner takes such a code as a tag, like TG…
        assert client.get("/v1/auth/me", headers=h).json()["tag_patterns"] == [KOD]
        got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
            {"item_id": kabel, "qty": 50, "location_id": w.a2, "tag_code": "6c21k8a3"}])    # printed 21.12.2026
        assert tag(w, "6C21K8A3").parent_id == w.a2 and got["lines"][0]["stock"]
        assert tag(w, "6C21K8A3").tag_item_id == kabel and w.stock(tag(w, "6C21K8A3").id, kabel) == (50, 0)
        with w.db.connect() as c:
            r = c.one(f"SELECT source, imported_by FROM {S}.tag_import WHERE code = '6C21K8A3'")
            assert (r.source, r.imported_by) == ("scan", w.ctx.user_id)
        free = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[{"item_id": kabel, "qty": 5, "location_id": w.a2}])
        w.do("putaway", stock_id=free["lines"][0]["stock"][0]["stock_id"], qty=5, tag_code="6C21K8A4")  # marking
        assert w.stock(tag(w, "6C21K8A4").id, kabel) == (5, 0)
        for code in ("6C21K8A3",                    # already a tag of these goods: the second piece needs a new label
                     "6C41K8A5",                    # day 41 — not the shape
                     "6C21K000"):                   # an SKU
            with pytest.raises(DomainError) as e:
                w.do("capture_new_goods", qty=1, warehouse_id=w.wh, barcode="8580000009991", tag_code=code,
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
