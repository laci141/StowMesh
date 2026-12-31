"""Review v24: a whole count of one place goes on while a step still at work holds the rows of the count of another place
(review v23 A3, each place in the code that locks by a condition - the tests so far hold only that of late_moves)."""
import threading

import pytest

from stowmesh import counting
from stowmesh.core import S, insert, locked

from tests.test_late_moves import _late, _now
from tests.test_review_v4e import _loc


@pytest.mark.parametrize("table", ["count_location", "count_entry", "stock_check"])
def test_a_count_does_not_wait_for_the_count_of_another_place(world, table):
    w = world
    w.set("count_check", "0")
    n = table[-5:].upper()
    a, b, c_ = (_loc(w, f"WT-{n}{x}") for x in "ABC")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    tag, far = w.tags(2)
    w.received_stock("Y200", 4, to=a, tag_code=tag)
    w.received_stock("Y200", 4, to=b, tag_code=far)
    other = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[b])["count_id"]
    w.do("count_scan", w.boss_ctx, count_id=other, location_id=b, item_id=w.y, qty=0)
    w.do("count_scan", w.boss_ctx, count_id=other, location_id=b, tag_code=far, qty=4)
    mine = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    ended = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[c_])["count_id"]
    late = _late(w, _now(w))
    steps = [("a late move", lambda: w.do("putaway", late, stock_id=st, to_location_id=c_, qty=1)),
             ("a scan", lambda: w.do("count_scan", w.boss_ctx, count_id=mine, location_id=a, item_id=w.y, qty=9)),
             ("a correction", lambda: w.do("count_scan", w.boss_ctx, count_id=mine, location_id=a, item_id=w.y, qty=8)),
             ("a scan of a tag", lambda: w.do("count_scan", w.boss_ctx, count_id=mine, location_id=a, tag_code=tag, qty=4)),
             ("the end of the place", lambda: w.do("finish_location", w.boss_ctx, count_id=mine, location_id=a)),
             ("the end of a round", lambda: w.do("close_count", w.boss_ctx, count_id=ended, reason="test"))]
    with w.db.begin() as c:
        rows = c.column(f"SELECT id FROM {S}.count_location WHERE count_id = %(c)s ORDER BY id", {"c": other})
        if table == "count_entry":
            rows = [i for x in rows for i in c.column(f"SELECT id FROM {S}.count_entry WHERE count_location_id = %(c)s", {"c": x})]
        elif table == "stock_check":
            rows = [insert(c, "stock_check", dict(warehouse_id=w.wh, location_id=b, item_id=w.y, reason="incomplete_count",
                                                  opened_by=w.boss, count_location_id=rows[0]))]
    done, failed = [], []

    def work():
        for name, step in steps:
            try:
                step()
            except Exception as e:  # noqa: BLE001
                failed.append((name, repr(e)))
            done.append(name)
    t = threading.Thread(target=work)
    with w.db.begin() as c:
        for i in rows:
            assert locked(c, table, "id = %(i)s", {"i": i})
        t.start()
        t.join(8)
        in_time = list(done)
    t.join(60)
    assert not failed
    assert in_time == [name for name, _ in steps], f"waits for {table}: {steps[len(in_time)][0]}"


@pytest.mark.parametrize("what", ["hold_rounds", "_open_check", "_ensure_entry"])
def test_each_lock_of_the_counts_takes_the_rows_of_its_place_only(world, what):
    """The same at each place in the code alone, with a table of few rows - SQL Server reads such a table whole."""
    w = world
    a, b = _loc(w, f"WL-{what[-5:].upper()}A"), _loc(w, f"WL-{what[-5:].upper()}B")
    for place in (a, b):
        w.received_stock("Y200", 10, to=place)
    count = {x: w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[x])["count_id"] for x in (a, b)}
    w.do("count_scan", w.boss_ctx, count_id=count[b], location_id=b, item_id=w.y, qty=10)
    with w.db.begin() as c:
        row = {x: c.scalar(f"SELECT id FROM {S}.count_location WHERE count_id = %(c)s", {"c": count[x]}) for x in (a, b)}
        check = insert(c, "stock_check", dict(warehouse_id=w.wh, location_id=b, item_id=w.y, reason="incomplete_count",
                                              opened_by=w.boss, count_location_id=row[b]))
        entry = c.scalar(f"SELECT id FROM {S}.count_entry WHERE count_location_id = %(c)s", {"c": row[b]})
    table, held, take = {
        "hold_rounds": ("count_location", row[b], lambda c: counting.hold_rounds(c, {(a, w.y)})),
        "_open_check": ("stock_check", check, lambda c: counting._open_check(c, w.boss_ctx, w.wh, a, w.y, row[a])),
        "_ensure_entry": ("count_entry", entry, lambda c: counting._ensure_entry(c, row[a], w.y)),
    }[what]
    failed = []

    def work():
        try:
            with w.db.begin() as c:
                take(c)
        except Exception as e:  # noqa: BLE001
            failed.append(repr(e))
    t = threading.Thread(target=work)
    with w.db.begin() as c:
        assert locked(c, table, "id = %(i)s", {"i": held})
        t.start()
        t.join(4)
        waits = t.is_alive()
    t.join(60)
    assert not failed and not waits, (what, failed)
