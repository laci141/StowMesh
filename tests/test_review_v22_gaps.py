"""Review v22 C2: fixes of review v21 no test noticed when they were taken away - each of these fails without its fix."""
import re
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest

from stowmesh.admin import put_user
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.core import S
from stowmesh.domain import DomainError, run

from tests.test_dropped_step import _drop, _tr
from tests.test_late_moves import _checks, _count_tag, _in_batch, _late, _now
from tests.test_late_refused import _boss_late, _count, _one_count, _reason, _refused  # noqa: F401
from tests.test_refused_steps import _ago, _late_receive, _row, closed  # noqa: F401
from tests.test_review_v4e import _loc, _tag_id
from tests.test_step_identity import _commands, _ctx, _line
from tests.test_user_warehouse import _web, get, limited, two  # noqa: F401


# ------------------------------------------------------------------ late steps and counts

def test_both_items_of_a_refused_issue_from_one_place_are_asked_for(world):
    w = world
    a = _loc(w, "G22-03")
    w.received_stock("Y200", 3, to=a)
    w.received_stock("X100", 3, to=a)
    step = _boss_late(w)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    for item in (w.x, w.y):
        w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=item, qty=1, mode="set")
    w.do("finish_location", w.boss_ctx, count_id=cid, location_id=a)
    _refused(w, step, "issue_stock", warehouse_id=w.wh, reason=_reason(w), issue_lines=[
        {"location_id": a, "item_id": w.y, "qty": 2}, {"location_id": a, "item_id": w.x, "qty": 2}])
    assert (_checks(w, a, w.x), _checks(w, a, w.y), _in_batch(w, a)) == (1, 1, 0)


def test_the_check_opened_while_another_round_runs_stays(world):
    """The shortage is with the ERP. A new round of the place has begun (without the item) when the late step takes the rest:
    the round did not count the item, so its check waits for another one."""
    w = world
    a, b = _loc(w, "G22-06"), _loc(w, "G22-07")
    st = w.received_stock("Y200", 6, to=a)["to_stock_id"]
    w.received_stock("X100", 2, to=a)
    step = _late(w, _now(w))
    _count(w, a, w.y, 0)
    batch = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.x, qty=2, mode="set")
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=3) == "insufficient_stock"
    assert _checks(w, a, w.y) == 1
    w.do("finish_location", w.boss_ctx, count_id=cid, location_id=a)
    assert _checks(w, a, w.y) == 1


def test_a_refused_receipt_of_goods_counted_on_the_place(closed):
    """Received an hour ago without the network, counted meanwhile (3 more than booked), the receipt is closed: refused."""
    w = closed
    w.set("count_check", "0")
    booked = int(w.stock(w.dock, w.x)[0])
    _count(w, w.dock, w.x, booked + 3)
    step, r = _late_receive(w)
    assert r.status_code == 409, r.text
    assert (_checks(w, w.dock, w.x), _in_batch(w, w.dock)) == (1, 0)


def test_the_same_drop_sent_again_after_a_lost_answer(closed):
    w = closed
    step, _ = _late_receive(w)
    drop = str(uuid.uuid4())
    for _ in range(2):
        r = w.api.cmd("drop_refused_step", w.anna, step_id=drop, dropped_step=step, dropped_command="receive")
        assert (r.status_code, r.json().get("status")) == (200, "dropped"), r.text


def test_a_tag_scanned_where_it_lies_is_compared_with_the_count(world):
    """Nobody found the tag, because it was just being put there: the step moves nothing, but the count missed it."""
    w = world
    a, tag = _loc(w, "G22-10"), w.tags(1)[0]
    w.received_stock("Y200", 8, to=a, tag_code=tag)
    step = _late(w, _now(w))
    _count_tag(w, a, tag, 0)
    assert run(w.db, step, "tag_move", tag_code=tag, to_location_id=a)["moved"] is False
    assert (_checks(w, a, w.y), _in_batch(w, _tag_id(w, tag))) == (1, 0)


def test_a_tag_counted_to_zero_is_asked_for_by_the_next_round(world):
    """A late step took goods of the tag before it was counted as empty; the difference is with the ERP already."""
    w = world
    a, b, tag = _loc(w, "G22-11"), _loc(w, "G22-12"), w.tags(1)[0]
    st = w.received_stock("Y200", 8, to=a, tag_code=tag)["to_stock_id"]
    w.received_stock("X100", 2, to=a)
    step = _late(w, _now(w))
    _count_tag(w, a, tag, 0)
    batch = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=3) == "insufficient_stock"
    assert _checks(w, a, w.y) == 1
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.x, qty=2, mode="set")
    r = w.do("finish_location", w.boss_ctx, count_id=cid, location_id=a)
    assert (r["status"], _checks(w, a, w.y)) == ("incomplete", 1)


# ------------------------------------------------------------------ what is the same step

