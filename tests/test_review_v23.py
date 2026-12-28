"""Review v23: a step waits only for the rows it needs (A3), a late count after many refused steps (A4), the goods of a step
with lines on the page Not through (A8) and arguments of an odd type there (A17)."""
import json
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import counting
from stowmesh.core import S, Ctx, insert, locked, locked_each, set_status
from stowmesh.db import Conn
from stowmesh.domain import _allowed

from tests.test_late_moves import _late, _now
from tests.test_refused_steps import _ago, _row
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import _web, two  # noqa: F401


# ------------------------------------------------------------------ A3: waiting for a row of another place

def _blocked(work, hold, w, table, row_id):
    """Does the work wait while another step holds the row?"""
    done = []
    t = threading.Thread(target=lambda: done.append(work()))
    with w.db.begin() as c:
        assert locked(c, table, "id = %(i)s", {"i": row_id})
        t.start()
        t.join(hold)
        waited = not done
    t.join(60)
    assert done
    return waited


def test_a_late_move_does_not_wait_for_the_count_of_another_place(world):
    w = world
    a, b, counted = _loc(w, "W23-1"), _loc(w, "W23-2"), _loc(w, "W23-3")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[counted])
    with w.db.connect() as c:
        held = c.scalar(f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s", {"l": counted})
    ctx = _late(w, _now(w))
    assert not _blocked(lambda: w.do("putaway", ctx, stock_id=st, to_location_id=b, qty=1), 8, w, "count_location", held)


@pytest.mark.parametrize("table", ["count_location", "stock_check", "count_entry"])
def test_only_the_row_that_is_needed_is_waited_for(world, table):
    """A table with few rows is read whole; the row of the other place is held by a step still at work."""
    w = world
    mine, other = (_loc(w, f"W23-{table[-5:].upper()}{n}") for n in "AB")
    ids = {}
    for loc in (mine, other):
        cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[loc])["count_id"]
        w.do("count_scan", w.boss_ctx, count_id=cid, location_id=loc, item_id=w.y, qty=0)
        with w.db.begin() as c:
            cl = c.scalar(f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s", {"l": loc})
            ids[loc] = {"count_location": cl,
                        "count_entry": c.scalar(f"SELECT id FROM {S}.count_entry WHERE count_location_id = %(c)s", {"c": cl}),
                        "stock_check": insert(c, "stock_check", dict(warehouse_id=w.wh, location_id=loc, item_id=w.y,
                                                                     reason="incomplete_count", opened_by=w.boss,
                                                                     count_location_id=cl))}[table]
    where, p = ("count_location_id = %(c)s AND item_id = %(i)s", {"i": w.y}) if table == "count_entry" else \
        ("location_id = %(l)s AND status IN ('open', 'pending', 'counting')", {"l": mine})
    if table == "count_entry":
        with w.db.connect() as c:
            p["c"] = c.scalar(f"SELECT count_location_id FROM {S}.count_entry WHERE id = %(i)s", {"i": ids[mine]})

    def work():
        with w.db.begin() as c:
            return [r.id for r in locked_each(c, table, where, p)]
    assert work() == [ids[mine]]
    assert not _blocked(work, 5, w, table, ids[other])
    assert _blocked(work, 1, w, table, ids[mine])                    # its own row it does wait for


def test_a_row_that_stopped_matching_while_waited_for_is_not_returned(world):
    w = world
    loc = _loc(w, "W23-GONE")
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[loc])["count_id"]
    where, p, got = "location_id = %(l)s AND status IN ('pending', 'counting')", {"l": loc}, []

    def work():
        with w.db.begin() as c:
            got.append(locked_each(c, "count_location", where, p))
    t = threading.Thread(target=work)
    with w.db.begin() as c:
        row = locked(c, "count_location", "count_id = %(c)s", {"c": cid})[0]
        t.start()
        t.join(1)
        c.allowed = _allowed(w.db, c)
        set_status(c, w.boss_ctx, "count_location", row.id, "pending", "cancelled", "test")
    t.join(60)
    assert got == [[]]


# ------------------------------------------------------------------ A4: many refused steps since the scan

def _cost(w, monkeypatch, place, steps):
    """Statements of one late count of the place after the steps were refused."""
    now = datetime.now(timezone.utc)
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.refused_step")
        for args in steps:
            insert(c, "refused_step", dict(device_id=w.device, client_step_id=uuid.uuid4(), user_id=w.worker,
                                           client_time=now - timedelta(hours=2), command="putaway", args=json.dumps(args),
                                           code="insufficient_stock", message="{}", late=True), returning=False)
    ctx = Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4(), client_time=now - timedelta(hours=1))
    seen, run = [], Conn._run
    with w.db.connect() as c, monkeypatch.context() as m:
        m.setattr(Conn, "_run", lambda self, sql, *x: (seen.append(sql), run(self, sql, *x))[1])
        moved = counting._moved_since_scan(c, ctx, place, w.y)
    return moved, len(seen)


