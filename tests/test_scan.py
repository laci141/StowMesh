"""GET /v1/scan (review v19 H1, M6, M7): one rule on the server for what a scanned code is, the same for every screen of
the scanner — a matrix of codes × contexts (T1 on the server) and the lookup of a foreign label not adopted yet (T2)."""
import json
import pathlib

import pytest

from stowmesh.api.scan import classify
from stowmesh.core import parse_tag, tag_code
from stowmesh.domain import DomainError, _insert
from tests.test_new_goods import photo
from tests.test_putaway import _client

S = "stowmesh"
# AI review v19 #2 A12: the matrix of codes is shared with the fake server of the app (app/test/scan_matrix_test.dart)
MATRIX = json.loads((pathlib.Path(__file__).parent / "scan_matrix.json").read_text(encoding="utf-8"))
KOD = MATRIX["world"]["pattern"]                     # the workshop label: date + tenths of a second
EAN13 = "8580000000024"
EAN8_KOD = "21011238"                                # a valid EAN-8 of the label shape


@pytest.fixture(scope="module")
def sw(world):
    w = world
    with w.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=w.x, barcode=EAN13), returning=False)
        w.ambiguous = _insert(c, "item", dict(owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s",
                                                                 {"i": w.x}), sku="A-03", name="Kód ako miesto"))
    w.do("import_tags", ctx=w.clerk_ctx, codes=MATRIX["world"]["imported"], source="dochadzka")
    w.full, w.empty = w.tags(2)
    for t in MATRIX["world"]["tags"]:
        w.received_stock("X100", 2, to=w.a1, tag_code=w.full if t["code"] == "{full}" else t["code"])
    w.set("foreign_tag_pattern", KOD)
    return w


def _kind(w, code, context="any", wh=True):
    with w.db.connect() as c:
        return classify(c, code, w.wh if wh else None, context)


def test_matrix_of_codes_and_contexts(sw):
    w = sw
    bad_digit = w.empty[:-1] + str((int(w.empty[-1]) + 1) % 10)
    names = {"{full}": w.full, "{empty}": w.empty, "{bad_digit}": bad_digit, "{never_printed}": tag_code(900000000)}
    for case in MATRIX["cases"]:
        code = names.get(case["code"], case["code"])
        got = {ctx: _kind(w, code, ctx) for ctx in ("any", "place", "item")}
        assert [got[ctx]["kind"] for ctx in ("any", "place", "item")] == [case["any"], case["place"], case["item"]], code
        r = got["any"]
        for key in ("adopt", "reason", "suggested", "gs1"):
            if key in case:
                assert r[key] == case[key], (code, key)
        if "matches" in case:
            assert r["matches"] == case["matches"], code
    r = _kind(w, "A-03", "item")
    assert r["matches"] == ["location", "item"] and r["items"][0]["item_id"] == w.ambiguous
    assert _kind(w, "6C21K8A3")["adopt"] is True and _kind(w, "IMP-77")["adopt"] is False
    assert _kind(w, bad_digit)["reason"] == "check_digit"
    assert _kind(w, tag_code(900000000))["reason"] == "not_printed"
    with w.db.connect() as c:                               # a classification adopts nothing
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '6C21K8A3'")


def test_tag_row_and_typo(sw):
    w = sw
    r = _kind(w, w.full)
    assert r["location"]["code"] == w.full and r["location"]["parent_id"] == w.a1 and r["other_warehouse"] is False
    r = _kind(w, "A-O1")                                    # O typed for 0: only a suggestion (#2 A2)
    assert (r["kind"], r["code"], r["corrected_from"], r["suggested"]) == ("unknown", "A-O1", None, "A-01")
    assert (r["suggestion"]["kind"], r["suggestion"]["location"]["code"]) == ("location", "A-01")


def test_place_of_another_warehouse(sw):
    w = sw
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W2", name="Iný sklad"))
    try:
        with w.db.connect() as c:
            r = classify(c, "A-02", wh2, "place")
        assert r["kind"] == "location" and r["other_warehouse"] is True
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.warehouse WHERE id = %(w)s", {"w": wh2})


def test_http_one_call_per_scan(sw):
    w = sw
    client, h = _client(w)
    r = client.get("/v1/scan", headers=h, params={"code": "]E0" + EAN13, "warehouse_id": w.wh, "context": "item"})
    assert r.status_code == 200 and r.json()["kind"] == "item" and r.json()["items"][0]["sku"] == "X-100"
    assert client.get("/v1/scan", headers=h, params={"code": "X", "context": "box"}).status_code == 422


