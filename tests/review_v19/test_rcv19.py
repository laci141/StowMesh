"""Integrity across the new-goods queue and stock receipts."""
from stowmesh import new_goods
from stowmesh.api.scan import classify
from stowmesh.domain import DomainError
from tests.conftest import world  # noqa: F401
from tests.test_new_goods import capture, ng, photo, resolve, row  # noqa: F401
from tests.test_unexpected_receipt import receipt, unexpected


def test_rejected_companion_is_not_received(ng, monkeypatch):
    w = ng
    code = "BOX-DUP-19"
    g = capture(w, barcode=code, location_id=w.a1, photos=[photo()])
    h = capture(w, barcode=code, location_id=w.a2, qty=4)
    other = h["new_goods_id"]
    waiting_same = new_goods._waiting_same
    before = w.stock(w.a2, w.kotva)[0]

    def concurrent_rejection(*args, **kwargs):
        ids = waiting_same(*args, **kwargs)
        if other in ids:
            w.do("reject_new_goods", ctx=w.boss_ctx, new_goods_id=other, note="Returned")
        return ids

    # A second transaction commits between discovery and the lock of a companion.
    monkeypatch.setattr(new_goods, "_waiting_same", concurrent_rejection)
    try:
        resolve(w, g["new_goods_id"], item_id=w.kotva)
    except DomainError:
        pass
    assert (row(w, other).status, w.stock(w.a2, w.kotva)[0] - before) == ("rejected", 0)


def test_pairing_after_rescanning_waiting_tag_cannot_double_stock(world):
    w = world
    tag = w.tags(1)[0]
    g = unexpected(w, qty=2, location_id=w.a1, tag_code=tag)
    doc = receipt(w, "X100", 2)
    line = doc["lines"][0]["line_id"]
    try:
        w.do("receive", inbound_line_id=line, qty=2, location_id=w.a2, tag_code=tag)
    except DomainError as exc:
        assert exc.code == "tag_used"
    try:
        resolve(w, g["new_goods_id"], inbound_line_id=line)
    except DomainError:
        pass
    with w.db.connect() as c:
        qty = c.scalar("SELECT qty_received FROM stowmesh.inbound_line WHERE id=%(i)s", {"i": line})
        parent = c.scalar("SELECT parent_id FROM stowmesh.location WHERE code=%(c)s", {"c": tag})
    assert (qty, parent) == (2, w.a1)


def test_unexpected_pairing_requires_the_original_item(world):
    w = world
    g = unexpected(w, qty=1, location_id=w.a3)
    line = receipt(w, "Y200", 1)["lines"][0]["line_id"]
    try:
        resolve(w, g["new_goods_id"], item_id=w.y, inbound_line_id=line)
    except DomainError as exc:
        assert exc.code == "wrong_item"
    r = row(w, g["new_goods_id"])
    assert (r.item_id, r.status) == (w.x, "waiting")


def test_known_sku_beats_foreign_pattern_in_both_paths(ng):
    w = ng
    sku = "TEST8AB1"
    item = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku=sku, name="Test")["item_id"]
    w.set("foreign_tag_pattern", "[A-Z0-9]{8}")
    try:
        with w.db.connect() as c:
            assert classify(c, sku, w.wh)["kind"] == "item"
        try:
            capture(w, barcode=sku, photos=[photo()])
        except DomainError as exc:
            assert exc.code == "known_item"
            assert exc.data["item_id"] == item
        else:
            raise AssertionError("A known item was recorded as new goods")
    finally:
        w.set("foreign_tag_pattern", "")


def test_http_free_receipt_uses_configured_location(ng):
    from uuid import uuid4
    from tests.test_putaway import _client
    w = ng
    w.set("receipt_location", "PRIJEM")
    try:
        client, headers = _client(w)
        r = client.post("/v1/commands/receive_free", headers=headers, json={
            "step_id": str(uuid4()), "warehouse_id": w.wh,
            "receipt_lines": [{"item_id": w.kotva, "qty": "1"}]})
        assert r.status_code == 200, r.text
        assert r.json()["lines"][0]["location_id"] == w.dock
    finally:
        w.set("receipt_location", "")


def test_waiting_only_shortage_does_not_create_stock_after_count(world):
    w = world
    from tests.conftest import ins
    with w.db.begin() as c:
        z = c.scalar("SELECT zone_id FROM stowmesh.location WHERE id=%(l)s", {"l": w.a1})
        place = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="COUNT19", kind="storage")
    w.set("count_check", 1)
    assert w.stock(place, w.y)[0] == 0
    g = unexpected(w, qty=3, item_id=w.y, location_id=place)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[place])["count_id"]
    w.do("count_scan", count_id=cid, location_id=place, item_id=w.y, qty=2)
    try:
        w.do("finish_location", count_id=cid, location_id=place)
    except DomainError as exc:
        assert exc.code == "count_check"
        w.do("count_scan", count_id=cid, location_id=place, item_id=w.y, qty=2, mode="check")
        w.do("finish_location", count_id=cid, location_id=place)
    line = receipt(w, "Y200", 3)["lines"][0]["line_id"]
    resolve(w, g["new_goods_id"], inbound_line_id=line)
    assert w.stock(place, w.y)[0] == 2, "Unapplied shortage must be resolved before full stock becomes available"
