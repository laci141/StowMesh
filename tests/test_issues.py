"""Issue without an ERP document (Z63, docs/behaviour.md 3.9): reason, free and held stock, not allocated, all or
nothing, stock.issued message, owner without ERP, switch, role, step retry."""
import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from stowmesh import core
from stowmesh.domain import Ctx, DomainError, _insert, run

S = "stowmesh"


@pytest.fixture(scope="module")
def iss(world):
    w = world
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="damaged", name="Poškodené / likvidácia")
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="SAMPLE", name="Vzorka")
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})

        def loc(code, kind="storage"):
            return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind))

        w.b = {n: loc(f"B-{n:02d}") for n in range(1, 9)}
        w.cart = loc("VOZIK-1", "cart")
        w.own = _insert(c, "owner", dict(code="VYBAVENIE", name="Vybavenie dielne"))
        w.drill = _insert(c, "item", dict(owner_id=w.own, sku="VRTACKA", name="Vŕtačka"))
    w.mig = 0
    return w


def put(w, loc, item, qty, best_before=None):
    w.mig += 1
    return w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig,
                best_before=best_before)


def test_opening_keeps_the_age_of_goods(iss):
    """Z106: goods moved from another system go out by the date they came there, not by the day of the move."""
    w = iss
    old, new = w.b[7], w.b[8]
    with w.db.begin() as c:
        item = _insert(c, "item", dict(owner_id=w.own, sku="VEK", name="Vek zásoby"))
    for loc, d in ((new, "2021-12-02"), (old, "2020-09-23")):
        w.mig += 1
        w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=5, migration_id=w.mig,
             fifo_date=date.fromisoformat(d))
    with w.db.connect() as c:
        rows = c.all(f"SELECT s.location_id, lt.fifo_date FROM {S}.stock s JOIN {S}.lot lt ON lt.id = s.lot_id "
                     "WHERE s.item_id = %(i)s ORDER BY lt.fifo_date", {"i": item})
    assert [(r.location_id, str(r.fifo_date)[:10]) for r in rows] == [(old, "2020-09-23"), (new, "2021-12-02")]

    # a wrong row of the conversion is taken back and written again; only of that conversion, only before go-live
    back = dict(ctx=w.boss_ctx, location_id=new, item_id=item)
    with pytest.raises(DomainError) as e:
        w.do("undo_opening", **back, migration_id=w.mig)                                # that one wrote the other place
    assert e.value.code == "not_found"
    assert Decimal(w.do("undo_opening", **back, migration_id=w.mig - 1)["qty"]) == 5
    w.do("opening", **back, qty=4, migration_id=w.mig - 1, fifo_date=date(2021, 12, 2))
    assert (w.stock(new, item)[0], w.stock(old, item)[0]) == (4, 5)
    w.set("live", "1")
    try:
        with pytest.raises(DomainError) as e:
            w.do("undo_opening", **back, migration_id=w.mig - 1)
        assert e.value.code == "live"
    finally:
        w.set("live", "0")


def day(w, n):
    """A use-by date n days after today of the warehouse — a fixed date would expire one day (AI review v19 N1)."""
    with w.db.connect() as c:
        return core.local_today(c, w.wh) + timedelta(days=n)


def issue(w, lines, ctx=None, **kw):
    return w.do("issue_stock", ctx=ctx or w.boss_ctx, warehouse_id=w.wh, reason=kw.pop("reason", "SAMPLE"),
                issue_lines=lines, **kw)


def messages(w, issue_id):
    with w.db.connect() as c:
        rows = c.all(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'stock_issue' "
                     "AND aggregate_id = %(i)s ORDER BY id", {"i": issue_id})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rows]


def movements(w, issue_id):
    with w.db.connect() as c:
        return [(r.kind, r.from_location_id, r.lot_id, r.qty, r.from_hold, r.reason_code) for r in c.all(
            f"SELECT * FROM {S}.stock_movement WHERE issue_id = %(i)s ORDER BY id", {"i": issue_id})]


def test_reason_codes(iss):
    w = iss
    assert w.do("upsert_issue_reason", ctx=w.clerk_ctx, code=" sample ", name="Vzorka pre zákazníka") == {
        "code": "SAMPLE", "created": False}
    with pytest.raises(DomainError) as e:
        w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="", name="x")
    assert e.value.code == "bad_reason"


