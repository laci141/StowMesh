"""Picking stage 4 (docs/behaviour.md 3.5): collecting onto a cart with reservation, batch + sorting, merge, shipments.
Both dialects, invariant checker after the module."""
import json
import uuid
from decimal import Decimal

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


def _cart(w, code):
    with w.db.begin() as c:
        z = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind="cart"))


def _item(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _loc(w, code, walk, kind="storage", zone=None):
    with w.db.begin() as c:
        z = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        if zone:
            z = (c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(c)s",
                          {"w": w.wh, "c": zone})
                 or _insert(c, "zone", dict(warehouse_id=w.wh, code=zone, name=zone)))
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind=kind, walk_seq=walk))


def _order(w, lines):
    doc = w.next_doc("E4")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=lines)["order_id"]
    w.do("allocate", order_id=oid)
    return oid


def _released(w, lines):
    """An order released into a wave, its run assigned to worker w.ctx. Returns (order, run, tasks)."""
    doc = w.next_doc("E4")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=lines)["order_id"]
    w.do("allocate", order_id=oid)
    res = w.do("release", w.clerk_ctx, order_id=oid)
    run_id = res["runs"][0]
    with w.db.connect() as c:
        tasks = c.column(f"SELECT id FROM {S}.task WHERE pick_run_id = %(r)s ORDER BY stop_seq, id", {"r": run_id})
    return oid, run_id, tasks


def _row(w, table, row_id):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.{table} WHERE id = %(id)s", {"id": row_id})


def _err(code, fn, *a, **kw):
    with pytest.raises(DomainError) as e:
        fn(*a, **kw)
    assert e.value.code == code, e.value


