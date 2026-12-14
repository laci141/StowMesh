"""Dávka rozdielov inventúry do ERP (Z69, docs/behaviour.md 3.10): rozdiel nikdy nejde do ERP sám; človek založí
dávku, priradí kategórie a až potvrdenie zapíše jednu správu stock.adjusted so súčtom po artikloch a kategóriách."""
import json

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


def _item(w, sku):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        item = _insert(c, "item", dict(owner_id=owner, sku=sku, name=sku))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=sku.replace("-", ""),
                                        item_id=item), returning=False)
    return item, sku.replace("-", "")


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def _counted(w, loc, item, code, have, counted):
    """Na lokácii je have kusov, inventúra napočíta counted -> jeden riadok stock_difference; vráti jeho id."""
    w.received_stock(code, have, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=item, qty=counted)
    w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        return c.scalar(f"SELECT MAX(id) FROM {S}.stock_difference WHERE location_id = %(l)s AND item_id = %(i)s",
                        {"l": loc, "i": item})


def _adjusted(w, batch_id=None):
    with w.db.connect() as c:
        rs = c.all(f"SELECT aggregate_id, payload FROM {S}.outbox_message WHERE message_type = 'stock.adjusted' "
                   "ORDER BY id")
    out = [(r.aggregate_id, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rs]
    return out if batch_id is None else [p for a, p in out if a == batch_id]


def _status(w, batch_id):
    with w.db.connect() as c:
        return c.scalar(f"SELECT status FROM {S}.difference_batch WHERE id = %(b)s", {"b": batch_id})


@pytest.fixture(scope="module")
def dw(world):
    w = world
    w.da, w.da_code = _item(w, "DIF-A")
    w.db_, w.db_code = _item(w, "DIF-B")
    w.dl = {n: _loc(w, f"DIF-{n:02d}") for n in range(1, 10)}
    return w


def _drain(w):
    """Rozdiely iných modulov v tom istom sklade: zaradí ich do potvrdenej dávky, aby test videl iba svoje."""
    try:
        b = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh, erp_system_id=w.erp)["batch_id"]
    except DomainError as e:
        assert e.code == "nothing_to_batch"
        return
    w.do("confirm_difference_batch", ctx=w.boss_ctx, batch_id=b)


def test_batch_is_the_only_way_to_erp(dw):
    w = dw
    _drain(w)
    before = len(_adjusted(w))
    a1 = _counted(w, w.dl[1], w.da, w.da_code, 5, 7)      # +2
    a2 = _counted(w, w.dl[2], w.da, w.da_code, 4, 3)      # −1
    b1 = _counted(w, w.dl[3], w.db_, w.db_code, 6, 3)     # −3
    assert len(_adjusted(w)) == before                     # inventúra sama do ERP nič nepošle
    r = w.do("create_difference_batch", ctx=w.clerk_ctx, warehouse_id=w.wh, note="december")
    assert (r["erp_system_id"], r["differences"]) == (w.erp, 3)
    bid = r["batch_id"]
    assert len(_adjusted(w)) == before and _status(w, bid) == "draft"   # návrh dávky tiež nie
    w.do("set_difference_category", ctx=w.clerk_ctx, batch_id=bid,
         categories=[{"stock_difference_id": a1, "category": " prij-d "}, {"stock_difference_id": a2, "category": "PRIJ-D"},
                {"stock_difference_id": b1, "category": "vyd-n"}])
    assert w.do("confirm_difference_batch", ctx=w.boss_ctx, batch_id=bid)["lines"] == 2
    [body] = _adjusted(w, bid)
    assert body["warehouse"] == "W1" and body["batch"] == bid and body["note"] == "december"
    assert body["lines"] == [{"erp_item_code": "DIFA", "qty": "1", "category": "PRIJ-D"},
                             {"erp_item_code": "DIFB", "qty": "-3", "category": "VYD-N"}]
    assert body["stock_effect"] == [{"erp_item_code": "DIFA", "qty": "1"}, {"erp_item_code": "DIFB", "qty": "-3"}]
    assert _status(w, bid) == "confirmed"
    with pytest.raises(DomainError) as e:                  # potvrdený rozdiel sa do ďalšej dávky nedostane
        w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh, erp_system_id=w.erp)
    assert e.value.code == "nothing_to_batch"
    with pytest.raises(DomainError) as e:
        w.do("confirm_difference_batch", ctx=w.boss_ctx, batch_id=bid)
    assert e.value.code == "bad_state"


