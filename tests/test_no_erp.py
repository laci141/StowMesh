"""Sklad bez ERP (Z70, adaptér none): artikle zakladá kancelária (save_item), žiadne správy do ERP, príjem je
potvrdený hneď pri skene, výdaj bez správy; kategória a minimum artikla aj z ERP."""
from decimal import Decimal

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def ne(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt")
    w.set("issue_unannounced", 1)
    return w


def save(w, ctx=None, **kw):
    return w.do("save_item", ctx=ctx or w.clerk_ctx, erp_system_id=kw.pop("erp_system_id", w.none), **kw)


def item(w, item_id):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.item WHERE id = %(i)s", {"i": item_id})


def refs(w, item_id):
    with w.db.connect() as c:
        return c.column(f"SELECT erp_code FROM {S}.erp_item_ref WHERE item_id = %(i)s", {"i": item_id})


def outbox(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE erp_system_id = %(e)s", {"e": w.none})


def test_save_item_creates_and_edits(ne):
    w = ne
    r = save(w, sku="pl-100", name="Plachta PVC", uom="m2", category="Plachty", min_qty=Decimal("20"),
             barcodes=["8580000000017"], tag_tracked=True)
    assert r["created"] and r["sku"] == "pl-100"
    it = item(w, r["item_id"])
    assert (it.owner_id, it.sku, it.uom, it.category, it.min_qty, bool(it.tag_tracked)) == (
        w.own, "pl-100", "m2", "Plachty", Decimal("20.000"), True)
    assert refs(w, r["item_id"]) == ["PL-100"]
    # zmena celého záznamu: bez kategórie a minima, kódy ostanú (barcodes None)
    r2 = save(w, item_id=r["item_id"], sku="pl-100", name="Plachta PVC 650 g", uom="m2")
    assert r2 == {"item_id": r["item_id"], "created": False, "sku": "pl-100"}
    it = item(w, r["item_id"])
    assert (it.name, it.category, it.min_qty, bool(it.tag_tracked)) == ("Plachta PVC 650 g", None, None, False)
    with w.db.connect() as c:
        assert c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s",
                        {"i": r["item_id"]}) == ["8580000000017"]
    assert outbox(w) == 0


def test_save_item_refusals(ne):
    w = ne
    r = save(w, sku="SK-1", name="Skrutka")
    for kw, code in ((dict(sku="sk-1", name="iná"), "duplicate_doc"),            # ten istý kód v ERP
                     (dict(sku="SK-1", name="iná"), "duplicate_doc"),
                     (dict(sku=" ", name="x"), "item_required"),
                     (dict(sku="X" * 41, name="x"), "item_required"),
                     (dict(sku="SK-2", name="x", category="K" * 41), "bad_payload"),
                     (dict(sku="SK-2", name="x", min_qty=Decimal(-1)), "bad_qty"),
                     (dict(sku="SK-2", name="x", erp_system_id=ne.erp), "erp_owner"),   # artikle ERP iba z ERP
                     (dict(sku="SK-2", name="x", item_id=w.x), "not_found")):           # artikel iného systému
        with pytest.raises(DomainError) as e:
            save(w, **kw)
        assert e.value.code == code, kw
    with pytest.raises(DomainError) as e:
        save(w, ctx=w.ctx, sku="SK-3", name="x")
    assert e.value.code == "forbidden"
    s2 = save(w, sku="SK-2", name="Skrutka 2")
    with pytest.raises(DomainError) as e:            # premenovanie na SKU iného artikla
        save(w, item_id=s2["item_id"], sku="SK-1", name="Skrutka 2")
    assert e.value.code == "duplicate_doc"
    assert item(w, r["item_id"]).name == "Skrutka"


def test_sku_changes_only_without_movements(ne):
    w = ne
    r = save(w, sku="MAT-1", name="Matica")
    assert save(w, item_id=r["item_id"], sku="MAT-01", name="Matica")["sku"] == "MAT-01"
    assert refs(w, r["item_id"]) == ["MAT-01"] and item(w, r["item_id"]).sku == "MAT-01"
    w.do("opening", ctx=w.boss_ctx, location_id=w.a3, item_id=r["item_id"], qty=5, migration_id=7001)
    with pytest.raises(DomainError) as e:
        save(w, item_id=r["item_id"], sku="MAT-02", name="Matica")
    assert e.value.code == "bad_state"
    assert save(w, item_id=r["item_id"], sku="MAT-01", name="Matica M8")["created"] is False   # bez zmeny SKU áno


def test_receipt_confirmed_at_scan_and_no_messages(ne):
    w = ne
    r = save(w, sku="LAN-1", name="Lano")
    doc = w.next_doc("PRV")
    o = w.do("create_inbound_order", ctx=w.clerk_ctx, warehouse_id=w.wh, erp_system_id=w.none, erp_doc_id=doc,
             erp_doc_no=doc, lines=[("1", "lan-1", 10)])
    line = o["lines"][0]["line_id"]
    got = w.do("receive", inbound_line_id=line, qty=4, location_id=w.dock)
    got2 = w.do("receive", inbound_line_id=line, qty=6, location_id=w.dock)
    with w.db.connect() as c:
        parts = c.all(f"SELECT id, status FROM {S}.receipt_part WHERE order_id = %(o)s ORDER BY id",
                      {"o": o["order_id"]})
        lots = c.all(f"SELECT erp_confirmed_at FROM {S}.lot WHERE item_id = %(i)s", {"i": r["item_id"]})
    assert [p.status for p in parts] == ["confirmed", "confirmed"]
    assert [p.id for p in parts] == [got["part_id"], got2["part_id"]]
    assert lots and all(lt.erp_confirmed_at is not None for lt in lots)
    w.do("correct_receipt", stock_id=got2["stock_id"], qty=1, reason="preklep")
    res = w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)
    assert res["status"] == "closed"
    with w.db.connect() as c:
        assert c.column(f"SELECT status FROM {S}.receipt_part WHERE order_id = %(o)s",
                        {"o": o["order_id"]}) == ["confirmed"] * 3
    assert outbox(w) == 0
    # potvrdený tovar sa dá hneď vydať — bez správy stock.issued
    out = w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ", erp_system_id=w.none,
               issue_lines=[{"location_id": w.dock, "item_id": r["item_id"], "qty": 9}])
    assert out["erp_system_id"] == w.none
    assert w.stock(w.dock, r["item_id"]) == (0, 0) and outbox(w) == 0


def test_erp_item_message_carries_category_and_minimum(ne):
    w = ne
    w.do("upsert_item", ctx=w.clerk_ctx, erp_system_id=w.erp, erp_code="Z900", sku="Z-900", name="Zámok",
         category="Kovanie", min_qty=3)
    with w.db.connect() as c:
        iid = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_code = %(c)s", {"c": "Z900"})
    assert (item(w, iid).category, item(w, iid).min_qty) == ("Kovanie", Decimal("3.000"))
    w.do("upsert_item", ctx=w.clerk_ctx, erp_system_id=w.erp, erp_code="Z900", sku="Z-900", name="Zámok 2")
    assert (item(w, iid).name, item(w, iid).category, item(w, iid).min_qty) == ("Zámok 2", "Kovanie", Decimal("3.000"))