def test_move_allocated_takes_reservation_to_cart_then_parcel(world):
    w = world
    w.received_stock("X100", 10, to=w.a1)
    cart = _cart(w, "VZ-E4A")
    oid, run_id, (tid,) = _released(w, [("1", "X100", 3)])
    line_id = _row(w, "task", tid).outbound_line_id

    _err("bad_state", w.do, "move_allocated", task_id=tid, qty=1)              # the run is not mine
    w.do("assign_run", w.boss_ctx, run_id=run_id, user_id=w.worker)
    _err("cart_required", w.do, "move_allocated", task_id=tid, qty=1)          # no cart
    w.do("start_run", run_id=run_id, cart_code="vz-e4a")

    r = w.do("move_allocated", task_id=tid, qty=2)
    assert (r["cart_location_id"], r["task_status"], r["task_left"]) == (cart, "in_progress", "3")
    assert w.stock(w.a1, w.x) == (8, 1) and w.stock(cart, w.x) == (2, 2)      # the reservation moved with the goods
    line = _row(w, "outbound_line", line_id)
    assert (line.qty_allocated, line.qty_picked) == (3, 0)                     # the ERP knows nothing yet
    assert _row(w, "task", tid).qty_done == 0
    assert _row(w, "outbound_order", oid).status == "picking"
    _err("over_pick", w.do, "move_allocated", task_id=tid, qty=2)
    w.do("move_allocated", task_id=tid, qty=1)
    assert w.stock(w.a1, w.x) == (7, 0) and w.stock(cart, w.x) == (3, 3)
    _err("nothing_to_move", w.do, "move_allocated", task_id=tid, qty=1)

    pid = w.do("open_parcel", order_id=oid, sscc=f"78{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    r = w.do("pick", task_id=tid, qty=3, parcel_id=pid, location_id=cart)       # from the cart into the parcel
    assert r["order_status"] == "picked" and "ask" not in r
    assert w.stock(cart, w.x) == (0, 0)
    line = _row(w, "outbound_line", line_id)
    assert (line.qty_allocated, line.qty_picked) == (0, 3)
    assert _row(w, "pick_run", run_id).status == "done"
    with w.db.connect() as c:
        kinds = [(m.kind, m.to_location_id == cart, m.from_location_id == cart) for m in c.all(
            f"SELECT kind, from_location_id, to_location_id FROM {S}.stock_movement WHERE task_id = %(t)s "
            "ORDER BY occurred_at, id", {"t": tid})]
    assert kinds == [("move", True, False), ("move", True, False), ("pick", False, True)]


def test_not_found_on_shelf_during_cart_run_reallocates_as_today(world):
    w = world
    w.received_stock("Y200", 1, to=w.a2)
    w.received_stock("Y200", 5, to=w.a3)
    cart = _cart(w, "VZ-E4B")
    oid, run_id, (tid,) = _released(w, [("1", "Y200", 2)])
    w.do("assign_run", w.boss_ctx, run_id=run_id, user_id=w.worker)
    w.do("start_run", run_id=run_id, cart_code="VZ-E4B")
    _err("wrong_location", w.do, "move_allocated", task_id=tid, qty=1, location_id=w.a1)
    w.do("move_allocated", task_id=tid, qty=1, location_id=w.a2)
    r = w.do("pick_short", task_id=tid, location_id=w.a3)                       # the rest on A-03 was not found
    assert r["short"] in (1, "1") and w.stock(cart, w.y) == (1, 1)                     # the goods stay on the cart
    pid = w.do("open_parcel", order_id=oid, sscc=f"78{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    r = w.do("pick", task_id=tid, qty=1, parcel_id=pid, location_id=cart)
    assert r["order_status"] == "picked" and w.stock(cart, w.y) == (0, 0)


def _num(v):
    return Decimal(str(v))


def test_batch_collects_stop_sum_for_all_orders_of_run(world):
    """G2: a batch run stop = location × item; the total goes onto the cart with task reservations in run order."""
    w = world
    b1, b2 = _item(w, "E4B1"), _item(w, "E4B2")
    l1, l2 = _loc(w, "E4-10", 9010), _loc(w, "E4-20", 9020)
    _loc(w, "E4-TR", 9030, kind="shipping")
    w.received_stock("E4B1", 10, to=l1)
    w.received_stock("E4B2", 10, to=l2)
    cart = _cart(w, "VZ-E4C")
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Batch", "pick": "batch", "sort_at": "E4-TR"}])
    try:
        o1 = _order(w, [("1", "E4B1", 2), ("2", "E4B2", 1)])
        o2 = _order(w, [("1", "E4B1", 3)])
        o3 = _order(w, [("1", "E4B2", 2)])
        (run_id,) = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[o1, o2, o3], release=True)["runs"]
        run = _row(w, "pick_run", run_id)
        assert run.method == "batch" and run.sort_location_id is not None
        w.do("assign_run", w.boss_ctx, run_id=run_id, user_id=w.worker)
        _err("cart_required", w.do, "collect_stop", run_id=run_id, item_id=b1, qty=1, location_id=l1)
        w.do("start_run", run_id=run_id, cart_code="VZ-E4C")
        _err("nothing_here", w.do, "collect_stop", run_id=run_id, item_id=b1, qty=1, location_id=l2)
        _err("over_pick", w.do, "collect_stop", run_id=run_id, item_id=b1, qty=6, location_id=l1)

        r = w.do("collect_stop", run_id=run_id, item_id=b1, qty=4, location_id=l1)     # took 4 of the total 5
        assert _num(r["stop_left"]) == 1
        got = {m["order_id"]: _num(m["qty"]) for m in r["moves"]}
        assert got == {o1: 2, o2: 2}                                   # tasks in run order, the first one full
        assert w.stock(l1, b1) == (6, 1) and w.stock(cart, b1) == (4, 4)
        r = w.do("collect_stop", run_id=run_id, item_id=b1, qty=1, location_id=l1)
        assert [(m["order_id"], _num(m["task_left"])) for m in r["moves"]] == [(o2, 3)]
        w.do("collect_stop", run_id=run_id, item_id=b2, qty=3, location_id=l2)
        assert w.stock(cart, b1) == (5, 5) and w.stock(cart, b2) == (3, 3) and w.stock(l2, b2) == (7, 0)
        _err("nothing_here", w.do, "collect_stop", run_id=run_id, item_id=b1, qty=1, location_id=l1)
        with w.db.connect() as c:
            picked = c.scalar(f"SELECT SUM(qty_picked) FROM {S}.outbound_line WHERE order_id IN "
                              "(%(a)s, %(b)s, %(c)s)", {"a": o1, "b": o2, "c": o3})
            tasks = c.all(f"SELECT id, outbound_order_id FROM {S}.task WHERE pick_run_id = %(r)s ORDER BY id",
                          {"r": run_id})
        assert picked == 0 and {_row(w, "outbound_order", o).status for o in (o1, o2, o3)} == {"picking"}

        assert len(tasks) == 4

        # G3 sorting at the sort location: item scan -> where it belongs, parcel scan -> pick from the cart
        parcels = {o: w.do("open_parcel", order_id=o, sscc=f"78{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
                   for o in (o1, o2, o3)}
        with pytest.raises(DomainError) as e:
            w.do("sort_item", run_id=run_id, item_id=b2, parcel_id=parcels[o2])
        assert e.value.code == "wrong_parcel"
        assert [(t["order_id"], _num(t["qty"]), t["parcels"]) for t in e.value.data["targets"]] == [
            (o1, 1, [parcels[o1]]), (o3, 2, [parcels[o3]])]                   # slot order
        r = w.do("sort_item", run_id=run_id, item_id=b1, parcel_id=parcels[o1], qty=2)
        assert (_num(r["order_left"]), r["order_status"]) == (0, "picking")
        _err("over_pick", w.do, "sort_item", run_id=run_id, item_id=b1, parcel_id=parcels[o2], qty=4)
        # review v22 run 392: a run let go takes no goods from its cart, so the scanner settles them before leave_run
        w.do("leave_run", run_id=run_id)
        _err("bad_state", w.do, "sort_item", run_id=run_id, item_id=b1, parcel_id=parcels[o2], qty=3)
        w.do("assign_run", w.boss_ctx, run_id=run_id, user_id=w.worker)
        assert w.do("sort_item", run_id=run_id, item_id=b1, parcel_id=parcels[o2], qty=3)["order_status"] == "picked"
        assert w.do("sort_item", run_id=run_id, item_id=b2, parcel_id=parcels[o1])["order_status"] == "picked"
        w.do("sort_item", run_id=run_id, item_id=b2, parcel_id=parcels[o3])
        assert w.stock(cart, b1) == (0, 0) and w.stock(cart, b2) == (1, 1)

        # 2nd piece for o3 missing on the cart: shortage as on a location; recount the cart, rest from the shelf
        (t3,) = [t.id for t in tasks if t.outbound_order_id == o3]
        r = w.do("pick_short", task_id=t3, location_id=cart)
        assert r["count_location_id"] is not None and _num(r["reallocated"]) == 1
        assert w.stock(cart, b2) == (1, 0) and w.stock(l2, b2) == (7, 1)
        w.do("collect_stop", run_id=run_id, item_id=b2, qty=1, location_id=l2)
        assert w.do("sort_item", run_id=run_id, item_id=b2, parcel_id=parcels[o3])["order_status"] == "picked"
        assert _row(w, "pick_run", run_id).status == "done"
        with w.db.connect() as c:
            lines = c.all(f"SELECT qty_picked, qty_allocated FROM {S}.outbound_line WHERE order_id IN "
                          "(%(a)s, %(b)s, %(c)s)", {"a": o1, "b": o2, "c": o3})
        assert sum(x.qty_picked for x in lines) == 8 and sum(x.qty_allocated for x in lines) == 0
    finally:
        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")


def test_merge_parts_collect_in_parallel_then_join_into_parcel(world):
    """G4: parts in parallel + merge — each part into its own tote, hand-over at the merge location, merge."""
    w = world
    m1, m2 = _item(w, "E4M1"), _item(w, "E4M2")
    la, lb = _loc(w, "E4-MA", 9110), _loc(w, "E4-MB", 9120, zone="E4Z")
    merge = _loc(w, "E4-SP", 9130, kind="shipping")
    w.received_stock("E4M1", 5, to=la)
    w.received_stock("E4M2", 5, to=lb)
    ca, cb = _cart(w, "VZ-M1"), _cart(w, "VZ-M2")
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Spojenie", "pick": "discrete", "split_by": "zone", "split_mode": "merge",
                 "merge_at": "E4-SP"}])
    try:
        oid = _order(w, [("1", "E4M1", 2), ("2", "E4M2", 3)])
        runs = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[oid], release=True)["runs"]
        assert len(runs) == 2
        parts = {_row(w, "pick_run", r).zone_id: _row(w, "pick_run", r) for r in runs}
        assert {(p.merge_location_id, p.after_run_id) for p in parts.values()} == {(merge, None)}   # no order
        with w.db.connect() as c:
            za = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": la})
            task_of = {r: c.scalar(f"SELECT id FROM {S}.task WHERE pick_run_id = %(r)s", {"r": r}) for r in runs}
        ra = parts[za].id
        (rb,) = [r for r in runs if r != ra]
        w.do("assign_run", w.boss_ctx, run_id=ra, user_id=w.worker)
        w.do("assign_run", w.boss_ctx, run_id=rb, user_id=w.boss)
        w.do("start_run", run_id=ra, cart_code="VZ-M1")
        w.do("start_run", w.boss_ctx, run_id=rb, cart_code="VZ-M2")

        _err("not_collected", w.do, "drop_cart", run_id=ra, location_id=merge)
        w.do("move_allocated", task_id=task_of[ra], qty=2)
        _err("wrong_location", w.do, "drop_cart", run_id=ra, location_id=la)
        w.do("drop_cart", run_id=ra, location_id=merge)
        _err("bad_state", w.do, "move_allocated", task_id=task_of[ra], qty=1)    # the cart is handed over
        assert w.do("take_next_run", warehouse_id=w.wh).get("run_id") != ra       # the worker is free

        pid = w.do("open_parcel", order_id=oid, sscc=f"78{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
        with pytest.raises(DomainError) as e:
            w.do("merge_order", order_id=oid, parcel_id=pid)
        assert e.value.code == "parts_missing" and e.value.data["runs"] == [rb]
        w.do("move_allocated", w.boss_ctx, task_id=task_of[rb], qty=3)
        _err("parts_missing", w.do, "merge_order", order_id=oid, parcel_id=pid)  # cart B is not at the location yet
        w.do("drop_cart", w.boss_ctx, run_id=rb, location_id=merge)
        assert _row(w, "outbound_order", oid).status == "picking"                  # done only after the merge

        r = w.do("merge_order", order_id=oid, parcel_id=pid)
        assert (_num(r["qty"]), r["order_status"], r["runs"]) == (5, "picked", sorted(runs))
        assert w.stock(ca, m1) == (0, 0) and w.stock(cb, m2) == (0, 0)
        assert {_row(w, "pick_run", x).status for x in runs} == {"done"}
        _err("not_found", w.do, "merge_order", order_id=oid, parcel_id=pid + 10**6)
    finally:
        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")


def test_last_parts_frozen_part_goes_last(world):
    """last_parts — the freezer part goes last, even if it is first on the route. With pass it is at the end of the
    chain; with merge it is released only when the other parts of its orders are handed over at the merge location."""
    w = world
    for sku in ("E4F1", "E4D1", "E4D2"):
        _item(w, sku)
    lf = _loc(w, "E4-FR", 9001, zone="E4FRZ")                  # the freezer is first on the route
    la, lb = _loc(w, "E4-DA", 9201, zone="E4DA"), _loc(w, "E4-DB", 9301, zone="E4DB")
    merge = _loc(w, "E4-SP2", 9401, kind="shipping")
    for sku, loc in (("E4F1", lf), ("E4D1", la), ("E4D2", lb)):
        w.received_stock(sku, 4, to=loc)
    carts = [_cart(w, f"VZ-P6{i}") for i in range(3)]
    with w.db.connect() as c:
        frz = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = 'E4FRZ'", {"w": w.wh})
    lines = [("1", "E4F1", 1), ("2", "E4D1", 1), ("3", "E4D2", 1)]
    _err("bad_rules", w.do, "set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "X", "pick": "discrete", "last_parts": ["E4FRZ"]}])                  # no split_by
    _err("bad_rules", w.do, "set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "X", "pick": "discrete", "split_by": "zone", "last_parts": ["NIE"]}])
    try:
        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
             rules=[{"name": "Postupne", "pick": "discrete", "split_by": "zone", "last_parts": ["E4FRZ"]}])
        res = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[_order(w, lines)], release=True)
        runs = [_row(w, "pick_run", r) for r in res["runs"]]
        assert [r.part_no for r in runs] == [1, 2, 3] and runs[2].zone_id == frz
        assert [r.after_run_id for r in runs] == [None, runs[0].id, runs[1].id]
        w.do("unrelease_wave", w.clerk_ctx, wave_id=res["wave_id"])
        w.do("cancel_wave", w.clerk_ctx, wave_id=res["wave_id"], reason="test")

        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
             rules=[{"name": "Spojenie", "pick": "discrete", "split_by": "zone", "split_mode": "merge",
                     "merge_at": "E4-SP2", "last_parts": ["E4FRZ"], "priority": 100}])
        oid = _order(w, lines)
        runs = [_row(w, "pick_run", r) for r in
                w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[oid], release=True)["runs"]]
        assert runs[2].zone_id == frz and [r.after_run_id for r in runs] == [None, None, runs[1].id]
        first, second, frozen = runs
        w.do("assign_run", w.boss_ctx, run_id=first.id, user_id=w.worker)
        w.do("assign_run", w.boss_ctx, run_id=second.id, user_id=w.boss)

        def taken_by_clerk():
            r = w.do("take_next_run", w.clerk_ctx, warehouse_id=w.wh).get("run_id")
            if r is not None and r != frozen.id:
                w.do("leave_run", w.clerk_ctx, run_id=r)
            return r

        with w.db.connect() as c:
            task_of = {r.id: c.scalar(f"SELECT id FROM {S}.task WHERE pick_run_id = %(r)s", {"r": r.id})
                       for r in runs}
        for run, ctx, cart in ((first, w.ctx, carts[0]), (second, w.boss_ctx, carts[1])):
            assert taken_by_clerk() != frozen.id                     # frozen waits for the other parts
            with w.db.connect() as c:
                code = c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": cart})
            w.do("start_run", ctx, run_id=run.id, cart_code=code)
            w.do("move_allocated", ctx, task_id=task_of[run.id], qty=1)
            w.do("drop_cart", ctx, run_id=run.id, location_id=merge)
        assert taken_by_clerk() == frozen.id                         # now the frozen part is collected last
        with w.db.connect() as c:
            code = c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": carts[2]})
        w.do("start_run", w.clerk_ctx, run_id=frozen.id, cart_code=code)
        w.do("move_allocated", w.clerk_ctx, task_id=task_of[frozen.id], qty=1)
        w.do("drop_cart", w.clerk_ctx, run_id=frozen.id, location_id=merge)
        pid = w.do("open_parcel", order_id=oid, sscc=f"78{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
        assert w.do("merge_order", order_id=oid, parcel_id=pid)["order_status"] == "picked"
    finally:
        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")


# ------------------------------------------------------------------ shipments (G5–G7)

SHIP_TO = {"street": "Dlhá 7", "zip": "94901"}


def _sscc():
    return f"79{uuid.uuid4().int % 10**16:016d}"


def _cust_order(w, lines, customer):
    doc = w.next_doc("E4S")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=lines, customer_ref=customer, ship_to=SHIP_TO)["order_id"]
    w.do("allocate", order_id=oid)
    return oid


