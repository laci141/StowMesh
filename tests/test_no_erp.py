"""Warehouse without an ERP (Z70, adapter none): the office creates items (save_item), no messages to the ERP,
a receipt is confirmed right at the scan, an issue has no message; item category and minimum also from the ERP."""
from decimal import Decimal

import pytest

from stowmesh.domain import Ctx, DomainError, _insert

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
    # change of the whole record: no category and minimum, codes stay (barcodes None)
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
    for kw, code in ((dict(sku="sk-1", name="iná"), "duplicate_doc"),            # the same code in the ERP
                     (dict(sku="SK-1", name="iná"), "duplicate_doc"),
                     (dict(sku=" ", name="x"), "item_required"),
                     (dict(sku="X" * 41, name="x"), "item_required"),
                     (dict(sku="SK-2", name="x", category="K" * 41), "bad_payload"),
                     (dict(sku="SK-2", name="x", min_qty=Decimal(-1)), "bad_qty"),
                     (dict(sku="SK-2", name="x", erp_system_id=ne.erp), "erp_owner"),   # ERP items only from the ERP
                     (dict(sku="SK-2", name="x", item_id=w.x), "not_found")):           # an item of another system
        with pytest.raises(DomainError) as e:
            save(w, **kw)
        assert e.value.code == code, kw
    with pytest.raises(DomainError) as e:
        save(w, ctx=w.ctx, sku="SK-3", name="x")
    assert e.value.code == "forbidden"
    s2 = save(w, sku="SK-2", name="Skrutka 2")
    with pytest.raises(DomainError) as e:            # renaming to the SKU of another item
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
    assert save(w, item_id=r["item_id"], sku="MAT-01", name="Matica M8")["created"] is False   # no SKU change: yes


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
    # confirmed goods can be issued at once — without a stock.issued message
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


# ------------------------------------------------------------------ receipt without a document and per piece (G2, G4)

def free(w, lines, ctx=None, **kw):
    return w.do("receive_free", ctx=ctx or w.ctx, warehouse_id=w.wh, receipt_lines=lines, **kw)


def test_free_receipt_bulk_and_per_piece(ne):
    w = ne
    bulk = save(w, sku="SKR-M8", name="Skrutka M8")["item_id"]
    tent = save(w, sku="STAN-6", name="Stan 6 m", tag_tracked=True)["item_id"]
    r = free(w, [{"item_id": bulk, "qty": Decimal("250"), "location_id": w.a1},
                 {"item_id": tent, "qty": 3, "location_id": w.a2},                         # tracked -> per piece
                 {"item_id": bulk, "qty": 2, "location_id": w.a2, "per_piece": True}],
             supplier="Würth", delivery_note="DL-77", note="doplnenie")
    assert r["erp_system_id"] == w.none and r["erp_doc_no"] == f"PR{r['order_id']}"
    assert [(ln["per_piece"], len(ln["stock"])) for ln in r["lines"]] == [(False, 1), (True, 3), (True, 2)]
    assert len(r["tags"]) == 5 == len(set(r["tags"])) and all(t.startswith("TG") for t in r["tags"])
    with w.db.connect() as c:
        o = c.one(f"SELECT * FROM {S}.inbound_order WHERE id = %(o)s", {"o": r["order_id"]})
        assert (o.status, o.origin, o.kind, o.supplier_ref, o.orig_doc_no, o.note) == (
            "closed", "wms", "purchase", "Würth", "DL-77", "doplnenie")
        assert c.column(f"SELECT status FROM {S}.receipt_part WHERE order_id = %(o)s", {"o": o.id}) == ["confirmed"]
        tags = c.all(f"SELECT l.code, l.parent_id, s.qty FROM {S}.location l JOIN {S}.stock s ON s.location_id = l.id "
                     "WHERE l.kind = 'tag' AND l.tag_item_id = %(i)s ORDER BY l.code", {"i": tent})
    assert [(t.parent_id, t.qty) for t in tags] == [(w.a2, 1)] * 3
    assert w.stock(w.a1, bulk) == (250, 0) and outbox(w) == 0
    # the goods can be issued at once (part confirmed), a piece from a tag too
    w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ",
         issue_lines=[{"location_id": w.a1, "item_id": bulk, "qty": 10}])
    assert w.stock(w.a1, bulk) == (240, 0)


