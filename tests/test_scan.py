"""GET /v1/scan (review v19 H1, M6, M7): one rule on the server for what a scanned code is, the same for every screen of
the scanner — a matrix of codes × contexts (T1 on the server) and the lookup of a foreign label not adopted yet (T2)."""
import pytest

from stowmesh.api.scan import classify
from stowmesh.core import parse_tag, tag_code
from stowmesh.domain import DomainError, _insert
from tests.test_putaway import _client

S = "stowmesh"
KOD = r"[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}"     # the workshop label: date + tenths of a second
EAN13 = "8580000000024"
EAN8_KOD = "21011238"                                # a valid EAN-8 of the label shape


@pytest.fixture(scope="module")
def sw(world):
    w = world
    with w.db.begin() as c:
        _insert(c, "item_barcode", dict(item_id=w.x, barcode=EAN13), returning=False)
        w.ambiguous = _insert(c, "item", dict(owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s",
                                                                 {"i": w.x}), sku="A-03", name="Kód ako miesto"))
    w.do("import_tags", ctx=w.clerk_ctx, codes=["IMP-77"], source="dochadzka")
    w.full, w.empty = w.tags(2)
    w.received_stock("X100", 2, to=w.a1, tag_code=w.full)
    w.set("foreign_tag_pattern", KOD)
    return w


def _kind(w, code, context="any", wh=True):
    with w.db.connect() as c:
        return classify(c, code, w.wh if wh else None, context)


def test_matrix_of_codes_and_contexts(sw):
    w = sw
    bad_digit = w.empty[:-1] + str((int(w.empty[-1]) + 1) % 10)
    cases = [  # code, any, place, item
        (w.full, "tag", "tag", "tag"),                      # a tag with goods: the goods in an item step
        (w.empty, "new_tag", "new_tag", "new_tag"),         # printed, not used yet
        ("IMP-77", "new_tag", "new_tag", "new_tag"),        # adopted from the original system (Z72)
        ("6C21K8A3", "new_tag", "new_tag", "new_tag"),      # the shape of the labels of the warehouse (Z93)
        (EAN8_KOD, "unknown", "unknown", "unknown"),        # a maker's EAN-8 is never a label (H2)
        (EAN13, "item", "item", "item"),
        ("0" + EAN13, "item", "item", "item"),              # a GTIN-14 of the same number
        ("X-100", "item", "item", "item"),
        ("a-01", "location", "location", "location"),
        ("A-03", "location", "location", "item"),           # an SKU that is also a place: by the step
        (bad_digit, "bad_tag", "bad_tag", "bad_tag"),
        (tag_code(900000000), "bad_tag", "bad_tag", "bad_tag"),     # never printed
        ("ZZZ-1", "unknown", "unknown", "unknown"),
    ]
    for code, *want in cases:
        got = [_kind(w, code, ctx)["kind"] for ctx in ("any", "place", "item")]
        assert got == want, code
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
    r = _kind(w, "A-O1")                                    # O typed for 0
    assert (r["kind"], r["code"], r["corrected_from"]) == ("location", "A-01", "A-O1")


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