def _tasks_of(w, order_id):
    with w.db.connect() as c:
        return c.all(f"SELECT t.id, t.pick_run_id, t.item_id, (SELECT SUM(a.qty - a.picked_qty - a.short_qty) "
                     f"FROM {S}.allocation a WHERE a.task_id = t.id AND a.status = 'open') AS rest "
                     f"FROM {S}.task t WHERE t.outbound_order_id = %(o)s AND t.kind = 'pick' "
                     "AND t.status IN ('open', 'assigned', 'in_progress') ORDER BY t.id", {"o": order_id})


def _pick_into(w, order_id, parcel_id):
    for t in _tasks_of(w, order_id):
        w.do("pick", task_id=t.id, qty=t.rest, parcel_id=parcel_id)


def _grouping(w, level, rule):
    w.set("pick_grouping", level)
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test", rules=[rule])


def _ungroup(w):
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")
    w.set("pick_grouping", "none")


def test_handling_unit_shipment_leaves_together(world):
    """G5 + G6: orders with the same key form a shipment on release; handling_unit = parcels separately, the whole
    shipment ships at once with the carrier document; a new order after shipping gets a new shipment."""
    w = world
    _item(w, "E4H1")
    w.received_stock("E4H1", 20, to=_loc(w, "E4-H1", 9210))
    _grouping(w, "handling_unit", {"name": "Paleta", "pick": "discrete", "grouping": "handling_unit"})
    try:
        a = _cust_order(w, [("1", "E4H1", 2)], "HU-1")
        b = _cust_order(w, [("1", "E4H1", 3)], "HU-1")
        other = _cust_order(w, [("1", "E4H1", 1)], "HU-2")
        w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[a, b, other], release=True)
        sa, sb, so = (_row(w, "outbound_order", o).shipment_id for o in (a, b, other))
        assert sa == sb and so not in (None, sa)
        sh = _row(w, "shipment", sa)
        assert (sh.merge_level, sh.status, len(sh.group_key)) == ("handling_unit", "open", 64)

        parcels = {o: w.do("open_parcel", order_id=o, sscc=_sscc())["parcel_id"] for o in (a, b, other)}
        _err("bad_parcel", w.do, "pick", task_id=_tasks_of(w, a)[0].id, qty=1, parcel_id=parcels[b])
        for o in (a, b, other):
            _pick_into(w, o, parcels[o])
            w.do("close_parcel", parcel_id=parcels[o])
        w.do("pack_order", order_id=a)
        with pytest.raises(DomainError) as e:
            w.do("ship_shipment", shipment_id=sa)
        assert e.value.code == "shipment_incomplete" and [x["order_id"] for x in e.value.data["orders"]] == [b]
        w.do("pack_order", order_id=b)
        with pytest.raises(DomainError) as e:
            w.do("ship_order", order_id=a)                       # the pallet leaves all at once
        assert e.value.code == "ship_with_shipment" and e.value.data["shipment_id"] == sa
        r = w.do("ship_shipment", shipment_id=sa, carrier_doc_no="CMR-1", tracking={parcels[a]: "T-A"})
        assert (r["status"], r["orders"], r["parcels"], _num(r["units"])) == ("shipped", [a, b], 2, 5)
        sh = _row(w, "shipment", sa)
        assert (sh.status, sh.carrier_doc_no) == ("shipped", "CMR-1") and sh.shipped_at is not None
        assert {_row(w, "outbound_order", o).status for o in (a, b)} == {"shipped"}
        assert _row(w, "parcel", parcels[a]).tracking_no == "T-A"
        _err("bad_state", w.do, "ship_shipment", shipment_id=sa)

        late = _cust_order(w, [("1", "E4H1", 1)], "HU-1")          # same key after shipping = new shipment
        w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[late], release=True)
        sl = _row(w, "outbound_order", late).shipment_id
        assert sl not in (None, sa)
        w.do("cancel_order", w.clerk_ctx, order_id=late, reason="zákazník zrušil")
        assert _row(w, "shipment", sl).status == "cancelled"           # no live order
        w.do("pack_order", order_id=other)
        w.do("ship_shipment", shipment_id=so)
        assert _row(w, "shipment", so).status == "shipped"
    finally:
        _ungroup(w)