def test_issue_oldest_lot_first_and_message(iss):
    w = iss
    late = put(w, w.b[1], w.x, 3, best_before=day(w, 90))
    early = put(w, w.b[1], w.x, 2, best_before=day(w, 60))
    ylot = put(w, w.b[2], w.y, 4)["lot_id"]
    r = issue(w, [{"location_id": w.b[1], "item_id": w.x, "qty": 3}, {"location_id": w.b[2], "item_id": w.y, "qty": 1},
                  {"location_id": w.b[1], "item_id": w.x, "qty": "1"}], recipient=" Autoservis Novák ", note="výstava")
    assert r["issue_no"] == f"VY{r['issue_id']}" and r["erp_system_id"] == w.erp
    assert [(ln["location_id"], ln["item_id"], ln["qty"]) for ln in r["lines"]] == [(w.b[1], w.x, "4"),
                                                                                     (w.b[2], w.y, "1")]
    assert w.stock(w.b[1], w.x) == (1, 0) and w.stock(w.b[2], w.y) == (3, 0)
    assert movements(w, r["issue_id"]) == [("issue", w.b[1], early["lot_id"], 2, None, "SAMPLE"),
                                           ("issue", w.b[1], late["lot_id"], 2, None, "SAMPLE"),
                                           ("issue", w.b[2], ylot, 1, None, "SAMPLE")]
    [(kind, body)] = messages(w, r["issue_id"])
    assert kind == "stock.issued"
    assert body["erp_doc_no"] == r["issue_no"] and body["warehouse"] == "W1"
    assert body["reason"] == {"code": "SAMPLE", "name": "Vzorka pre zákazníka"}
    assert body["recipient"] == "Autoservis Novák" and body["note"] == "výstava"
    assert body["lines"] == [{"erp_item_code": "X100", "qty": "4"}, {"erp_item_code": "Y200", "qty": "1"}]
    assert body["stock_effect"] == [{"erp_item_code": "X100", "qty": "-4"}, {"erp_item_code": "Y200", "qty": "-1"}]
    assert "item_id" not in json.dumps(body)


def test_reserved_stock_is_not_issued(iss):
    w = iss
    put(w, w.a3, w.y, 5, best_before=day(w, 30))          # FEFO: the allocation takes exactly this lot
    doc = w.next_doc("OBJ")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", 3)])
    w.do("allocate", order_id=o["order_id"])
    reserved = w.stock(w.a3, w.y)[1]
    free = w.stock(w.a3, w.y)[0] - reserved
    assert (reserved, free) == (3, 2)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.a3, "item_id": w.y, "qty": free + 1}])
    assert e.value.code == "insufficient_stock"
    assert Decimal(e.value.data["available"]) == free and Decimal(e.value.data["allocated"]) == reserved
    issue(w, [{"location_id": w.a3, "item_id": w.y, "qty": free}])
    assert w.stock(w.a3, w.y) == (reserved, reserved)
    w.do("cancel_order", ctx=w.boss_ctx, order_id=o["order_id"], reason="koniec testu")


def test_held_stock_only_explicitly(iss):
    w = iss
    held = w.received_stock("X100", 2, to=w.b[3], hold="QC")
    assert held
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[3], "item_id": w.x, "qty": 1}], reason="DAMAGED")
    assert e.value.code == "insufficient_stock"
    r = issue(w, [{"location_id": w.b[3], "item_id": w.x, "qty": 2, "hold": "qc"}], reason="DAMAGED")
    assert [(m[0], m[3], m[4]) for m in movements(w, r["issue_id"])] == [("issue", 2, "QC")]
    assert w.stock(w.b[3], w.x) == (0, 0)


def test_unconfirmed_receipt_is_not_issued(iss):
    w = iss
    before = w.stock(w.dock, w.y)[0]
    w.received_stock("Y200", 2, confirm=False)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.dock, "item_id": w.y, "qty": before + 1}])
    assert e.value.code == "insufficient_stock"


def test_all_or_nothing(iss):
    w = iss
    put(w, w.b[4], w.x, 2)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[4], "item_id": w.x, "qty": 2}, {"location_id": w.b[5], "item_id": w.y, "qty": 1}])
    assert e.value.code == "insufficient_stock" and e.value.data["location_id"] == w.b[5]
    assert w.stock(w.b[4], w.x) == (2, 0)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement WHERE from_location_id = %(l)s AND kind = 'issue'",
                        {"l": w.b[4]}) == 0


@pytest.mark.parametrize("lines, code", [
    ([], "lines_required"),
    ([{"location_id": 0, "item_id": 1, "qty": 1}], "not_found"),
    ([{"item_id": 1, "qty": 1}], "bad_line"),
    ([{"location_id": 1, "item_id": 1, "qty": "0"}], "bad_qty"),
])
def test_bad_lines(iss, lines, code):
    w = iss
    with pytest.raises(DomainError) as e:
        issue(w, lines)
    assert e.value.code == code