def test_lookup_of_a_label_not_adopted_says_not_in_the_system(sw):
    """M6 (T2): a lookup step (tag_move, a task, packing) with a code of the label shape not adopted yet answers like
    for any unknown tag — not "not a tag code" — and adopts nothing."""
    w = sw
    with pytest.raises(DomainError) as e:
        w.do("tag_move", tag_code="6C21K8B7", to_location_id=w.a2)
    assert e.value.code == "not_found"
    with w.db.connect() as c:
        assert parse_tag(c, "6c21k8b7", wh=w.wh, lookup=True) == "6C21K8B7"
        with pytest.raises(DomainError) as e:               # a lookup never takes an EAN-8 for a label
            parse_tag(c, EAN8_KOD, wh=w.wh, lookup=True)
        assert e.value.code == "bad_tag"
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '6C21K8B7'")


def test_pick_with_a_label_not_adopted_says_the_tag_is_not_in_the_system(sw):
    """M6 (T2): the pick of a task with a code of the label shape not adopted yet — the same answer as tag_move."""
    w = sw
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("E"),
               erp_doc_no="E", lines=[("1", "X100", 1)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    pid = w.do("open_parcel", order_id=oid, sscc="940000000000000191")["parcel_id"]
    with w.db.connect() as c:
        aid = c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})
    for code, want in (("6C21K8C5", "unknown_tag"), (EAN8_KOD, "bad_tag")):
        with pytest.raises(DomainError) as e:
            w.do("pick", task_id=w.task(aid), qty=1, parcel_id=pid, tag_code=code)
        assert e.value.code == want, code
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '6C21K8C5'")


def test_V4_a_valid_ean_is_never_corrected_to_a_similar_tag(sw):
    """External review v19 V4: the maker's EAN-8 21021237 and a label 2102I237 (I for 1) holding other goods — the
    scan of the box is not the tag, neither on /v1/scan nor on /v1/locations, so Hromadný presun moves nothing."""
    w = sw
    ean, tag = "21021237", "2102I237"
    w.received_stock("Y200", 2, to=w.a2, tag_code=tag, adopt=True)   # the label shape of the warehouse: adopted
    assert _kind(w, tag, "item")["kind"] == "tag"
    r = _kind(w, ean, "item")
    assert (r["kind"], r["location"], r["corrected_from"]) == ("unknown", None, None)
    client, h = _client(w)
    got = client.get("/v1/locations", headers=h, params={"code": ean, "typed": "true"}).json()
    assert (got["rows"], got["corrected_from"]) == ([], None)
    got = client.get("/v1/locations", headers=h, params={"code": "]E0" + ean}).json()   # also with the AIM prefix
    assert got["rows"] == []
    assert _kind(w, "2102I23", "any")["corrected_from"] is None   # not a code of anything: nothing to correct to


def test_V4_an_exact_item_code_beats_a_similar_tag(sw):
    """V4: a barcode of a known item that differs from a tag only in O/0 is the item, never the corrected tag."""
    w = sw
    ean, tag = "96385074", "963850O4"
    w.do("import_tags", ctx=w.clerk_ctx, codes=[tag], source="legacy")
    w.received_stock("Y200", 1, to=w.a3, tag_code=tag)
    with w.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=w.x, barcode=ean), returning=False)
    r = _kind(w, ean, "place")
    assert (r["kind"], r["code"], r["corrected_from"], r["location"]) == ("item", ean, None, None)
    assert _kind(w, "963850o4", "place")["kind"] == "tag"         # the tag itself is still found
    assert _kind(w, "A-O1")["suggested"] == "A-01"                # a typed place is still suggested


def test_S4_sku_in_small_letters_is_the_item_on_every_database(sw):
    """S4: x-100 is X-100 for the scan as for new goods (PostgreSQL compares case); a known SKU of the label shape is
    the item, not a tag, and new goods refuse it as known."""
    from stowmesh.new_goods import known_item
    w = sw
    with w.db.connect() as c:
        assert [i["item_id"] for i in classify(c, "x-100", w.wh, "item")["items"]] == [known_item(c, "x-100").id]
    sku = "1C01A0B1"                                               # the shape of the workshop label (KOD)
    with w.db.begin() as c:
        item = _insert(c, "item", dict(owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s",
                                                         {"i": w.x}), sku=sku, name="SKU like a label"))
    assert _kind(w, sku)["kind"] == "item" and _kind(w, sku.lower(), "item")["items"][0]["item_id"] == item
    with pytest.raises(DomainError) as e:
        w.do("capture_new_goods", qty=1, location_id=w.a1, barcode=sku, photos=[photo()])
    assert e.value.code == "known_item" and e.value.data["item_id"] == item