def test_a_late_count_costs_the_same_after_many_refused_steps(world, monkeypatch):
    w = world
    place, a, b = _loc(w, "W23-C1"), _loc(w, "W23-C2"), _loc(w, "W23-C3")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    away = [{"stock_id": st, "to_location_id": b, "qty": 1}, {"location_id": b, "item_id": w.y, "tag_code": "TG-NONE", "qty": 1}]
    moved, few = _cost(w, monkeypatch, place, away)
    assert not moved
    assert _cost(w, monkeypatch, place, away * 150) == (False, few)
    moved, n = _cost(w, monkeypatch, place, away * 150 + [{"stock_id": st, "to_location_id": place, "qty": 1}] * 50)
    assert moved and n <= few + 3                                    # those of this place ask for the warehouses of their person


def test_the_goods_of_many_steps_are_those_of_each(world):
    w = world
    a, b = _loc(w, "W23-G1"), _loc(w, "W23-G2")
    st = w.received_stock("Y200", 5, to=a)["to_stock_id"]
    steps = [{"stock_id": st, "to_location_id": b}, {}, {"stock_id": True, "tag_code": 7, "loan_id": [1]},
             {"issue_lines": [{"location_id": a, "item_id": w.x}, "x", {"stock_id": str(st)}], "location_id": b},
             {"stock_id": st}]
    want = [{(a, w.y), (b, w.y)}, set(), set(), {(a, w.x), (a, w.y)}, {(a, w.y)}]
    with w.db.connect() as c:
        assert counting.goods_of_each(c, steps) == want == [counting.goods_of(c, x) for x in steps]
        assert counting.goods_of_each(c, []) == []


# ------------------------------------------------------------------ A8, A17: the page Not through

@pytest.fixture(scope="module")
def page(two):  # noqa: F811
    web = _web(two)
    two.ac_anna, two.ac_boris = web.client(), web.client()
    assert web.login(two.ac_anna, "anna", "314159").status_code == 303
    assert web.login(two.ac_boris, "boris", "271828").status_code == 303
    return two


def _refused(w, command, **kw):
    step = str(uuid.uuid4())
    r = w.api.cmd(command, w.anna, step_id=step, client_time=_ago(minutes=20), **kw)
    assert r.status_code >= 400, r.text
    return _row(w, step)


def _words(client, row):
    html = client.get("/web/refused").text
    tr = re.search(rf'<tr id="refused-{row.id}".*?</tr>', html, re.S)
    return None if tr is None else re.sub(r"<[^>]+>", " ", tr.group(0)).split()


@pytest.mark.parametrize("command, lines, args, name", [
    ("issue_stock", "issue_lines", {"reason": "NONE"}, "Výdaj bez dokladu"),
    ("receive_free", "receipt_lines", {}, "Príjem bez dokladu")])
def test_the_office_sees_the_goods_of_a_step_with_lines(page, command, lines, args, name):
    w = page
    row = _refused(w, command, warehouse_id=w.wh, **args, **{lines: [
        {"location_id": w.a1, "item_id": w.x, "qty": "7"}, {"location_id": w.a2, "item_id": w.y, "qty": "3"}]})
    words = _words(w.ac_anna, row)
    assert {"X-100", "A-01", "7", "Y-200", "A-02", "3"} <= set(words), words
    assert name in " ".join(words)
    assert _words(w.ac_boris, row) is None                           # another warehouse


@pytest.mark.parametrize("odd", [2 ** 70, -1, "abc", 1.5, [1], {"a": 1}, True])
def test_odd_arguments_do_not_break_the_page(page, odd):
    w = page
    for command, key in (("putaway", "stock_id"), ("putaway", "to_location_id"), ("pick", "task_id"),
                         ("receive", "inbound_line_id"), ("putaway", "qty")):
        _refused(w, command, **{"qty": "1", key: odd, "item_id": odd})
    _refused(w, "receive_free", warehouse_id=w.wh, receipt_lines=[{"location_id": odd, "item_id": odd, "qty": odd}])
    for path in ("/web/refused", "/web/refused?view=all", "/web/counts"):
        assert w.ac_anna.get(path).status_code == 200, (odd, path)