def test_rules(iss):
    w = iss
    put(w, w.b[6], w.x, 3)
    one = [{"location_id": w.b[6], "item_id": w.x, "qty": 1}]
    for kw, code in ((dict(reason=""), "reason_required"), (dict(reason="OPRAVA"), "bad_reason")):
        with pytest.raises(DomainError) as e:
            issue(w, one, **kw)
        assert e.value.code == code
    with pytest.raises(DomainError) as e:                       # warehouse worker without the lead / office role
        issue(w, one, ctx=w.ctx)
    assert e.value.code == "forbidden"
    with pytest.raises(DomainError) as e:                       # cart = picking in progress
        issue(w, [{"location_id": w.cart, "item_id": w.x, "qty": 1}])
    assert e.value.code == "bad_location"
    w.set("issue_unannounced", 0)
    try:
        with pytest.raises(DomainError) as e:
            issue(w, one)
        assert e.value.code == "issues_disabled"
    finally:
        w.set("issue_unannounced", 1)
    assert w.stock(w.b[6], w.x) == (3, 0)


def test_local_equipment_sends_nothing_and_owners_do_not_mix(iss):
    w = iss
    put(w, w.b[7], w.drill, 2)
    put(w, w.b[7], w.x, 1)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[7], "item_id": w.drill, "qty": 1}, {"location_id": w.b[7], "item_id": w.x, "qty": 1}])
    assert e.value.code == "mixed_owner"
    r = issue(w, [{"location_id": w.b[7], "item_id": w.drill, "qty": 1}], reason="DAMAGED")
    assert r["erp_system_id"] is None and messages(w, r["issue_id"]) == []
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[7], "item_id": w.x, "qty": 1}], erp_system_id=w.erp + 99)
    assert e.value.code == "wrong_erp_system"


def test_tagged_stock_issued_by_tag(iss):
    """Z30/Z31: stock on a tag is issued by scanning the tag; a rack scan can't identify it, says which tag to scan."""
    from tests.test_concurrency_v4 import _item
    w = iss
    item, code = _item(w, "IS-TAG")
    tag_code = w.tags(1)[0]
    w.mig += 1
    tag = w.do("opening", ctx=w.boss_ctx, location_id=w.b[5], item_id=item, qty=2, migration_id=w.mig,
               tag_code=tag_code)["location_id"]
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[5], "item_id": item, "qty": 1}], reason="DAMAGED")
    assert e.value.code == "tag_required" and e.value.data["tags"] == [tag_code]
    r = issue(w, [{"location_id": tag, "item_id": item, "qty": 1}], reason="DAMAGED")
    assert w.stock(tag, item) == (1, 0)
    assert [(m[0], m[1], m[3]) for m in movements(w, r["issue_id"])] == [("issue", tag, 1)]
    ((kind, payload),) = messages(w, r["issue_id"])
    assert kind == "stock.issued" and payload["lines"] == [{"erp_item_code": code, "qty": "1"}]


def test_concurrent_issue_and_allocate(iss):
    """Issuing and allocating the same last stock, also two issues at once: one wins, stock does not go negative."""
    from tests.test_concurrency_v4 import ROUNDS, _item, _locs, _parallel
    w = iss
    for r in range(max(ROUNDS // 5, 3)):
        item, code = _item(w, f"IS-{r}")
        (loc,) = _locs(w, f"IS{r}", 1)
        put(w, loc, item, 3)
        oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("IS"),
                   erp_doc_no="IS", lines=[("1", code, 3)])["order_id"]
        line = [{"location_id": loc, "item_id": item, "qty": 3}]
        res, err = _parallel(lambda: issue(w, line), lambda: w.do("allocate", order_id=oid))
        issued = res[0] is not None
        assert issued != (res[1]["status"] == "allocated"), (res, err)
        assert w.stock(loc, item) == ((0, 0) if issued else (3, 3))
        w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="koniec kola")

        put(w, loc, item, 3)
        have = w.stock(loc, item)[0]
        most = [{"location_id": loc, "item_id": item, "qty": have - 1}]
        res, err = _parallel(lambda: issue(w, most), lambda: issue(w, most))
        assert sum(x is not None for x in res) == 1 and len(err) == 1, (res, err)
        assert w.stock(loc, item) == (1, 0)


def test_step_replay(iss):
    w = iss
    put(w, w.b[8], w.y, 5)
    ctx = Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4())
    lines = [{"location_id": w.b[8], "item_id": w.y, "qty": 2}]
    first = run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE", issue_lines=lines)
    again = run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE", issue_lines=lines)
    assert again["replayed"] is True and again["issue_id"] == first["issue_id"]
    assert w.stock(w.b[8], w.y) == (3, 0)
    with pytest.raises(DomainError) as e:
        run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE",
            issue_lines=[{**lines[0], "qty": 3}])
    assert e.value.code == "step_conflict"