def test_netting_and_uncategorised_lines(dw):
    """+1 a −1 toho istého artikla v jednej kategórii sa v ERP vyrušia; bez kategórie riadok ide s category null."""
    w = dw
    _drain(w)
    _counted(w, w.dl[4], w.da, w.da_code, 3, 4)
    _counted(w, w.dl[5], w.da, w.da_code, 3, 2)
    _counted(w, w.dl[6], w.db_, w.db_code, 2, 4)
    bid = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    w.do("confirm_difference_batch", ctx=w.boss_ctx, batch_id=bid)
    [body] = _adjusted(w, bid)
    assert body["lines"] == [{"erp_item_code": "DIFB", "qty": "2", "category": None}]


def test_fully_netted_batch_sends_nothing(dw):
    """Dávka, v ktorej sa všetky rozdiely vyrušia, sa potvrdí bez správy do ERP."""
    w = dw
    _drain(w)
    _counted(w, w.dl[8], w.db_, w.db_code, 2, 3)
    _counted(w, w.dl[9], w.db_, w.db_code, 2, 1)
    bid = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    assert w.do("confirm_difference_batch", ctx=w.boss_ctx, batch_id=bid)["lines"] == 0
    assert _status(w, bid) == "confirmed" and _adjusted(w, bid) == []


def test_cancel_returns_differences(dw):
    w = dw
    _drain(w)
    d = _counted(w, w.dl[7], w.db_, w.db_code, 5, 1)
    bid = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    with pytest.raises(DomainError) as e:
        w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)
    assert e.value.code in ("batch_open", "nothing_to_batch")
    with pytest.raises(DomainError) as e:
        w.do("cancel_difference_batch", ctx=w.boss_ctx, batch_id=bid, reason=None)
    assert e.value.code == "reason_required"
    w.do("cancel_difference_batch", ctx=w.boss_ctx, batch_id=bid, reason="zlé obdobie")
    assert _status(w, bid) == "cancelled" and _adjusted(w, bid) == []
    again = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)
    assert again["differences"] == 1
    with w.db.connect() as c:
        assert c.scalar(f"SELECT batch_id FROM {S}.difference_batch_line WHERE stock_difference_id = %(d)s",
                        {"d": d}) == again["batch_id"]
    w.do("cancel_difference_batch", ctx=w.boss_ctx, batch_id=again["batch_id"], reason="koniec testu")


def test_rules(dw):
    w = dw
    _drain(w)
    d = _counted(w, w.dl[1], w.da, w.da_code, 1, 3)
    with pytest.raises(DomainError) as e:
        w.do("create_difference_batch", ctx=w.ctx, warehouse_id=w.wh)          # skladník bez roly
    assert e.value.code == "forbidden"
    bid = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    cases = (([{"stock_difference_id": d, "category": "X" * 21}], "bad_category"),
             ([{"stock_difference_id": 0, "category": "PRIJ"}], "not_found"))
    for lines, code in cases:
        with pytest.raises(DomainError) as e:
            w.do("set_difference_category", ctx=w.boss_ctx, batch_id=bid, categories=lines)
        assert e.value.code == code
    with pytest.raises(DomainError) as e:
        w.do("confirm_difference_batch", ctx=w.ctx, batch_id=bid)
    assert e.value.code == "forbidden"
    w.do("cancel_difference_batch", ctx=w.boss_ctx, batch_id=bid, reason="koniec testu")
    with pytest.raises(DomainError) as e:
        w.do("set_difference_category", ctx=w.boss_ctx, batch_id=bid, categories=[])
    assert e.value.code == "bad_state"