def test_pick_level_shipment_ships_by_order(world):
    """G5: with pick, shipment orders are picked together but shipped separately; the shipment ships with the last."""
    w = world
    _item(w, "E4K1")
    w.received_stock("E4K1", 10, to=_loc(w, "E4-K1", 9310))
    _grouping(w, "pick", {"name": "Spolu", "pick": "discrete", "grouping": "pick"})
    try:
        a = _cust_order(w, [("1", "E4K1", 1)], "PK-1")
        b = _cust_order(w, [("1", "E4K1", 2)], "PK-1")
        (run_id,) = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[a, b], release=True)["runs"]
        sid = _row(w, "outbound_order", a).shipment_id
        assert sid == _row(w, "outbound_order", b).shipment_id and _row(w, "shipment", sid).merge_level == "pick"
        _err("bad_state", w.do, "open_parcel", shipment_id=sid, sscc=_sscc())      # a shared parcel only with parcel
        for o in (a, b):
            pid = w.do("open_parcel", order_id=o, sscc=_sscc())["parcel_id"]
            _pick_into(w, o, pid)
            w.do("close_parcel", parcel_id=pid)
            w.do("pack_order", order_id=o)
        w.do("ship_order", order_id=a)
        assert _row(w, "shipment", sid).status == "open"
        w.do("ship_order", order_id=b)
        assert _row(w, "shipment", sid).status == "shipped"
    finally:
        _ungroup(w)