def test_free_receipt_refusals(ne):
    w = ne
    bulk = save(w, sku="POPRUH", name="Popruh")["item_id"]
    tent = save(w, sku="STAN-9", name="Stan 9 m", tag_tracked=True)["item_id"]
    for lines, kw, code in (
            ([], {}, "bad_payload"),
            ([{"item_id": tent, "qty": Decimal("1.5"), "location_id": w.a1}], {}, "bad_qty"),     # per piece: whole
            ([{"item_id": tent, "qty": 1, "location_id": w.a1, "tag_code": "TG0000000018"}], {}, "bad_payload"),
            ([{"item_id": bulk, "qty": 1001, "location_id": w.a1, "per_piece": True}], {}, "bad_qty"),
            ([{"item_id": w.x, "qty": 1, "location_id": w.a1}], {}, "erp_owner"),                # an item from the ERP
            ([{"item_id": bulk, "qty": 1, "location_id": w.a1}], {"erp_system_id": w.erp}, "erp_owner"),
            ([{"item_id": bulk, "qty": 0, "location_id": w.a1}], {}, "bad_qty"),
            ([{"item_id": bulk, "qty": 1, "location_id": w.a1},                                  # all or nothing
              {"item_id": bulk, "qty": 1, "location_id": w.dock + 999999}], {}, "not_found")):
        with pytest.raises(DomainError) as e:
            free(w, lines, **kw)
        assert e.value.code == code, lines
    with pytest.raises(DomainError) as e:
        free(w, [{"item_id": bulk, "qty": 1, "location_id": w.a1}], ctx=Ctx(user_id=w.boss + 999))
    assert e.value.code == "forbidden"
    assert w.stock(w.a1, bulk) == (0, 0)
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.inbound_line WHERE item_id = %(i)s", {"i": bulk})


def test_read_only_master_with_local_documents(ne):
    """Read-only master data from another system (e.g. Attendance) and documents in Stowmesh (doc_source wms): the
    item does not change in Stowmesh, receipt without a document and issue send no messages, receipt is confirmed."""
    w = ne
    with w.db.begin() as c:
        doch = _insert(c, "erp_system", dict(code="DOCH", adapter="dochadzka", doc_source="wms", owner_id=w.own))
    w.do("upsert_item", ctx=w.clerk_ctx, erp_system_id=doch, erp_code="KOD17", sku="KOD17", name="Lano 10 mm")
    with w.db.connect() as c:
        iid = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'KOD17'",
                       {"e": doch})
    with pytest.raises(DomainError) as e:                 # master data belong to the source — not changed in Stowmesh
        save(w, erp_system_id=doch, item_id=iid, sku="KOD17", name="iný názov")
    assert e.value.code == "erp_owner"
    r = free(w, [{"item_id": iid, "qty": 30, "location_id": w.a3}], supplier="Würth")
    assert r["erp_system_id"] == doch
    out = w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ", erp_system_id=doch,
               issue_lines=[{"location_id": w.a3, "item_id": iid, "qty": 12}])
    assert out["erp_system_id"] == doch and w.stock(w.a3, iid) == (18, 0)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE erp_system_id = %(e)s", {"e": doch}) == 0
        assert c.column(f"SELECT status FROM {S}.receipt_part WHERE order_id = %(o)s",
                        {"o": r["order_id"]}) == ["confirmed"]
    # an item in two systems with documents in Stowmesh: a receipt without a document must name the system
    with w.db.begin() as c:
        _insert(c, "erp_item_ref", dict(erp_system_id=w.none, owner_id=w.own, erp_code="KOD17-V", item_id=iid),
                returning=False)
    with pytest.raises(DomainError) as e:
        free(w, [{"item_id": iid, "qty": 1, "location_id": w.a3}])
    assert e.value.code == "erp_owner"
    assert free(w, [{"item_id": iid, "qty": 1, "location_id": w.a3}], erp_system_id=w.none)["erp_system_id"] == w.none


def test_master_taken_over_by_stowmesh(ne):
    """Z84: a system with master data from a source (doc_source wms) switches to adapter none — existing items,
    stock and documents stay, the office now edits and creates them in Stowmesh; a source item message is refused."""
    from stowmesh.inbox import accept
    w = ne
    with w.db.begin() as c:
        src = _insert(c, "erp_system", dict(code="ZDROJ", adapter="dochadzka", doc_source="wms", owner_id=w.own))
        u = _insert(c, "app_user", dict(login="zdroj-in", display_name="Zdroj"))
        _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
    adapter = Ctx(user_id=u, device_id=w.device)

    def msg(version, name):
        return accept(w.db, adapter, erp_system_id=src, doc_kind="item", action="upsert", erp_doc_id="ZK-1",
                      erp_version=version, payload={"sku": "ZK-1", "name": name})
    iid = msg(1, "Kotva")["result"]["item_id"]
    free(w, [{"item_id": iid, "qty": 5, "location_id": w.a3}], supplier="Würth")
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter = 'none' WHERE id = %(e)s", {"e": src})
    assert save(w, erp_system_id=src, item_id=iid, sku="ZK-1", name="Kotva oceľová")["created"] is False
    new = save(w, erp_system_id=src, sku="ZK-2", name="Den Braven Exteriér 13 kg", barcodes=["8595100133182"])
    assert new["created"] and refs(w, new["item_id"]) == ["ZK-2"]
    r = msg(2, "Kotva zo zdroja")
    assert r["status"] == "rejected" and r["result"]["error"] == "erp_owner"
    assert item(w, iid).name == "Kotva oceľová" and w.stock(w.a3, iid) == (5, 0)
