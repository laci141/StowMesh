"""Review v22: the ways a step ends without being written - settled by the office (A1), dropped before a late count comes (A2),
refused for a race (A17) - and what the office sees of them (A8, A19-A21, A30)."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import counting, domain, refusals
from stowmesh.admin import put_user
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.core import NOW, S, insert
from stowmesh.db import Conn, IntegrityError
from stowmesh.domain import Ctx, DomainError, Retry, run
from stowmesh.i18n import Msg

from tests.test_dropped_step import _drop, _tr
from tests.test_late_moves import _checks, _in_batch, _late, _now
from tests.test_late_refused import _count, _reason
from tests.test_putaway import _client
from tests.test_refused_steps import _ago, _row, closed  # noqa: F401
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import limited, two  # noqa: F401


def _refused_move(w, stock, to, qty):
    """The goods are carried to a place switched off just now: the server refuses the move."""
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": stock, "to_location_id": to, "qty": qty}
    w.do("update_location", w.boss_ctx, location_id=to, is_active=False)
    r = client.post("/v1/commands/putaway", headers=h, json=body)
    assert r.status_code in (404, 409), r.text
    w.do("update_location", w.boss_ctx, location_id=to, is_active=True)
    return client, h, body


def _settle(w, body, note="by hand"):
    with w.db.connect() as c:
        rid = c.scalar(f"SELECT id FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": uuid.UUID(body["step_id"])})
    w.do("settle_refused_step", w.boss_ctx, refused_step_id=rid, note=note)


def _drop_it(w, client, h, body, **more):
    r = client.post("/v1/commands/drop_refused_step", headers=h, json={
        "step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "dropped_step": body["step_id"],
        "dropped_command": "putaway", "dropped_time": body["client_time"], **more})
    assert r.status_code == 200, r.text
    return r.json()["status"]


def _places(w, name, qty=10):
    w.set("count_check", "0")
    a, b = _loc(w, f"E22-{name}A"), _loc(w, f"E22-{name}B")
    return a, b, w.received_stock("Y200", qty, to=a)["to_stock_id"]


# ------------------------------------------------------------------ A1: settled by the office

def test_a_shortage_counted_before_the_office_settles_the_step_waits(world):
    """3 of 10 lie on B, the count of A finds the right 7, the office books the move by hand and settles the step."""
    w = world
    a, b, st = _places(w, "S")
    _, _, body = _refused_move(w, st, b, 3)
    _count(w, a, w.y, 7)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)
    run(w.db, Ctx(user_id=w.boss), "putaway", stock_id=st, to_location_id=b, qty=3)
    _settle(w, body)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)
    _count(w, a, w.y, 7)                                                         # asked once: the new count holds
    _settle(w, body)
    assert (_checks(w, a, w.y), w.stock(a, w.y)[0]) == (0, 7)


def test_a_step_settled_while_its_place_is_being_counted(world):
    w = world
    a, b, st = _places(w, "O")
    _, _, body = _refused_move(w, st, b, 3)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[b], scope="item", item_id=w.y)["count_id"]
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=b, item_id=w.y, qty=3)
    _settle(w, body)
    run(w.db, Ctx(user_id=w.boss), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert w.do("finish_location", w.boss_ctx, count_id=cid, location_id=b)["status"] == "incomplete"
    assert w.stock(b, w.y)[0] == 3


def test_a_drop_that_comes_after_the_office_settled_the_step(world):
    """Counted while the goods were in the hands of the worker, who puts them back: the drop asks once."""
    w = world
    a, b, st = _places(w, "D")
    client, h, body = _refused_move(w, st, b, 3)
    _settle(w, body, "the goods come back")
    _count(w, a, w.y, 7)
    assert _drop_it(w, client, h, body) == "settled"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)
    _count(w, a, w.y, 10)
    assert _drop_it(w, client, h, body) == "settled" and _checks(w, a, w.y) == 0


def test_a_count_after_the_settling_holds_when_the_step_is_only_cleared(world):
    """Capability review 420: the worker was only told that the office settled the step, so no goods go back."""
    w = world
    a, b, st = _places(w, "C")
    client, h, body = _refused_move(w, st, b, 3)
    _settle(w, body)
    _count(w, a, w.y, 7)
    for _ in range(2):
        assert _drop_it(w, client, h, body, told_settled=True) == "settled"
        assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)


def test_a_late_count_after_the_settling_holds_when_the_step_is_only_cleared(world, monkeypatch):
    """The same with a count that waited in the queue of a colleague until the step was cleared."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b, st = _places(w, "CLEARED")
    with w.db.begin() as c:
        dev = insert(c, "device", dict(code="RF-L22CLEARED", kind="scanner"))
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    client, h, body = _refused_move(w, st, b, 3)
    _settle(w, body)
    counted = _now(w)
    assert _drop_it(w, client, h, body, told_settled=True) == "settled"
    late = Ctx(user_id=w.boss, device_id=dev, client_step_id=uuid.uuid4(), client_time=counted)
    assert not run(w.db, late, "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=10)["needs_recount"]


# ------------------------------------------------------------------ A2: a count from the queue after the end of a step

@pytest.mark.parametrize("end", ["refused", "dropped", "settled"])
def test_a_late_count_after_a_step_of_a_colleague_that_was_not_written(world, monkeypatch, end):
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b, st = _places(w, f"L{end[0].upper()}")
    with w.db.begin() as c:
        dev = insert(c, "device", dict(code=f"RF-L22{end[0]}", kind="scanner"))
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    if end == "refused":
        moved = _now(w)
        counted = _now(w)
        with pytest.raises(DomainError):
            run(w.db, _late(w, moved), "putaway", stock_id=st, to_location_id=b, qty=99)
        refusals.keep(w.db, _late(w, moved), "putaway", {"stock_id": st, "to_location_id": b, "qty": 3}, "x", Msg("x"), w.wh)
    else:
        client, h, body = _refused_move(w, st, b, 3)
        counted = _now(w)
        _drop_it(w, client, h, body) if end == "dropped" else _settle(w, body)

    def ctx(t):
        return Ctx(user_id=w.boss, device_id=dev, client_step_id=uuid.uuid4(), client_time=t)
    assert run(w.db, ctx(counted), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)["needs_recount"]
    later = run(w.db, ctx(_now(w)), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=10, mode="recount")
    assert not later["needs_recount"]                                # scanned after it: the counter saw how it ended


@pytest.mark.parametrize("dropped_first", [False, True])
def test_a_late_count_and_an_own_step_dropped_meanwhile(world, monkeypatch, dropped_first):
    """The worker counts B with the 3 pieces of a refused move of theirs, then drops the move and takes them back. The scanner
    tells the drop first (in the place of the move), the count comes after it. Dropped before the count, it is right."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b, st = _places(w, f"O{int(dropped_first)}")
    w.received_stock("Y200", 5, to=b)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[b])["count_id"]
    move, times = _late(w, _now(w)), [_now(w), _now(w)]
    with pytest.raises(DomainError):
        run(w.db, move, "putaway", stock_id=st, to_location_id=b, qty=99)
    refusals.keep(w.db, move, "putaway", {"stock_id": st, "to_location_id": b, "qty": 3}, "x", Msg("x"), w.wh)
    dropped, counted = times if dropped_first else times[::-1]
    assert run(w.db, _late(w, dropped), "drop_refused_step", dropped_step=str(move.client_step_id), dropped_command="putaway",
               dropped_time=move.client_time, dropped_args={"stock_id": st, "to_location_id": b, "qty": "3"})["status"] == "dropped"
    r = run(w.db, _late(w, counted), "count_scan", count_id=cid, location_id=b, item_id=w.y, qty=5 if dropped_first else 8)
    assert r["needs_recount"] is not dropped_first


# ------------------------------------------------------------------ a step of 100 lines: every place counts, also the last one

def _long_issue(w, name, last):
    """An issue of 100 lines the server refuses; the place A is on its last line, or on the first one."""
    w.set("count_check", "0")
    a, b = _loc(w, f"E22-{name}A"), _loc(w, f"E22-{name}B")
    w.received_stock("Y200", 3, to=a)
    other, mine = [{"location_id": b, "item_id": w.x, "qty": "1.125"}] * 99, [{"location_id": a, "item_id": w.y, "qty": "9"}]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "warehouse_id": w.wh, "reason": _reason(w),
            "issue_lines": other + mine if last else mine + other}

    def send():
        with w.db.begin() as c:
            insert(c, "user_role", dict(user_id=w.worker, role="supervisor"), returning=False)
        r = client.post("/v1/commands/issue_stock", headers=h, json=body)
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role = 'supervisor'", {"u": w.worker})
        assert r.json()["error"] == "insufficient_stock", r.text
    return a, client, h, body, send


@pytest.mark.parametrize("last", [False, True])
def test_a_long_step_settled_after_a_count(world, last):
    from stowmesh.web.refused import places_of
    w = world
    a, _, _, body, send = _long_issue(w, f"M{int(last)}", last)
    send()
    with w.db.begin() as c:                                          # as one that came from the queue: the office is warned
        c.execute(f"UPDATE {S}.refused_step SET late = %(y)s WHERE client_step_id = %(s)s", {"y": True, "s": uuid.UUID(body["step_id"])})
    _count(w, a, w.y, 0)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)
    with w.db.connect() as c:
        warned = a in places_of(c, {"warehouses": None}, w.wh)
    _settle(w, body)
    assert (warned, _checks(w, a, w.y), _in_batch(w, a)) == (True, 1, 0)


def test_a_step_refused_before_the_upgrade_has_its_lines_among_the_arguments(world):
    w = world
    a, _, _, body, send = _long_issue(w, "Q", False)
    send()
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.refused_step SET args = %(a)s, step_lines = NULL WHERE client_step_id = %(s)s",
                  {"a": json.dumps({"warehouse_id": w.wh, "issue_lines": body["issue_lines"][:2]}), "s": uuid.UUID(body["step_id"])})
    _count(w, a, w.y, 0)
    _settle(w, body)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


@pytest.mark.parametrize("end", ["refused", "dropped"])
@pytest.mark.parametrize("last", [False, True])
def test_a_late_count_after_a_long_step_of_a_colleague(world, monkeypatch, last, end):
    """dropped = the server never got the step, it knows its lines only from the drop."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, client, h, body, send = _long_issue(w, f"N{end[0].upper()}{int(last)}", last)
    with w.db.begin() as c:
        dev = insert(c, "device", dict(code=f"RF-N22{end[0]}{int(last)}", kind="scanner"))
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    counted = _now(w)
    if end == "refused":
        send()
    else:
        r = client.post("/v1/commands/drop_refused_step", headers=h, json={
            "step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "dropped_step": body["step_id"],
            "dropped_command": "issue_stock", "dropped_time": body["client_time"],
            "dropped_args": {"warehouse_id": w.wh, "issue_lines": body["issue_lines"]}})
        assert (r.status_code, r.json().get("status")) == (200, "dropped"), r.text
    late = Ctx(user_id=w.boss, device_id=dev, client_step_id=uuid.uuid4(), client_time=counted)
    assert run(w.db, late, "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=0)["needs_recount"]


# ------------------------------------------------------------------ A17: refused for a race

@pytest.mark.parametrize("why", ["concurrent_change", "duplicate"])
def test_a_step_refused_for_a_race_asks_for_a_count(world, monkeypatch, why):
    w = world
    a, b, st = _places(w, f"R{why[0].upper()}")
    step = _late(w, _now(w))
    _count(w, a, w.y, 7)

    def fail(*_a, **_k):
        raise IntegrityError("dup") if why == "duplicate" else Retry()
    monkeypatch.setitem(domain.COMMANDS, "putaway", fail)
    monkeypatch.setattr(domain, "is_unique_violation", lambda e: True)
    monkeypatch.setattr(domain, "step_fingerprints", lambda *a: ("f" * 64, ()))
    with pytest.raises(DomainError) as e:
        run(w.db, step, "putaway", stock_id=st, to_location_id=b, qty=3)
    assert e.value.code == why and (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_late_step_takes_the_round_of_its_place_before_the_stock(world, monkeypatch):
    """A31: finishing a place takes the round first and the stock then; a late step in the other order met it in a deadlock."""
    w = world
    a, b, st = _places(w, "K")
    w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])
    seen, plain = [], Conn._run

    def spy(self, sql, params, fetch):
        if any(x in sql for x in ("UPDLOCK", "FOR UPDATE", "FOR NO KEY UPDATE")):
            seen.extend(t for t in ("count_location", "stock") if f"FROM {S}.{t} " in sql + " ")
        return plain(self, sql, params, fetch)
    monkeypatch.setattr(Conn, "_run", spy)
    run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=uuid.uuid4(),
                  client_time=datetime.now(timezone.utc) - timedelta(minutes=10)), "putaway", stock_id=st, to_location_id=b, qty=3)
    assert "stock" in seen and seen.index("count_location") < seen.index("stock"), seen