def test_shared_parcel_carries_order_on_each_piece(world):
    """G7: shared parcel of a shipment (parcel); the stock row in it carries the order — ERP confirmation per order,
    a cancelled order returns only its pieces, the whole shipment ships."""
    w = world
    p1, p2 = _item(w, "E4P1"), _item(w, "E4P2")
    l1, l2 = _loc(w, "E4-P1", 9410), _loc(w, "E4-P2", 9420)
    w.received_stock("E4P1", 10, to=l1)
    w.received_stock("E4P2", 10, to=l2)
    _grouping(w, "parcel", {"name": "Spoločný", "pick": "cluster", "slots": 2, "grouping": "parcel"})
    try:
        a = _cust_order(w, [("1", "E4P1", 2)], "PC-1")
        b = _cust_order(w, [("1", "E4P1", 1), ("2", "E4P2", 1)], "PC-1")
        other = _cust_order(w, [("1", "E4P2", 1)], "PC-2")
        w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[a, b, other], release=True)
        sid = _row(w, "outbound_order", a).shipment_id
        assert _row(w, "outbound_order", b).shipment_id == sid and _row(w, "shipment", sid).merge_level == "parcel"
        assert {t.pick_run_id for t in _tasks_of(w, a) + _tasks_of(w, b)} == {_tasks_of(w, a)[0].pick_run_id}

        _err("invalid_request", w.do, "open_parcel", order_id=a, shipment_id=sid, sscc=_sscc())
        pid = w.do("open_parcel", shipment_id=sid, sscc=_sscc())["parcel_id"]
        assert _row(w, "parcel", pid).outbound_order_id is None
        _err("bad_parcel", w.do, "pick", task_id=_tasks_of(w, other)[0].id, qty=1, parcel_id=pid)  # another shipment
        _pick_into(w, a, pid)
        _pick_into(w, b, pid)
        with w.db.connect() as c:
            rows = c.all(f"SELECT outbound_order_id, item_id, qty FROM {S}.stock WHERE parcel_id = %(p)s "
                         "ORDER BY outbound_order_id, item_id", {"p": pid})
        assert [(r.outbound_order_id, r.item_id, _num(r.qty)) for r in rows] == [(a, p1, 2), (b, p1, 1), (b, p2, 1)]

        # b cancelled after picking: only its goods come back from the shared parcel
        assert w.do("cancel_order", w.clerk_ctx, order_id=b, reason="zákazník zrušil")["status"] == "cancel_pending"
        _err("insufficient_stock", w.do, "unpick", parcel_id=pid, item_id=p1, qty=2, location_id=l1)
        w.do("unpick", parcel_id=pid, item_id=p1, qty=1, location_id=l1)
        assert w.do("unpick", parcel_id=pid, item_id=p2, qty=1, location_id=l2)["order_status"] == "cancelled"
        assert _row(w, "shipment", sid).status == "open"                  # a is live

        w.do("close_parcel", parcel_id=pid)
        w.do("pack_order", order_id=a)
        _err("bad_state", w.do, "reopen_parcel", parcel_id=pid)          # a is handed over to the ERP
        with w.db.connect() as c:
            payload = c.scalar(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_id = %(o)s "
                               "AND message_type = 'shipment.confirmed'", {"o": a})
        (parcel,) = (payload if isinstance(payload, dict) else json.loads(payload))["parcels"]
        assert parcel["shared"] is True and _num(parcel["units"]) == 2
        assert [(x["erp_item_code"], _num(x["qty"])) for x in parcel["lines"]] == [("E4P1", 2)]
        _err("ship_with_shipment", w.do, "ship_order", order_id=a)
        r = w.do("ship_shipment", shipment_id=sid)
        assert (r["orders"], r["parcels"], _num(r["units"])) == ([a], 1, 2)
        assert _row(w, "parcel", pid).status == "shipped" and _row(w, "shipment", sid).status == "shipped"
        with w.db.connect() as c:
            assert c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE parcel_id = %(p)s", {"p": pid}) == 0

        pid2 = w.do("open_parcel", order_id=other, sscc=_sscc())["parcel_id"]
        _pick_into(w, other, pid2)
        w.do("close_parcel", parcel_id=pid2)
        w.do("pack_order", order_id=other)
        w.do("ship_shipment", shipment_id=_row(w, "outbound_order", other).shipment_id)
    finally:
        _ungroup(w)