def test_V11_a_place_of_two_warehouses_is_not_chosen_by_chance(sw):
    """V11: A-01 in W1 and W2; a scan without the warehouse answers no place (reason warehouse_required, both
    warehouses), with the warehouse its own place."""
    w = sw
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W3", name="Tretí sklad"))
        z = _insert(c, "zone", dict(warehouse_id=wh2, code="A", name="A"))
        loc = _insert(c, "location", dict(warehouse_id=wh2, zone_id=z, code="A-01", kind="storage"))
    try:
        r = _kind(w, "A-01", "place", wh=False)
        assert (r["kind"], r["location"], r["reason"], r["warehouses"]) == ("unknown", None, "warehouse_required",
                                                                            sorted([w.wh, wh2]))
        with w.db.connect() as c:
            assert classify(c, "A-01", wh2, "place")["location"]["location_id"] == loc
        assert _kind(w, "A-01", "place")["location"]["location_id"] == w.a1
        client, h = _client(w)
        assert sorted(client.get("/v1/auth/me", headers=h).json()["warehouse_ids"]) == sorted([w.wh, wh2])
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.location WHERE id = %(l)s", {"l": loc})
            c.execute(f"DELETE FROM {S}.zone WHERE id = %(z)s", {"z": z})
            c.execute(f"DELETE FROM {S}.warehouse WHERE id = %(w)s", {"w": wh2})


def test_A3_a_mistyped_ean8_becomes_a_label_only_when_confirmed(sw):
    """AI review v19 #2 A3 (the reviewer's test, adapted): 21011239 is an EAN-8 with a wrong check digit of the label
    shape. A move into it without the person's yes is refused and adopts nothing; /v1/scan says it would be adopted."""
    w = sw
    assert _kind(w, "21011239", "place")["adopt"] is True
    sid = w.received_stock("X100", 1)["stock_id"]
    with pytest.raises(DomainError) as e:
        w.do("putaway", stock_id=sid, qty=1, to_location_id=w.a2, tag_code="21011239")
    assert e.value.code == "adopt_needed"
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '21011239'")
    w.do("putaway", stock_id=sid, qty=1, to_location_id=w.a2, tag_code="21011239", adopt=True)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT source FROM {S}.tag_import WHERE code = '21011239'") == "scan"
    assert _kind(w, "21011239", "place")["kind"] == "tag"


def test_A2_a_new_label_next_to_an_old_one_is_itself_and_a_taken_over_code_is_never_corrected(sw):
    """AI review v19 #2 A2: the old codes differ in the last character — a scan of the new label 6C21K8BO is that code
    (a label to adopt) and the old 6C21K8B0 is not even suggested, on /v1/scan nor /v1/locations (Tag store), typed or
    not: a code of the shape of a label is never corrected; a code taken over (tag_import) neither."""
    w = sw
    w.do("import_tags", ctx=w.clerk_ctx, codes=["6C21K8B0", "6C21K8CO"], source="dochadzka")
    w.received_stock("X100", 1, to=w.a1, tag_code="6C21K8B0")
    r = _kind(w, "6C21K8BO", "place")
    assert (r["kind"], r["code"], r["adopt"], r["suggested"]) == ("new_tag", "6C21K8BO", True, None)
    assert r["suggestion"] is None and r["location"] is None
    client, h = _client(w)
    for typed in ({}, {"typed": "true"}):
        r = client.get("/v1/locations", params={"code": "6C21K8BO", **typed}, headers=h).json()
        assert (r["rows"], r["code"], r["corrected_from"]) == ([], "6C21K8BO", None)
    r = client.get("/v1/scan/batch", params=[("code", "6C21K8BO")], headers=h).json()["rows"][0]
    assert (r["kind"], r["suggested"]) == ("new_tag", None)
    with w.db.begin() as c:
        _insert(c, "location", dict(warehouse_id=w.wh, zone_id=c.scalar(
            f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1}), code="6C21K8C0", kind="storage"))
    r = _kind(w, "6C21K8CO", "place")                       # in tag_import: itself, not the place 6C21K8C0
    assert (r["kind"], r["code"], r["suggested"]) == ("new_tag", "6C21K8CO", None)


