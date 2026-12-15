"""Učenie EAN (Z75): neznámy čiarový kód zo skenu sa po potvrdení obsluhou priradí k artiklu — iba artiklu systému,
ktorého doklady vznikajú v Stowmeshi (adaptér none alebo doc_source wms); kmeň z ERP posiela kódy sám."""
from decimal import Decimal

import pytest

from stowmesh.core import barcode_candidates, in_list
from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check

S = "stowmesh"


@pytest.fixture(scope="module")
def lb(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
        own2 = _insert(c, "owner", dict(code="DIELNA2", name="Dielňa 2"))
        w.att = _insert(c, "erp_system", dict(code="DOCH", adapter="dochadzka", doc_source="wms", owner_id=own2))
        w.att_item = _insert(c, "item", dict(owner_id=own2, sku="KLIESTE", name="Kliešte"))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.att, owner_id=own2, erp_code="KLIESTE", item_id=w.att_item),
                returning=False)
    return w


def save(w, **kw):
    return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, **kw)["item_id"]


def learn(w, item_id, barcode, ctx=None):
    return w.do("learn_barcode", ctx=ctx or w.ctx, item_id=item_id, barcode=barcode)


def found(w, code):
    """Artikle, ktoré nájde sken kódu (ako GET /items)."""
    p = {}
    with w.db.connect() as c:
        return c.column(f"SELECT DISTINCT item_id FROM {S}.item_barcode WHERE barcode IN "
                        f"({in_list('b', barcode_candidates(code), p)}) ORDER BY item_id", p)


def test_receiver_learns_unknown_ean(lb):
    w = lb
    it = save(w, sku="SKRUTKA-M8", name="Skrutka M8")
    assert found(w, "8580000000123") == []
    r = learn(w, it, "]E08580000000123")                     # identifikátor symbológie zo skenera preč
    assert r == {"item_id": it, "barcode": "8580000000123", "added": True}
    assert found(w, "8580000000123") == [it]
    with w.db.connect() as c:
        row = c.one(f"SELECT learned_by, learned_at FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": it})
    assert row.learned_by == w.worker and row.learned_at is not None
    # opakovaný sken toho istého kódu (aj ako GTIN-14 alebo GS1) nič nepridá
    assert learn(w, it, "08580000000123")["added"] is False
    assert learn(w, it, "(01)08580000000123")["added"] is False
    with w.db.connect() as c:
        assert check(c).get("22_learned_barcode") is None


def test_gs1_stores_gtin(lb):
    w = lb
    it = save(w, sku="MATICA-M8", name="Matica M8")
    assert learn(w, it, "]C1010858000000045617250101")["barcode"] == "08580000000456"
    assert found(w, "8580000000456") == [it]


def test_office_and_supervisor_may_learn_picker_not(lb):
    w = lb
    it = save(w, sku="PODLOZKA-8", name="Podložka 8")
    assert learn(w, it, "4000000000017", ctx=w.clerk_ctx)["added"] is True
    assert learn(w, it, "4000000000024", ctx=w.boss_ctx)["added"] is True
    with w.db.begin() as c:
        picker = _insert(c, "app_user", dict(login="vychystavac", display_name="Vychystávač"))
        _insert(c, "user_role", dict(user_id=picker, role="picker"), returning=False)
    from stowmesh.domain import Ctx
    with pytest.raises(DomainError) as e:
        learn(w, it, "4000000000031", ctx=Ctx(user_id=picker))
    assert e.value.code == "forbidden"


def test_ambiguous_codes_refused(lb):
    w = lb
    a = save(w, sku="KLINEC-50", name="Klinec 50", barcodes=["5900000000019"])
    b = save(w, sku="KLINEC-70", name="Klinec 70")
    with w.db.begin() as c:
        _insert(c, "tag_import", dict(code="KOD12345", source="dochadzka", imported_by=w.clerk), returning=False)
    for code, err in (("5900000000019", "duplicate_doc"),      # kód iného artikla
                      ("05900000000019", "duplicate_doc"),     # ten istý GTIN v inom tvare
                      ("KLINEC-50", "duplicate_doc"),          # SKU iného artikla
                      ("A-01", "duplicate_doc"),               # kód lokácie
                      ("kod12345", "duplicate_doc"),           # prevzatý štítok (Z72)
                      ("TG0000000018", "bad_payload"),         # tvar vlastnej nálepky
                      ("123", "bad_payload"),                  # krátky
                      ("", "bad_payload")):
        with pytest.raises(DomainError) as e:
            learn(w, b, code)
        assert e.value.code == err, code
    assert found(w, "5900000000019") == [a]