# ------------------------------------------------------------------ cart stock checker (G8)

class _Rollback(Exception):
    pass


def _broken(w, sql, params):
    """Names of failed 16_* checks after corrupting the state; the change is rolled back."""
    from stowmesh import invariants
    out = {}
    with pytest.raises(_Rollback):
        with w.db.begin() as c:
            c.execute(sql, params)
            out = {k for k in invariants.check(c) if k.startswith("16_")}
            raise _Rollback
    return out


def _clean(w):
    from stowmesh import invariants
    with w.db.connect() as c:
        return {k: v for k, v in invariants.check(c).items() if k.startswith("16_")}


def test_cart_stock_belongs_to_live_run_of_that_cart(world):
    """G8: reserved goods on a cart belong to the live run with that cart; a cart has one live run; goods go onto a
    cart of a live run only by collection (Z92: a cart without a run is an ordinary location); a cancel during collection leaves goods free on the cart until the worker returns them."""
    w = world
    g = _item(w, "E4G8")
    l1 = _loc(w, "E4-G8", 9510)
    src = w.received_stock("E4G8", 10, to=l1)["to_stock_id"]
    ca, cb = _cart(w, "VZ-G8A"), _cart(w, "VZ-G8B")
    o1, r1, (t1,) = _released(w, [("1", "E4G8", 3)])
    w.do("assign_run", w.boss_ctx, run_id=r1, user_id=w.worker)
    w.do("start_run", run_id=r1, cart_code="VZ-G8A")
    w.do("move_allocated", task_id=t1, qty=2)
    assert w.stock(ca, g) == (2, 2) and _clean(w) == {}
    _err("cart_busy", w.do, "putaway", stock_id=src, qty=1, to_location_id=ca)       # the cart of a live run: only collection

    w.do("leave_run", run_id=r1)                                    # the cart with goods stays with the run
    w.do("assign_run", w.boss_ctx, run_id=r1, user_id=w.worker)
    _err("cart_has_goods", w.do, "start_run", run_id=r1, cart_code="VZ-G8B")
    w.do("start_run", run_id=r1, cart_code="VZ-G8A")

    # checker: goods on a cart the run does not have; two live runs on one cart; a run ended with goods
    assert _broken(w, f"UPDATE {S}.pick_run SET cart_location_id = %(c)s WHERE id = %(r)s",
                   {"c": cb, "r": r1}) == {"16_cart_allocated_run"}
    o2, r2, _ = _released(w, [("1", "E4G8", 1)])
    assert _broken(w, f"UPDATE {S}.pick_run SET cart_location_id = %(c)s WHERE id = %(r)s",
                   {"c": ca, "r": r2}) == {"16_cart_one_live_run"}
    assert "16_cart_allocated_run" in _broken(w, f"UPDATE {S}.pick_run SET status = 'done', done_at = created_at "
                                              "WHERE id = %(r)s",
                                              {"r": r1})

    # cancel during collection: the reservation is released (R9), goods stay free on the cart; the cart gets no new run
    w.do("cancel_order", w.clerk_ctx, order_id=o1, reason="zákazník zrušil")
    assert _row(w, "pick_run", r1).status == "cancelled" and w.stock(ca, g) == (2, 0) and _clean(w) == {}
    w.do("assign_run", w.boss_ctx, run_id=r2, user_id=w.worker)
    with pytest.raises(DomainError) as e:
        w.do("start_run", run_id=r2, cart_code="VZ-G8A")
    assert e.value.code == "cart_not_empty"
    assert [(x["item_id"], _num(x["qty"])) for x in e.value.data["items"]] == [(g, 2)]
    with w.db.connect() as c:
        on_cart = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                           {"l": ca, "i": g})
    w.do("putaway", stock_id=on_cart, qty=2, to_location_id=l1, reason="z vozíka")
    w.do("start_run", run_id=r2, cart_code="VZ-G8A")
    assert w.stock(l1, g) == (10, 1) and w.stock(ca, g) == (0, 0)
    w.do("cancel_order", w.clerk_ctx, order_id=o2, reason="koniec testu")