def test_A21_one_call_for_the_codes_of_a_photo_a_card_and_new_goods(sw):
    """AI review v19 #2 A21: Shelf check asks all codes of a photo at once; Loans gets the borrower and New goods the
    waiting rows in the same answer as the code."""
    w = sw
    client, h = _client(w)
    r = client.get("/v1/scan/batch", params=[("code", "X-100"), ("code", "a-01"), ("code", "X-100"), ("code", "ZZZ-1")],
                   headers=h)
    assert r.status_code == 200, r.text
    assert [(x["asked"], x["kind"]) for x in r.json()["rows"]] == [("X-100", "item"), ("a-01", "location"),
                                                                     ("ZZZ-1", "unknown")]
    assert client.get("/v1/scan/batch", params=[("code", "x" * 201)], headers=h).status_code == 422
    one = client.get("/v1/scan", params={"code": "ZZZ-1", "new_goods": "true"}, headers=h).json()
    assert one["new_goods_waiting"] == 0 and "borrower" not in one


GTIN = "09506000134352"                              # the GS1 example GTIN (EAN13 above has no valid check digit)
GS = "\x1d"


@pytest.fixture(scope="module")
def gw(sw):
    with sw.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=sw.x, barcode=GTIN[1:]), returning=False)
    return sw


@pytest.mark.parametrize("code,data", [
    (f"]C101{GTIN}17311231" + f"10AB-7{GS}21S99", dict(lot="AB-7", expiry="2031-12-31", serial="S99")),
    (f"]C11731123110AB-7{GS}01{GTIN}", dict(lot="AB-7", expiry="2031-12-31")),        # 17 and 10 before 01
    (f"(17)270200(01){GTIN}", dict(expiry="2027-02-28")),                              # day 00 = end of the month
    (f"]d202{GTIN}3724", dict(count=24)),                                              # a carton: content + count
    (f"]Q301{GTIN}21SN1{GS}10L", dict(lot="L", serial="SN1")),
    (f"https://gs1.example.com/01/{GTIN}/10/A%2F1?17=311130&21=X", dict(lot="A/1", expiry="2031-11-30", serial="X")),
])
def test_A11_gs1_in_any_order_keeps_lot_expiry_serial_and_count(gw, code, data):
    """AI review v19 #2 A11 (C12): a GS1 code is the item of its GTIN whatever the order of the AIs, and /v1/scan returns
    the lot, the expiry, the serial and the count — the separator GS keeps AI 10 and 21 apart."""
    w = gw
    r = _kind(w, code, "item")
    assert r["kind"] == "item" and r["items"][0]["item_id"] == w.x, code
    assert r["gs1"] == dict(gtin=GTIN, lot=None, expiry=None, serial=None, count=None, sscc=None) | data, code


def test_A11_sscc_upc11_and_http(gw):
    w = gw
    sscc = "106141411234567897"
    r = _kind(w, f"]C100{sscc}")                           # a pallet of a supplier: no item, but the SSCC is read
    assert r["kind"] == "unknown" and r["gs1"]["sscc"] == sscc and r["gs1"]["gtin"] is None
    assert _kind(w, f"(00){sscc[:-1]}0")["gs1"] is None        # a wrong check digit is not GS1 data
    assert _kind(w, EAN13)["gs1"] is None and _kind(w, "A-01")["gs1"] is None
    with w.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=w.x, barcode="036000291452"), returning=False)
    try:                                                    # UPC-A read without its leading zero
        r = _kind(w, "36000291452", "item")
        assert r["kind"] == "item" and r["items"][0]["item_id"] == w.x
        assert _kind(w, "36000291453", "item")["kind"] == "unknown"     # only with a valid check digit
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.item_barcode WHERE barcode = '036000291452'")
    client, h = _client(w)
    r = client.get("/v1/scan", headers=h, params={"code": f"]C101{GTIN}10LOT{GS}17311231", "context": "item"}).json()
    assert r["kind"] == "item" and (r["gs1"]["lot"], r["gs1"]["expiry"]) == ("LOT", "2031-12-31")
