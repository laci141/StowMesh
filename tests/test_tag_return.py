"""Returning an issued tag (Z82): goods with a tag issued in the original system (register import_issued_tags) or
in Stowmesh (issue_stock) were found again — the warehouse worker puts them back, the lead can cancel the return."""
import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from stowmesh.api.reads import typo_variants
from stowmesh.domain import DomainError, _insert
from stowmesh.tagreturn import issued_tag

S = "stowmesh"


@pytest.fixture(scope="module")
def tr(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt")
    w.set("issue_unannounced", 1)
    w.uhol = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="UHOLNIK-90", name="Úholník 90")["item_id"]
    w.vrut = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="VRUT-90", name="Vrut 90")["item_id"]
    return w


def line(code, sku="UHOLNIK-90", qty=10, day="2022-01-20", to="Zamestnanec 17 - súkromná spotreba"):
    return {"code": code, "item_code": sku, "qty": qty, "issued_on": day, "issued_to": to}


def imp(w, lines, ctx=None):
    return w.do("import_issued_tags", ctx=ctx or w.clerk_ctx, warehouse_id=w.wh, issued_lines=lines, source="dochadzka")


def tag(w, code):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": code})


def cand(w, code):
    with w.db.connect() as c:
        return issued_tag(c, code)


def test_register_imports_once_and_refuses_bad_lines(tr):
    w = tr
    assert imp(w, [line("1c22c8ak"), line("1B18FP0N", sku="VRUT-90", qty=25)]) == {
        "imported": 2, "skipped": [], "refused": {}}
    assert imp(w, [line("1C22C8AK"), line("1C22C8AG")]) == {"imported": 1, "skipped": ["1C22C8AK"], "refused": {}}
    got = cand(w, "1c22c8ak")
    assert (got["item_id"], got["qty"], got["issued_on"], got["issued_to"], got["tag_id"]) == (
        w.uhol, Decimal("10.000"), date(2022, 1, 20), "Zamestnanec 17 - súkromná spotreba", None)
    with w.db.connect() as c:                       # the code is taken over as a foreign label (Z72)
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '1C22C8AG'") == 1
    # a bad line does not stop the others: it is in refused and the good one is taken over
    got = imp(w, [line("ZZ1", sku="NEEXISTUJE"), line("ZZ2", qty=0), line("ZZ3", day="20.1.2022"),
                  line("TG0000000001"), line("A-01"), line("UHOLNIK-90"), line("ZZ4", sku="VRUT-90")])
    assert got["imported"] == 1 and got["skipped"] == []
    assert sorted(got["refused"]) == ["A-01", "TG0000000001", "UHOLNIK-90", "ZZ1", "ZZ2", "ZZ3"]
    assert "item NEEXISTUJE" in got["refused"]["ZZ1"] and "location" in got["refused"]["A-01"]
    assert cand(w, "ZZ4")["item_id"] == w.vrut
    with pytest.raises(DomainError) as e:
        imp(w, [])
    assert e.value.code == "bad_payload"
    with pytest.raises(DomainError) as e:            # the warehouse worker does not take over the register
        imp(w, [line("ZZ1")], ctx=w.ctx)
    assert e.value.code == "forbidden"
    assert cand(w, "ZZ1") is None


def test_return_puts_tag_on_place_up_to_issued_qty(tr):
    w = tr
    imp(w, [line("1C22CLKE")])
    with pytest.raises(DomainError) as e:
        w.do("tag_return", tag_code="1C22CLKE", to_location_id=w.a1, qty=11)
    assert e.value.code == "bad_qty" and "At most 10 " in str(e.value)
    r = w.do("tag_return", tag_code="1c22clke", to_location_id=w.a1, qty=8)
    t = tag(w, "1C22CLKE")
    assert (t.parent_id, t.tag_item_id, r["tag_id"], Decimal(r["qty"])) == (w.a1, w.uhol, t.id, 8)
    assert w.stock(t.id, w.uhol) == (8, 0)
    with w.db.connect() as c:
        m = c.one(f"SELECT kind, from_location_id, to_location_id, qty, user_id FROM {S}.stock_movement "
                  "WHERE to_location_id = %(t)s", {"t": t.id})
        x = c.one(f"SELECT * FROM {S}.tag_return WHERE id = %(i)s", {"i": r["tag_return_id"]})
    assert (m.kind, m.from_location_id, m.qty, m.user_id) == ("tag_return", None, 8, w.worker)
    assert (x.to_location_id, x.issue_id, x.user_id, x.device_id, x.cancelled_at) == (w.a1, None, w.worker, w.device,
                                                                                       None)
    assert cand(w, "1C22CLKE") is None               # a returned tag is an ordinary tag
    with pytest.raises(DomainError) as e:
        w.do("tag_return", tag_code="1C22CLKE", to_location_id=w.a1, qty=1)
    assert e.value.code == "not_issued"
    with pytest.raises(DomainError) as e:            # a tag with stock and an unknown code are not issued
        w.do("tag_return", tag_code="NIKDY-NEBOL", to_location_id=w.a1, qty=1)
    assert e.value.code == "not_issued"
    assert w.do("tag_move", tag_code="1C22CLKE", to_location_id=w.a2)["moved"] is True


