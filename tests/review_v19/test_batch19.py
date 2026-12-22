"""Cross-layer acceptance tests for the scanner. Keep the tag_required guard."""
from pathlib import Path

import pytest

from stowmesh.api.scan import classify
from stowmesh.api.waves import run_detail
from stowmesh.domain import DomainError
from stowmesh.new_goods import known_item
from tests.conftest import ins
from tests.test_e4 import _cart, _order


def test_tagged_batch_scanner_contract(world):
    """Replay both command shapes. Guard the scanner call site until a widget test covers its full wire payload."""
    w = world
    w.set("tags_enabled", "1")
    with w.db.begin() as c:
        c.execute("UPDATE stowmesh.item SET tag_tracked=%(v)s WHERE id=%(i)s", {"i": w.x, "v": True})
    tag = w.tags(1)[0]
    w.received_stock("X100", 2, to=w.a1, tag_code=tag)
    _cart(w, "CART-19")
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Batch", "pick": "batch", "sort_at": "PRIJEM"}])
    oid = _order(w, [("1", "X100", 1)])
    rid, = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[oid], release=True)["runs"]
    w.do("assign_run", w.boss_ctx, run_id=rid, user_id=w.worker)
    w.do("start_run", run_id=rid, cart_code="CART-19")
    with w.db.connect() as c:
        g, = run_detail(c, rid)["collect"]
        assert g["location_id"] == classify(c, tag, w.wh)["location"]["location_id"]
    move = dict(run_id=rid, item_id=g["item_id"], qty=str(g["qty"]))
    with pytest.raises(DomainError) as err:
        w.do("collect_stop", **move, location_id=g["location_id"])
    assert err.value.code == "tag_required"
    assert int(w.do("collect_stop", **move, tag_code=tag)["stop_left"]) == 0
    source = Path("app/lib/screens/cart_run.dart").read_text(encoding="utf-8")
    payload = source.split("WorkStep('collect_stop',", 1)[1].split("}));", 1)[0]
    assert "'tag_code'" in payload, "collect_stop needs the scanned tag when collecting tagged stock"


def test_sku_identity_agrees_with_new_goods(world):
    with world.db.connect() as c:
        known = known_item(c, "x-100")
        scan = classify(c, "x-100", world.wh, "item")
    assert known.id == world.x
    assert [i["item_id"] for i in scan["items"]] == [known.id]


def test_two_warehouses_need_explicit_choice(world):
    with world.db.begin() as c:
        w2 = ins(c, "warehouse", code="W2", name="Second")
        z = ins(c, "zone", warehouse_id=w2, code="A", name="A")
        ins(c, "location", warehouse_id=w2, zone_id=z, code="A-01", kind="storage")
        assert classify(c, "A-01", w2, "place")["location"]["warehouse_id"] == w2
        unscoped = classify(c, "A-01", None, "place")
    assert unscoped["kind"] != "location" or not unscoped["location"], "Unscoped scan selected a warehouse"


def test_valid_ean_must_not_move_similar_foreign_tag(world):
    from stowmesh.api.reads import find_locations
    from stowmesh.core import gtin_valid
    from tests.test_scan import KOD
    w = world
    w.set("foreign_tag_pattern", KOD)
    ean, tag = "21011238", "2101I238"
    assert gtin_valid(ean) and not gtin_valid(tag)
    w.received_stock("Y200", 2, to=w.a1, tag_code=tag, adopt=True)   # #2 A3: the person confirmed a new label
    with w.db.connect() as c:
        assert classify(c, tag, w.wh, "item")["kind"] == "tag"
        scan = classify(c, ean, w.wh, "item")
        rows, _, _ = find_locations(c, ean, {"c": ean})
    assert (scan["kind"], [r.code for r in rows]) == ("unknown", [])
