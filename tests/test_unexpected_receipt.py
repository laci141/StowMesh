"""Goods not on a receipt (Peter 20.12.2026): a known item that no receipt from the ERP has. The worker puts it on a place and
records it; with an ERP the row waits in the queue of new goods — the stock does not change and nothing goes to the ERP —
until the office pairs it with a line of a receipt from the ERP (received like every receipt) or rejects it. Without an ERP
the goods are received at once."""
from decimal import Decimal

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def ux(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
    w.kotva = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="KOTVA", name="Kotva oceľová")["item_id"]
    return w


def unexpected(w, **kw):
    kw.setdefault("item_id", w.x)
    kw.setdefault("qty", 3)
    kw.setdefault("location_id", w.a1)
    return w.do("receive_unexpected", **kw)


def resolve(w, gid, **kw):
    return w.do("resolve_new_goods", ctx=w.clerk_ctx, new_goods_id=gid, **kw)


def outbox(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message")


def row(w, gid):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.new_goods WHERE id = %(g)s", {"g": gid})


def receipt(w, item_code, qty):
    doc = w.next_doc("CP")
    return {**w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                   lines=[("1", item_code, qty)]), "doc": doc}


def test_with_an_erp_the_goods_wait_and_nothing_goes_to_the_erp(ux):
    w = ux
    came = receipt(w, "Y200", 2)                 # the delivery had a receipt, but not for X
    before, msgs = w.stock(w.a2, w.x), outbox(w)
    g = unexpected(w, location_id=w.a2, inbound_order_id=came["order_id"], note="prišlo navyše")
    assert (g["status"], g["item_id"], g["receipt_id"]) == ("waiting", w.x, came["order_id"])
    assert w.stock(w.a2, w.x) == before and outbox(w) == msgs      # no stock to pick, nothing to the ERP
    r = row(w, g["new_goods_id"])
    assert (r.status, r.item_id, r.qty, r.location_id, r.barcode) == ("waiting", w.x, Decimal(3), w.a2, None)

    with pytest.raises(DomainError) as e:        # an ERP item is not received without a receipt of the ERP
        resolve(w, g["new_goods_id"])
    assert e.value.code == "receipt_line_required"

    erp = receipt(w, "X100", 3)                  # the office made the receipt in the ERP, it came
    r = resolve(w, g["new_goods_id"], inbound_line_id=erp["lines"][0]["line_id"], note="CP doplnená v Money")
    assert (r["item_id"], r["created"], r["rows"][0]["receipt_id"]) == (w.x, False, erp["order_id"])
    assert w.stock(w.a2, w.x)[0] == before[0] + 3
    with w.db.connect() as c:
        line = c.one(f"SELECT qty_received, status FROM {S}.inbound_line WHERE id = %(l)s",
                     {"l": erp["lines"][0]["line_id"]})
        assert (line.qty_received, line.status) == (3, "complete")
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement WHERE kind = 'receipt' AND inbound_line_id = %(l)s",
                        {"l": erp["lines"][0]["line_id"]}) == 1
    assert (row(w, g["new_goods_id"]).status, row(w, g["new_goods_id"]).receipt_id) == ("done", erp["order_id"])
    # received like every receipt: until the ERP confirms the part the stock is not allocated (Z35)
    part = w.do("close_receipt_part", order_id=erp["order_id"])["part_id"]
    assert outbox(w) == msgs + 1
    w.do("ack_receipt_part", part_id=part)
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=erp["lines"][0]["line_id"])
    assert e.value.code == "bad_state"


