"""Z87: an order lacking goods is released shortened (warehouse setting short_release) — like the previous WMS,
not waiting for goods that may never come. The missing rest is undelivered at once and goes to the ERP."""
import json
from decimal import Decimal
from datetime import timedelta

import pytest

from stowmesh import waves
from stowmesh.ddl import upgrade_short_release
from stowmesh.domain import DomainError
from stowmesh.pickrules import db_now

S = "stowmesh"


def _free(w, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COALESCE(SUM(s.qty - s.allocated_qty), 0) FROM {S}.stock s JOIN {S}.location l "
                        "ON l.id = s.location_id WHERE s.item_id = %(i)s AND l.kind IN ('storage', 'pick')", {"i": item})


def _order(w, lines, status="short"):
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
               erp_doc_no="OBJ", lines=lines)
    assert w.do("allocate", order_id=out["order_id"])["status"] == status
    return out["order_id"]


def _confirmed(w, oid):
    with w.db.connect() as c:
        msgs = c.all(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                     "AND aggregate_id = %(o)s AND message_type = 'pick.confirmed'", {"o": oid})
    return [[(ln["erp_line_id"], Decimal(ln["picked"]), Decimal(ln["short"])) for ln in json.loads(m.payload)["lines"]] for m in msgs]


def test_short_order_released_shortened(world):
    w = world
    w.set("short_release", "now")
    w.received_stock("Y200", 3, to=w.a3)
    y, x = _free(w, w.y), _free(w, w.x)
    oid = _order(w, [("1", "Y200", y + 1), ("2", "X100", x + 2)])
    with w.db.connect() as c:
        alloc = c.column(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s ORDER BY id", {"o": oid})
    res = w.do("release", w.clerk_ctx, order_id=oid)
    assert res["status"] == ("released" if alloc else "picked")
    assert [(r["erp_line_id"], r["short"]) for r in res["shortened"]] == [("1", "1"), ("2", "2")]
    with w.db.connect() as c:
        lines = c.all(f"SELECT qty_allocated, qty_short, status FROM {S}.outbound_line "
                      "WHERE order_id = %(o)s ORDER BY line_no", {"o": oid})
    assert [(r.qty_allocated, r.qty_short, r.status) for r in lines] == [(y, 1, "allocated"), (x, 2, "allocated" if x else "short")]
    parcel = w.do("open_parcel", order_id=oid, sscc="000000000000000087")["parcel_id"]
    with w.db.connect() as c:
        tasks = c.all(f"SELECT id, qty FROM {S}.allocation WHERE order_id = %(o)s ORDER BY id", {"o": oid})
    for t in tasks:
        last = w.do("pick", task_id=w.task(t.id), qty=t.qty, parcel_id=parcel)
    assert last["order_status"] == "picked"
    assert _confirmed(w, oid) == [[("1", y, 1), ("2", x, 2)]]
    w.received_stock("Y200", 5, to=w.a3)                     # goods that come later do not go to a shortened order
    assert _free(w, w.y) == 5


def test_nothing_in_stock_is_done_at_once(world):
    w = world
    w.set("short_release", "wait")
    with w.db.begin() as c:                                    # an item the warehouse has never had
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        c.execute(f"INSERT INTO {S}.item (owner_id, sku, name) VALUES (%(o)s, 'Z-300', 'Z')", {"o": owner})
        item = c.scalar(f"SELECT id FROM {S}.item WHERE sku = 'Z-300'")
        c.execute(f"INSERT INTO {S}.erp_item_ref (erp_system_id, owner_id, erp_code, item_id) "
                  "VALUES (%(e)s, %(o)s, 'Z300', %(i)s)", {"e": w.erp, "o": owner, "i": item})
    oid = _order(w, [("1", "Z300", 2)])
    with pytest.raises(DomainError) as e:
        w.do("release", w.clerk_ctx, order_id=oid)            # short_release = wait: it waits for goods
    assert e.value.code == "bad_state"
    w.set("short_release", "now")
    assert w.do("release", w.clerk_ctx, order_id=oid)["status"] == "picked"
    assert _confirmed(w, oid) == [[("1", 0, 2)]]


def test_wave_takes_short_orders(world):
    w = world
    w.set("short_release", "now")
    w.received_stock("Y200", 1, to=w.a3)
    short = _order(w, [("1", "Y200", _free(w, w.y) + 1)])
    w.received_stock("X100", 1, to=w.a1)
    full = _order(w, [("1", "X100", 1)], "allocated")
    res = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[short, full], release=True)
    assert res["orders"] == sorted([short, full]) and res["skipped"] == []
    assert res["shortened"] == {short: [{"erp_line_id": "1", "erp_item_code": "Y200", "short": "1"}]}


def test_pool_waits_hours(world):
    w = world
    w.set("short_release", "wait")
    oid = _order(w, [("1", "Y200", _free(w, w.y) + 1)])
    with w.db.connect() as c:
        now = db_now(c)
        assert oid not in waves._pool(c, w.wh, now=now)[0]                 # wait
    w.set("short_release", "2")
    with w.db.connect() as c:
        assert oid not in waves._pool(c, w.wh, now=now)[0]                 # short for less than 2 hours
        assert oid in waves._pool(c, w.wh, now=now + timedelta(hours=3))[0]
    w.do("release", w.clerk_ctx, order_id=oid)                             # the office may release it at once


@pytest.mark.parametrize("value, ok", [("now", True), ("wait", True), ("12", True), ("0", False), ("x", False)])
def test_setting_values(world, value, ok):
    w = world
    if ok:
        w.do("set_setting", w.boss_ctx, warehouse_id=w.wh, name="short_release", value=value)
    else:
        with pytest.raises(DomainError):
            w.do("set_setting", w.boss_ctx, warehouse_id=w.wh, name="short_release", value=value)


def test_upgrade_short_release(world):
    """A database installed from today's schema already has it; a rerun changes nothing."""
    assert upgrade_short_release(world.db) == []
