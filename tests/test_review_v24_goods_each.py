"""Review v24: goods_of_each gives for every step what goods_of of fd050e0 (one step at a time) gave - random arguments, also
odd ones, codes typed otherwise and more steps than fit into one statement."""
import random
import time

from stowmesh import counting
from stowmesh.core import S, normalize_code
from stowmesh.counting import row_id

from tests.test_review_v4e import _loc


def _before(c, kw):
    """goods_of of fd050e0."""
    kw = {k: row_id(v) if k.endswith("_id") else v for k, v in kw.items()}
    places, items = {kw.get("location_id"), kw.get("to_location_id")}, {kw.get("item_id")}
    if kw.get("stock_id"):
        for r in c.all(f"SELECT location_id, item_id FROM {S}.stock WHERE id = %(i)s", {"i": kw["stock_id"]}):
            places.add(r.location_id)
            items.add(r.item_id)
    if kw.get("task_id"):
        for r in c.all(f"SELECT s.location_id, a.item_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                       "WHERE a.task_id = %(i)s", {"i": kw["task_id"]}):
            places.add(r.location_id)
            items.add(r.item_id)
    if kw.get("tag_code") and isinstance(kw["tag_code"], str):
        for r in c.all(f"SELECT id, parent_id, tag_item_id FROM {S}.location WHERE code = %(t)s AND kind = 'tag'",
                       {"t": normalize_code(kw["tag_code"])}):
            places |= {r.id, r.parent_id}
            items.add(r.tag_item_id)
    if kw.get("inbound_line_id"):
        items |= set(c.column(f"SELECT item_id FROM {S}.inbound_line WHERE id = %(i)s", {"i": kw["inbound_line_id"]}))
    if kw.get("loan_id"):
        items |= set(c.column(f"SELECT item_id FROM {S}.loan WHERE id = %(i)s", {"i": kw["loan_id"]}))
    out = {(p, i) for p in places for i in items if p and i}
    for lines in (kw.get("issue_lines"), kw.get("receipt_lines")):
        for line in lines if isinstance(lines, (list, tuple)) else ():
            if isinstance(line, dict):
                out |= _before(c, line)
    return out


def test_the_goods_are_the_same_as_one_by_one(world):
    w, luck = world, random.Random(24)
    places = [_loc(w, f"GE-{n}") for n in range(4)]
    tags = w.tags(3)
    stocks = [w.received_stock("Y200", 5, to=places[n], tag_code=t)["to_stock_id"] for n, t in enumerate(tags)]
    stocks.append(w.received_stock("X100", 5, to=places[3])["to_stock_id"])
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="GE1", erp_doc_no="GE1",
             lines=[["1", "X100", "3"], ["2", "Y200", "7"]])["order_id"]
    w.do("allocate", ctx=w.boss_ctx, order_id=o)
    w.do("release", ctx=w.boss_ctx, order_id=o)
    with w.db.connect() as c:
        tasks = c.column(f"SELECT id FROM {S}.task ORDER BY id")
        lines = c.column(f"SELECT id FROM {S}.inbound_line ORDER BY id")
    odd = [None, 0, -1, True, 1.0, "x", "", " 7", 2 ** 63 - 1, 2 ** 70, 2 ** 31, [1], {"a": 1}, "9999999999"]

    def args(depth=0):
        kw = {}
        for k, good in (("location_id", places), ("to_location_id", places), ("item_id", [w.x, w.y]), ("stock_id", stocks),
                        ("task_id", tasks), ("inbound_line_id", lines), ("loan_id", [1, 2])):
            if luck.random() < 0.3:
                v = luck.choice(odd if luck.random() < 0.2 else good)
                kw[k] = str(v) if luck.random() < 0.2 and type(v) is int else v
        if luck.random() < 0.3:
            t = luck.choice(tags)
            kw["tag_code"] = luck.choice([t, t.lower(), f" {t} ", t + "\u0301", "\u010c" + t, "", 5, None, "A'; --", t[:-1]])
        for k in ("issue_lines", "receipt_lines"):
            if depth < 2 and luck.random() < 0.15:
                kw[k] = luck.choice([[args(depth + 1) for _ in range(3)], "x", 5, None, [1, "a", args(depth + 1)]])
        return kw
    steps = [args() for _ in range(1500)] + [{"stock_id": 10 ** 6 + n, "tag_code": f"NO{n}"} for n in range(2500)] + [args()]
    with w.db.connect() as c:
        t = time.time()
        got = counting.goods_of_each(c, steps)
        took = time.time() - t
        for kw, x in zip(steps[:1500] + steps[-1:], got[:1500] + got[-1:]):
            assert x == _before(c, kw), kw
    assert not any(got[1500:-1]) and sum(map(bool, got)) > 300
    print(f"#goods {w.dialect} {len(steps)} steps {took:.2f} s")