def test_only_items_with_local_documents(lb):
    w = lb
    with pytest.raises(DomainError) as e:                       # kmeň aj kódy posiela ERP
        learn(w, w.x, "8590000000017")
    assert e.value.code == "erp_owner"
    # kmeň iba na čítanie (Dochádzka bez EAN), doklady v Stowmeshi: EAN sa učí pri preskladnení
    assert learn(w, w.att_item, "8590000000024")["added"] is True
    with pytest.raises(DomainError) as e:
        learn(w, 999999, "8590000000031")
    assert e.value.code == "not_found"
    it = save(w, sku="STARY", name="Vyradený", is_active=False)
    with pytest.raises(DomainError) as e:
        learn(w, it, "8590000000048")
    assert e.value.code == "bad_state"


def test_master_sync_keeps_learned_codes(lb):
    """Z79: Dochádzka (kmeň bez EAN) posiela artikel znova pri každej zmene ceny — naučený EAN musí ostať, aj keď
    správa nesie prázdny alebo iný zoznam kódov; kódy kmeňa sa nahrádzajú ako doteraz."""
    from stowmesh.core import Ctx
    from stowmesh.inbox import accept
    w = lb
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="doch-in", display_name="Dochádzka"))
        _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
    ctx, ver = Ctx(user_id=u, device_id=w.device), iter(range(1, 100))

    def item(**extra):
        r = accept(w.db, ctx, erp_system_id=w.att, doc_kind="item", action="upsert", erp_doc_id="PILNIK",
                   erp_version=next(ver), payload={"sku": "PILNIK", "name": "Pilník", "purchase_price": "4.20",
                                                   "currency": "EUR", **extra})
        assert r["status"] == "applied", r
        return r

    def codes(it):
        with w.db.connect() as c:
            return c.all(f"SELECT barcode, learned_by FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode",
                         {"i": it})

    item()
    with w.db.connect() as c:
        it = c.scalar(f"SELECT id FROM {S}.item WHERE sku = 'PILNIK'")
    assert learn(w, it, "5900000000026")["added"] is True
    for extra in ({}, {"barcodes": []}, {"barcodes": ["4006381333931"]}, {"barcodes": []}):
        item(**extra)
        assert found(w, "5900000000026") == [it], extra
    assert [(r.barcode, r.learned_by) for r in codes(it)] == [("5900000000026", w.worker)]
    with w.db.connect() as c:
        assert c.scalar(f"SELECT purchase_price FROM {S}.item WHERE id = %(i)s", {"i": it}) == Decimal("4.2000")
        assert check(c).get("22_learned_barcode") is None
    # kancelária (save_item, kmeň v Stowmeshi) spravuje všetky kódy — aj zle naučený kód môže odobrať
    own = save(w, sku="PILA", name="Píla")
    learn(w, own, "5900000000033")
    w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, item_id=own, sku="PILA", name="Píla", barcodes=[])
    assert found(w, "5900000000033") == []


def test_invariant_catches_learned_code_shared_with_other_item(lb):
    w = lb
    a = save(w, sku="LEP-1", name="Lepidlo 1")
    learn(w, a, "8591111111111")
    with w.db.begin() as c:                                     # zápis mimo príkazov
        _insert(c, "item_barcode", dict(item_id=w.y, barcode="8591111111111"), returning=False)
    try:
        with w.db.connect() as c:
            assert check(c).get("22_learned_barcode") == [a]
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.item_barcode WHERE item_id = %(i)s AND barcode = '8591111111111'",
                      {"i": w.y})