def test_cancel_takes_stock_away_and_tag_can_return_again(tr):
    w = tr
    imp(w, [line("1C22CLKC")])
    rid = w.do("tag_return", tag_code="1C22CLKC", to_location_id=w.a1, qty=10)["tag_return_id"]
    with pytest.raises(DomainError) as e:            # the lead or the office may cancel
        w.do("cancel_tag_return", tag_return_id=rid)
    assert e.value.code == "forbidden"
    assert w.do("cancel_tag_return", ctx=w.boss_ctx, tag_return_id=rid)["cancelled"] is True
    t = tag(w, "1C22CLKC")
    assert w.stock(t.id, w.uhol) == (0, 0)
    with pytest.raises(DomainError) as e:
        w.do("cancel_tag_return", ctx=w.boss_ctx, tag_return_id=rid)
    assert e.value.code == "already_cancelled"
    assert cand(w, "1C22CLKC")["qty"] == 10          # issued again
    w.do("tag_return", tag_code="1C22CLKC", to_location_id=w.a2, qty=10)
    assert tag(w, "1C22CLKC").parent_id == w.a2 and w.stock(t.id, w.uhol) == (10, 0)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.tag_move WHERE tag_id = %(t)s AND reason = 'tag_return'",
                        {"t": t.id}) == 1


def test_cancel_refused_when_returned_goods_were_used(tr):
    w = tr
    imp(w, [line("1C22C8AE")])
    rid = w.do("tag_return", tag_code="1C22C8AE", to_location_id=w.a1, qty=10)["tag_return_id"]
    t = tag(w, "1C22C8AE")
    w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ",
         issue_lines=[{"location_id": t.id, "item_id": w.uhol, "qty": 3}])
    with pytest.raises(DomainError) as e:
        w.do("cancel_tag_return", ctx=w.boss_ctx, tag_return_id=rid)
    assert e.value.code == "stock_changed"


def test_tag_issued_in_stowmesh_can_return(tr):
    w = tr
    code = w.tags()[0]
    got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
        {"item_id": w.vrut, "qty": 6, "location_id": w.a3, "tag_code": code}])
    t = tag(w, code)
    assert got["lines"][0]["stock"][0]["tag_code"] == code and cand(w, code) is None
    w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="PROJ", recipient="Montáž Senec",
         issue_lines=[{"location_id": t.id, "item_id": w.vrut, "qty": 6}])
    got = cand(w, code)
    assert (got["item_id"], got["qty"], got["issued_to"], got["source"], got["tag_id"]) == (
        w.vrut, Decimal("6.000"), "Montáž Senec", "stowmesh", t.id)
    assert got["issue_id"] is not None and got["tag_issued_id"] is None
    with pytest.raises(DomainError) as e:            # review v22 A5: the person had other goods in hand
        w.do("tag_return", ctx=replace(w.ctx, client_step_id=uuid.uuid4(), item_id=w.uhol), tag_code=code, to_location_id=w.a1, qty=6)
    assert e.value.code == "wrong_item" and w.stock(t.id, w.vrut) == (0, 0)
    w.do("tag_return", tag_code=code, to_location_id=w.a1, qty=6)
    assert w.stock(t.id, w.vrut) == (6, 0) and tag(w, code).parent_id == w.a1
    assert cand(w, code) is None


def test_typo_variants_swap_o_zero_i_one():
    assert sorted(typo_variants("6514AT9O")) == ["6514AT90", "65I4AT90", "65I4AT9O"]
    assert sorted(typo_variants("1O")) == ["10", "I0", "IO"]
    assert typo_variants("ABC") == [] and typo_variants("0" * 9) == []