# ------------------------------------------------------------------ what the office sees

def test_a_step_dropped_soon_after_the_scan_is_seen_by_the_office(closed):
    """A8: refused with the network, or dropped within a minute - the goods may have stayed elsewhere all the same."""
    w = closed
    online, soon = str(uuid.uuid4()), str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=online, client_time=_ago(seconds=2), inbound_line_id=w.line_a, qty=3, location_id=w.dock)
    assert r.status_code == 409 and _tr(w, online) is None
    assert _drop(w, w.anna, online, dropped_time=_ago(seconds=3)).json()["status"] == "dropped"
    assert _drop(w, w.anna, soon, command="issue_stock", dropped_time=_ago(seconds=5),
                 dropped_args={"warehouse_id": w.wh}).json()["status"] == "dropped"
    assert _tr(w, online) is not None and _tr(w, soon) is not None


def test_the_differences_open_with_a_step_whose_data_do_not_fit(closed):
    """A19: a text instead of the number of a row; a number written as text still names its place."""
    w = closed
    st = w.received_stock("X100", 2, to=w.a2)["to_stock_id"]
    for to, stock in ((str(w.a1), st), (w.a1, "x"), ([1], {"a": 1})):
        r = w.api.cmd("putaway", w.anna, step_id=str(uuid.uuid4()), client_time=_ago(hours=1), stock_id=stock, to_location_id=to, qty="zle")
        assert r.status_code == 422, r.text
    assert w.ac_anna.get(f"/web/differences?warehouse={w.wh}").status_code == 200
    assert w.ac_anna.get("/web/refused").status_code == 200
    with w.db.connect() as c:
        assert {x for x, _ in counting.goods_of(c, {"stock_id": st, "to_location_id": str(w.a1), "item_id": "x", "loan_id": [1],
                                                    "tag_code": 5, "issue_lines": "abc", "receipt_lines": [3]})} == {w.a1, w.a2}