def _waits_for_a_replan(w, device):
    """A pick of goods that expired since: the order is planned again first. (the step, its arguments now)"""
    from tests.test_fefo import _allocs, _item, _order, _receive, _today
    today = _today(w)
    code, _ = _item(w)
    first, _ = _receive(w, code, [(4, today + timedelta(days=3), w.a1), (4, today + timedelta(days=20), w.a2)])
    oid = _order(w, code, 2)
    w.do("allocate", order_id=oid)
    a, = _allocs(w, oid)
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc=f"{920000000000000000 + oid:018d}")["parcel_id"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id = %(l)s", {"d": today - timedelta(days=1), "l": first})
    ctx = _ctx(w, w.worker, device, uuid.uuid4())
    r = run(w.db, ctx, "pick", qty=2, task_id=w.task(a.id), parcel_id=parcel, location_id=w.a1)
    assert r["status"] == "pending_replan"
    for rid in r["replan_ids"]:
        w.do("process_replan", request_id=rid)
    a, = _allocs(w, oid)
    return ctx, dict(task_id=w.task(a.id), parcel_id=parcel, location_id=w.a2)


def test_a_corrected_step_with_a_lost_answer_is_not_a_conflict(world):
    w, dev = world, register_device(world.db, "G22-R1", "scanner")
    ctx, args = _waits_for_a_replan(w, dev)
    first = run(w.db, ctx, "pick", qty=1, **args)
    assert not first.get("replayed") and first.get("status") != "pending_replan"
    again = run(w.db, ctx, "pick", qty=1, **args)
    assert again["replayed"] is True and [bool(x.final) for x in _commands(w, str(ctx.client_step_id))] == [True]


def test_a_step_waiting_for_a_replan_dropped_from_another_device_is_never_written(world):
    w = world
    devs = [register_device(w.db, x, "scanner") for x in ("G22-R2", "G22-R3")]
    first, args = _waits_for_a_replan(w, devs[0])
    second = _ctx(w, w.worker, devs[1], uuid.uuid4())
    r = run(w.db, second, "drop_refused_step", dropped_step=first.client_step_id, dropped_command="pick")
    assert r["status"] == "dropped"
    for ctx in (first, replace(second, client_step_id=first.client_step_id)):
        with pytest.raises(DomainError) as e:
            run(w.db, ctx, "pick", qty=1, **args)
        assert e.value.code == "step_dropped"


# ------------------------------------------------------------------ the office

def test_a_drop_naming_only_a_tag_or_a_receipt_line_has_its_warehouse(closed):
    """The person works in every warehouse, so only the step says which one it was."""
    w = closed
    tag, a = w.tags(1)[0], _loc(w, "G22-20")
    w.received_stock("X100", 2, to=a, tag_code=tag)
    for args, wh in (({"tag_code": tag}, w.wh), ({"inbound_line_id": w.line_b, "qty": "1"}, w.wh2)):
        step = str(uuid.uuid4())
        assert _drop(w, w.boss, step, dropped_time=_ago(hours=1), dropped_args=args).json()["status"] == "dropped"
        assert _row(w, step).warehouse_id == wh, args


def test_only_what_was_written_after_the_scan_is_shown_as_later(closed):
    w = closed
    line, step = _line(w, "G22-L"), str(uuid.uuid4())
    assert w.api.cmd("receive", w.anna, inbound_line_id=line, qty=2, location_id=w.dock).status_code == 200
    scanned = _now(w).isoformat()
    _drop(w, w.anna, step, dropped_time=scanned, dropped_args={"inbound_line_id": line, "qty": "4", "location_id": w.dock})
    assert "Neskôr zapísané" not in _tr(w, step)
    assert w.api.cmd("receive", w.anna, inbound_line_id=line, qty=3, location_id=w.dock).status_code == 200
    assert re.findall(r">(\d+) · Anna z A · ", _tr(w, step)) == ["3"]


def test_an_administrator_of_both_warehouses_disconnects_a_scanner_of_either(limited):
    w = limited
    with w.db.begin() as c:
        put_user(c, login="oba", name="Správca oboch", roles=["admin"], warehouse_ids=[w.wh, w.wh2])
    set_pin(w.db, "oba", "223344")
    register_device(w.db, "G22-BOTH", "scanner")
    boris = w.api.login(issue_token(w.db, "G22-BOTH"), "boris", "271828")
    ac = _web(w).client()
    assert _web(w).login(ac, "oba", "223344").status_code == 303
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', ac.get("/web/devices").text)
    r = ac.post("/web/devices", data={"csrf": ac.cookies.get("sm_csrf"), "action": "revoke", "code": "G22-BOTH", "newest": "0",
                                      "server": "https://wms.example.invalid", "step": step.group(1) if step else str(uuid.uuid4())})
    assert r.status_code == 303, r.text
    assert get(w, boris, "/v1/auth/me").status_code == 401
