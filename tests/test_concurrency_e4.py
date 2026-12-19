"""Concurrency of picking stage 4 (docs/behaviour.md 3.5): cart picks and sorting at once, two runs on one item/place,
two sorters on the same cart, two runs for the same cart. Error = a deadlock that did not pass on retry,
a wrong result or a finding of the invariant checker."""
import uuid

from stowmesh.domain import DomainError
from stowmesh.invariants import check

from tests.test_concurrency_v4 import ROUNDS, _parallel
from tests.test_e4 import _cart, _item, _loc, _order, _row

S = "stowmesh"


def _code(w, loc):
    with w.db.connect() as c:
        return c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": loc})


def _err_code(fn):
    try:
        fn()
    except DomainError as e:
        return e.code
    return None


def test_batch_collects_and_sorting_at_once(world):
    """Two batch runs pick the same item from the same place at once, then sorting runs at once from both carts
    (two sorters also on the same cart and item). Before picking, both runs request the same cart at once —
    exactly one gets it."""
    w = world
    _loc(w, "CE4-TR", 9500, kind="shipping")
    w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Batch", "pick": "batch", "sort_at": "CE4-TR"}])
    try:
        for r in range(max(3, ROUNDS // 3)):
            x, y = _item(w, f"CE4X{r}"), _item(w, f"CE4Y{r}")
            lx, ly = _loc(w, f"CE4-X{r}", 9510), _loc(w, f"CE4-Y{r}", 9520)
            w.received_stock(f"CE4X{r}", 10, to=lx)
            w.received_stock(f"CE4Y{r}", 10, to=ly)
            ca, cb = _cart(w, f"VZ-CE4A{r}"), _cart(w, f"VZ-CE4B{r}")
            a1, a2 = _order(w, [("1", f"CE4X{r}", 2)]), _order(w, [("1", f"CE4X{r}", 1), ("2", f"CE4Y{r}", 1)])
            b1, b2 = _order(w, [("1", f"CE4X{r}", 2)]), _order(w, [("1", f"CE4Y{r}", 1)])
            (ra,) = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[a1, a2], release=True)["runs"]
            (rb,) = w.do("create_wave", w.clerk_ctx, warehouse_id=w.wh, order_ids=[b1, b2], release=True)["runs"]
            w.do("assign_run", w.boss_ctx, run_id=ra, user_id=w.worker)
            w.do("assign_run", w.boss_ctx, run_id=rb, user_id=w.boss)

            # both runs request the same cart at once: exactly one gets it, the other cart_busy
            res, errors = _parallel(lambda: _err_code(lambda: w.do("start_run", run_id=ra, cart_code=_code(w, ca))),
                                    lambda: _err_code(lambda: w.do("start_run", w.boss_ctx, run_id=rb,
                                                                   cart_code=_code(w, ca))))
            assert errors == [] and sorted(res, key=str) == [None, "cart_busy"], (r, res, errors)
            if _row(w, "pick_run", ra).cart_location_id == ca:
                w.do("start_run", w.boss_ctx, run_id=rb, cart_code=_code(w, cb))
                carts = {ra: ca, rb: cb}
            else:
                w.do("start_run", run_id=ra, cart_code=_code(w, cb))
                carts = {ra: cb, rb: ca}

            # picks at once: the same item from the same place for two runs, two items of one run
            _, errors = _parallel(
                lambda: w.do("collect_stop", run_id=ra, item_id=x, qty=3, location_id=lx),
                lambda: w.do("collect_stop", run_id=ra, item_id=y, qty=1, location_id=ly),
                lambda: w.do("collect_stop", w.boss_ctx, run_id=rb, item_id=x, qty=2, location_id=lx),
                lambda: w.do("collect_stop", w.boss_ctx, run_id=rb, item_id=y, qty=1, location_id=ly))
            assert errors == [], (r, errors)
            assert w.stock(lx, x) == (5, 0) and w.stock(ly, y) == (8, 0)
            assert w.stock(carts[ra], x) == (3, 3) and w.stock(carts[rb], x) == (2, 2)

            # sorting at once from both carts; two sorters on the same cart and item
            parcels = {o: w.do("open_parcel", order_id=o, sscc=f"77{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
                       for o in (a1, a2, b1, b2)}
            _, errors = _parallel(
                lambda: w.do("sort_item", run_id=ra, item_id=x, parcel_id=parcels[a1], qty=2),
                lambda: w.do("sort_item", run_id=ra, item_id=x, parcel_id=parcels[a2], qty=1),
                lambda: w.do("sort_item", run_id=ra, item_id=y, parcel_id=parcels[a2], qty=1),
                lambda: w.do("sort_item", w.boss_ctx, run_id=rb, item_id=x, parcel_id=parcels[b1], qty=2),
                lambda: w.do("sort_item", w.boss_ctx, run_id=rb, item_id=y, parcel_id=parcels[b2], qty=1))
            assert errors == [], (r, errors)
            assert {_row(w, "outbound_order", o).status for o in (a1, a2, b1, b2)} == {"picked"}, r
            assert {_row(w, "pick_run", x_).status for x_ in (ra, rb)} == {"done"}, r
            assert w.stock(ca, x) == w.stock(cb, x) == (0, 0)
        with w.db.connect() as c:
            assert check(c) == {}
    finally:
        w.do("set_pick_rules", w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")
