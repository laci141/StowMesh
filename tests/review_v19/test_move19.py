"""One physical source per suggestion, no tag substitution, no phantom claims."""
from stowmesh.api.scan import classify
from stowmesh.domain import _insert
from stowmesh.putaway import suggest
from tests.conftest import ins
from tests.test_fefo import _item
from tests.test_putaway import _client


def test_one_sku_on_two_ramps_keeps_both_routes(world):
    w = world
    code, item = _item(w)
    with w.db.begin() as c:
        z = ins(c, "zone", warehouse_id=w.wh, code="H9", name="Hall 9")
        other = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="H9-RAMP", kind="receiving")
        shelf = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="H9-01", kind="storage")
    for to in (w.a1, shelf, other, None):
        w.received_stock(code, 1, to=to)
    client, headers = _client(w)

    def suggestions(**params):
        r = client.get("/v1/work/putaway", params={"item_id": item, **params}, headers=headers)
        assert r.status_code == 200
        return {x["place_code"]: x["suggestion"]["location_code"] for x in r.json()["rows"]}
    by_source = {**suggestions(location_id=w.dock), **suggestions(location_id=other)}
    assert by_source == {"PRIJEM": "A-01", "H9-RAMP": "H9-01"}
    assert suggestions() == by_source


def test_exact_ean_beats_fuzzy_tag(world):
    w = world
    tag = "21O11238"  # O, not zero
    ean = "21011238"
    w.do("import_tags", w.clerk_ctx, codes=[tag], source="legacy")
    w.received_stock("Y200", 1, tag_code=tag, to=w.a2)
    with w.db.begin() as c:
        ins_row = {"item_id": w.x, "barcode": ean}
        _insert(c, "item_barcode", ins_row, returning=False)
        got = classify(c, ean, w.wh, "item")
        assert got["kind"] == "item" and got["items"][0]["item_id"] == w.x
        assert got["code"] == ean and got["corrected_from"] is None, got


def test_home_counter_must_not_hold_a_place(world):
    w = world
    code, item = _item(w)
    w.received_stock(code, 1, to=w.a1)
    w.received_stock(code, 1)
    w.do("mark_full", location_id=w.a1, item_id=item)
    client, headers = _client(w)
    r = client.get("/v1/work/putaway", headers=headers)
    assert r.status_code == 200 and r.json()["total"] >= 1
    with w.db.connect() as c:
        rows = c.all("SELECT location_id FROM stowmesh.putaway_reserve WHERE item_id=%(i)s", {"i": item})
    assert not rows, rows


def test_empty_mark_not_reused_after_fill_and_drain(world):
    w = world
    code, item = _item(w)
    original = w.received_stock(code, 1, to=w.a2)
    w.do("mark_full", location_id=w.a2, item_id=item)
    with w.db.begin() as c:
        z = c.scalar("SELECT zone_id FROM stowmesh.location WHERE code='A-01'")
        loc = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="A-020", kind="storage", walk_seq=1)
    w.do("mark_full", location_id=loc, item_id=item)
    # A worker frees the space physically, the item is stored and later leaves.
    mid = w.do("putaway", stock_id=original["to_stock_id"], qty=1, to_location_id=loc)
    w.do("putaway", stock_id=mid["to_stock_id"], qty=1, to_location_id=w.a2)
    with w.db.connect() as c:
        got = suggest(c, w.wh, [item])[item]
    assert got["location_id"] == loc, got