def test_the_line_must_fit(ux):
    w = ux
    g = unexpected(w, qty=1)
    y = receipt(w, "Y200", 1)
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=y["lines"][0]["line_id"])
    assert e.value.code == "wrong_item"
    w.set("returns_unannounced", 1)
    w.do("upsert_return_reason", ctx=w.boss_ctx, code="ZLE", name="Zlý tovar")
    ret = w.do("create_return", warehouse_id=w.wh, erp_system_id=w.erp)
    got = w.do("receive_return", order_id=ret["order_id"], item_id=w.x, qty=1, location_id=w.a3, reason="ZLE",
               condition="sellable")
    with pytest.raises(DomainError) as e:            # a customer return is not a receipt of the supplier
        resolve(w, g["new_goods_id"], inbound_line_id=got["line_id"])
    assert e.value.code == "bad_state"
    x = receipt(w, "X100", 1)
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W2", name="Sklad 2"))
    doc = w.next_doc("CP")
    other = w.do("create_inbound_order", warehouse_id=wh2, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 1)])
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=other["lines"][0]["line_id"])
    assert e.value.code == "wrong_warehouse"
    assert row(w, g["new_goods_id"]).status == "waiting"
    r = resolve(w, g["new_goods_id"], inbound_line_id=x["lines"][0]["line_id"])
    assert r["rows"][0]["receipt_no"] == x["doc"]


def test_rejected_goods_leave_no_trace_in_the_stock(ux):
    w = ux
    before, msgs = w.stock(w.a3, w.y), outbox(w)
    g = unexpected(w, item_id=w.y, qty=7, location_id=w.a3)
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="vrátené dodávateľovi")
    assert row(w, g["new_goods_id"]).status == "rejected"
    assert w.stock(w.a3, w.y) == before and outbox(w) == msgs


def test_our_tag_goes_with_the_goods(ux):
    w = ux
    tag = w.tags(1)[0]
    g = unexpected(w, qty=2, location_id=w.a1, tag_code=tag.lower())
    assert g["tag_code"] == tag
    with pytest.raises(DomainError) as e:                # the tag already waits in the queue
        unexpected(w, qty=1, tag_code=tag)
    assert e.value.code == "tag_used"
    x = receipt(w, "X100", 2)
    resolve(w, g["new_goods_id"], inbound_line_id=x["lines"][0]["line_id"])
    with w.db.connect() as c:
        t = c.one(f"SELECT id, parent_id, tag_item_id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": tag})
    assert (t.parent_id, t.tag_item_id) == (w.a1, w.x) and w.stock(t.id, w.x)[0] == 2


def test_without_an_erp_the_goods_are_received_at_once(ux):
    w = ux
    msgs = outbox(w)
    r = unexpected(w, item_id=w.kotva, qty=4, location_id=w.a3)
    assert (r["status"], r["new_goods_id"]) == ("received", None) and r["receipt_no"].startswith("PR")
    assert w.stock(w.a3, w.kotva) == (4, 0) and outbox(w) == msgs


def test_bad_input_is_refused(ux):
    w = ux
    tag = w.tags(1)[0]
    w.received_stock("Y200", 1, tag_code=tag)
    with w.db.begin() as c:
        tag_loc = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": tag})
        orphan = _insert(c, "item", dict(owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s",
                                                           {"i": w.x}), sku="BEZ-KODU", name="Bez kódu"))
    for kw, code in (({"location_id": tag_loc}, "bad_location"), ({"qty": 0}, "bad_qty"),
                     ({"item_id": orphan}, "not_found"), ({"item_id": 999999}, "not_found")):
        with pytest.raises(DomainError) as e:
            unexpected(w, **kw)
        assert e.value.code == code, kw
    g = unexpected(w, qty=1)
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="test")


def test_a_known_code_in_new_goods_points_to_goods_not_on_a_receipt(ux):
    w = ux
    with pytest.raises(DomainError) as e:
        w.do("capture_new_goods", warehouse_id=w.wh, qty=1, barcode="X-100",
             photos=[{"content_type": "image/png", "data_base64": "iVBORw0KGgoAAAAAAAAAAAAAAAAAAAAAAAAA"}])
    assert e.value.code == "known_item" and e.value.data["item_id"] == w.x
    assert "not on a receipt" in str(e.value)