def test_the_places_of_all_waiting_steps_are_marked(world):
    """A30: the page lists 500 steps, the warning at the differences needs every one."""
    from stowmesh.web.refused import ROWS_MAX, places_of
    w = world
    old = _loc(w, "E22-OLD")
    with w.db.begin() as c:
        for n in range(ROWS_MAX + 2):
            insert(c, "refused_step", dict(device_id=w.device, client_step_id=uuid.uuid4(), user_id=w.worker, client_time=None,
                                           command="putaway", args=json.dumps({"location_id": w.a1 if n else old, "item_id": w.y}),
                                           code="x", message="{}", warehouse_id=w.wh, late=True), returning=False)
    try:
        with w.db.connect() as c:
            assert set(places_of(c, {"warehouses": None}, w.wh)) >= {old, w.a1}
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.refused_step WHERE code = 'x' AND client_time IS NULL")


def test_a_lender_may_drop_a_loan_and_a_step_without_a_place_has_a_warehouse(limited):
    """A20, A21."""
    w = limited
    with w.db.begin() as c:
        put_user(c, login="vydajna", name="Výdajňa", roles=["lender"], warehouse_ids=[w.wh])
        parcel_wh = c.scalar(f"SELECT MIN(id) FROM {S}.warehouse WHERE id <> %(w)s", {"w": w.wh})
    set_pin(w.db, "vydajna", "112358")
    register_device(w.db, "RF-L22", "scanner")
    tok = w.api.login(issue_token(w.db, "RF-L22"), "vydajna", "112358")
    step = str(uuid.uuid4())
    r = _drop(w, tok, step, command="lend", dropped_time=_ago(minutes=5), dropped_args={"location_id": w.a1, "item_id": w.x, "qty": "1"})
    assert r.status_code == 200 and _row(w, step).warehouse_id == w.wh, r.text
    step = str(uuid.uuid4())                                         # a piece sorted into a parcel names no place
    _drop(w, w.anna, step, command="sort_item", dropped_time=_ago(hours=1), dropped_args={"parcel_id": 10 ** 9, "item_id": w.x})
    assert _row(w, step).warehouse_id == w.wh != parcel_wh


def test_an_email_about_a_dropped_step_without_a_time(world):
    from stowmesh import alerts
    w = world
    step = uuid.uuid4()
    run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=uuid.uuid4()), "drop_refused_step", dropped_step=str(step),
        dropped_command="putaway", dropped_args={"location_id": w.a1})
    with w.db.connect() as c:
        assert any("putaway [no_answer]" in text for _, _, text in alerts.due(c, w.wh, datetime.now(timezone.utc), ("refused",)))
