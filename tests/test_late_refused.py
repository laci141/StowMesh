"""Late steps and counts, the rest of Z101 (review v21): a late step the server refuses, two people on one scanner, goods not
on a receipt, tags, a count at the same moment, and checks of a place whose goods left."""
import threading
import uuid

import pytest

from stowmesh import counting, outbound
from stowmesh.admin import _set_warehouses
from stowmesh.core import insert
from stowmesh.domain import Ctx, DomainError, run

from tests.test_e4 import _order
from tests.test_late_moves import _checks, _count_tag, _in_batch, _late, _now, _waiting_tag
from tests.test_putaway import _client
from tests.test_review_v4e import _loc, _tag_id

S = "stowmesh"


@pytest.fixture(autouse=True)
def _one_count(request):
    """Counts without a check count, unless the test sets it."""
    if "world" in request.fixturenames:
        request.getfixturevalue("world").set("count_check", "0")


def _count(w, loc, item, qty, ctx=None):
    ctx = ctx or (lambda: w.boss_ctx)
    cid = w.do("create_count", ctx(), warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", ctx(), count_id=cid, location_id=loc, item_id=item, qty=qty, mode="set" if qty else "not_found")
    return w.do("finish_location", ctx(), count_id=cid, location_id=loc)


def _refused(w, ctx, command, **kw):
    with pytest.raises(DomainError) as e:
        run(w.db, ctx, command, **kw)
    return e.value.code


def _device(w, code):
    with w.db.begin() as c:
        return insert(c, "device", dict(code=code, kind="scanner"))


# ------------------------------------------------------------------ a refused step

def test_the_last_pieces_carried_away_before_a_count(world):
    """The count wrote off just the pieces the worker carried away: the step has nothing to move, the goods lie elsewhere."""
    w = world
    a, b = _loc(w, "LR-01"), _loc(w, "LR-02")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    step = _late(w, _now(w))
    _count(w, a, w.y, 0)
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=3) == "insufficient_stock"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_pick_of_all_reserved_pieces_before_a_count(world):
    w = world
    a = _loc(w, "LR-03")
    w.received_stock("X100", 3, to=a)
    order = _order(w, [("1", "X100", 3)])
    w.do("release", order_id=order)
    with w.db.connect() as c:
        task = c.scalar(f"SELECT task_id FROM {S}.allocation WHERE order_id = %(o)s", {"o": order})
    parcel = w.do("open_parcel", order_id=order, sscc=f"3589999900000{order:05d}")["parcel_id"]
    step = _late(w, _now(w))
    _count(w, a, w.x, 0)
    try:
        r = run(w.db, step, "pick", task_id=task, location_id=a, qty=3, parcel_id=parcel)
        assert r["status"] == "pending_replan"
    except DomainError:
        pass
    assert _in_batch(w, a) == 0


def test_a_step_refused_again_does_not_open_the_check_again(world):
    """The worker presses Send again after the office counted the place: no other count is asked for."""
    w = world
    a, b = _loc(w, "LR-04"), _loc(w, "LR-05")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 3}
    _count(w, a, w.y, 0)
    assert client.post("/v1/commands/putaway", headers=h, json=body).status_code == 409
    assert _checks(w, a, w.y) == 1
    _count(w, a, w.y, 0)
    assert _checks(w, a, w.y) == 0
    assert client.post("/v1/commands/putaway", headers=h, json=body).status_code == 409
    assert _checks(w, a, w.y) == 0


@pytest.mark.parametrize("before", [True, False])
def test_a_step_refused_before_a_count_and_again_after_it(world, before):
    """The first refusal had nothing to ask for; the corrected step sent again finds the pieces written off meanwhile. The
    same as a step refused only after the count."""
    w = world
    a, b = _loc(w, f"LR-S{before:d}"), _loc(w, f"LR-U{before:d}")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 3}
    if before:
        r = client.post("/v1/commands/putaway", headers=h, json={**body, "qty": 9})
        assert (r.status_code, r.json()["error"]) == (409, "insufficient_stock"), r.text
        assert _checks(w, a, w.y) == 0
    _count(w, a, w.y, 0)
    for _ in range(2):
        r = client.post("/v1/commands/putaway", headers=h, json=body)
        assert (r.status_code, r.json()["error"]) == (409, "insufficient_stock"), r.text
        assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)
    _count(w, a, w.y, 0)
    assert client.post("/v1/commands/putaway", headers=h, json=body).status_code == 409
    assert _checks(w, a, w.y) == 0


def test_a_step_refused_in_an_open_round_asks_once(world):
    """The round counts the item again; a step sent again after that asks neither the round nor the office."""
    w = world
    a, b = _loc(w, "LR-V0"), _loc(w, "LR-V1")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    step = _late(w, _now(w))
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.y, qty=3)

    def recount():
        with w.db.connect() as c:
            return bool(c.scalar(f"SELECT needs_recount FROM {S}.count_entry e JOIN {S}.count_location l ON l.id = "
                                 "e.count_location_id WHERE l.count_id = %(c)s", {"c": cid}))
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=9) == "insufficient_stock"
    assert recount()
    w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.y, qty=3, mode="recount")
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=9) == "insufficient_stock"
    assert not recount()
    w.do("finish_location", w.boss_ctx, count_id=cid, location_id=a)
    assert _refused(w, step, "putaway", stock_id=st, to_location_id=b, qty=9) == "insufficient_stock"
    assert _checks(w, a, w.y) == 0


@pytest.mark.parametrize("closed", ["settled", "dropped"])
def test_a_closed_step_sent_again_after_a_count_asks_for_nothing(world, closed):
    """The office or the worker dealt with it; the count came after that."""
    w = world
    a, b = _loc(w, f"LR-W{closed[0].upper()}"), _loc(w, f"LR-X{closed[0].upper()}")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 9}
    assert client.post("/v1/commands/putaway", headers=h, json=body).status_code == 409
    if closed == "dropped":
        assert _drop(w, _now(w), "putaway", body["step_id"], stock_id=st, to_location_id=b, qty="9") == "dropped"
    else:
        with w.db.connect() as c:
            row = c.scalar(f"SELECT id FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": uuid.UUID(body["step_id"])})
        w.do("settle_refused_step", w.boss_ctx, refused_step_id=row, note="Test")
    _count(w, a, w.y, 2)
    r = client.post("/v1/commands/putaway", headers=h, json=body)
    assert (r.status_code, r.json()["error"]) == (409, f"step_{closed}"), r.text
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)


@pytest.mark.parametrize("why", ["role", "warehouse", "data"])
def test_a_step_refused_before_its_command(world, why):
    """The person lost the role or the warehouse while the scanner was offline, or the app is of another version."""
    w = world
    a, b = _loc(w, f"LR-R{why[0].upper()}"), _loc(w, f"LR-T{why[0].upper()}")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 3}
    _count(w, a, w.y, 0)
    with w.db.begin() as c:
        roles = c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": w.worker})
        if why == "role":
            c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s", {"u": w.worker})
        elif why == "warehouse":
            other = insert(c, "warehouse", dict(code="LR2", name="Other"))
            _set_warehouses(c, w.worker, [other])                # as save_user: when it changed is kept
        else:
            body["speed"] = 1
    r = client.post("/v1/commands/putaway", headers=h, json=body)
    with w.db.begin() as c:                                      # the world is shared by the tests of the module
        c.execute(f"DELETE FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": w.worker})
        for role in roles if why == "role" else ():
            insert(c, "user_role", dict(user_id=w.worker, role=role), returning=False)
    assert r.status_code == (422 if why == "data" else 403), r.text
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_an_online_refusal_asks_for_nothing(world):
    w = world
    a, b = _loc(w, "LR-06"), _loc(w, "LR-07")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    _count(w, a, w.y, 3)
    assert _refused(w, _late(w, _now(w)), "putaway", stock_id=st, to_location_id=b, qty=9) == "insufficient_stock"
    assert _checks(w, a, w.y) == 0


def _boss_late(w):
    return Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4(), client_time=_now(w))


def _reason(w):
    with w.db.begin() as c:
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.issue_reason WHERE code = 'LRISS'"):
            insert(c, "issue_reason", dict(code="LRISS", name="Test"), returning=False)
    return "LRISS"


def test_an_issue_of_pieces_written_off_by_a_count(world):
    """The places of an issue are in its lines; only the counted one asks for a check."""
    w = world
    a, b = _loc(w, "LR-08"), _loc(w, "LR-09")
    w.received_stock("Y200", 3, to=a)
    w.received_stock("X100", 4, to=b)
    step = _boss_late(w)
    _count(w, a, w.y, 0)
    assert _refused(w, step, "issue_stock", warehouse_id=w.wh, reason=_reason(w), issue_lines=[
        {"location_id": b, "item_id": w.x, "qty": 1}, {"location_id": a, "item_id": w.y, "qty": 3}]) == "insufficient_stock"
    assert (_checks(w, a, w.y), _in_batch(w, a), _checks(w, b, w.x)) == (1, 0, 0)


def test_an_issue_of_two_counted_places_does_not_mix_their_items(world):
    """Each line is a place and its item: the other item counted on the same place is not asked for."""
    w = world
    a, b = _loc(w, "LR-0A"), _loc(w, "LR-0B")
    for loc in (a, b):
        w.received_stock("Y200", 3, to=loc)
        w.received_stock("X100", 3, to=loc)
    step = _boss_late(w)
    for loc in (a, b):
        cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[loc])["count_id"]
        for item in (w.x, w.y):
            w.do("count_scan", w.boss_ctx, count_id=cid, location_id=loc, item_id=item, qty=1, mode="set")
        w.do("finish_location", w.boss_ctx, count_id=cid, location_id=loc)
    assert _refused(w, step, "issue_stock", warehouse_id=w.wh, reason=_reason(w), issue_lines=[
        {"location_id": a, "item_id": w.y, "qty": 2}, {"location_id": b, "item_id": w.x, "qty": 2}]) == "insufficient_stock"
    assert [_checks(w, loc, item) for loc in (a, b) for item in (w.x, w.y)] == [0, 1, 1, 0]


def test_a_receipt_without_a_document_put_down_before_a_count(world):
    """The warehouse has an ERP, so the receipt is refused; the count already found the goods."""
    w = world
    a = _loc(w, "LR-0C")
    w.received_stock("Y200", 10, to=a)
    step = _boss_late(w)
    _count(w, a, w.y, 15)
    _refused(w, step, "receive_free", warehouse_id=w.wh, receipt_lines=[{"location_id": a, "item_id": w.y, "qty": 5}])
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_returned_loan_put_down_before_a_count(world):
    """The office closed the loan meanwhile; the step names the loan, not its item."""
    w = world
    a, b, _ = _loc(w, "LR-0D"), _loc(w, "LR-0E"), _loc(w, "LR-0F", kind="loan")
    w.received_stock("Y200", 5, to=a)
    loan = w.do("lend", w.boss_ctx, location_id=a, item_id=w.y, qty=2, ident="LR-1", name="Test")["loan_id"]
    step = _boss_late(w)
    _count(w, a, w.y, 5)
    w.do("return_loan", w.boss_ctx, loan_id=loan, qty=2, location_id=b)
    assert _refused(w, step, "return_loan", loan_id=loan, qty=2, location_id=a) == "bad_state"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


# ------------------------------------------------------------------ a step dropped on the scanner

def _drop(w, scanned, command, step=None, **args):
    return run(w.db, _late(w, _now(w)), "drop_refused_step", dropped_step=str(step or uuid.uuid4()), dropped_command=command,
               dropped_time=scanned, dropped_args=args)["status"]


def test_a_step_without_an_answer_dropped_after_a_count(world):
    """The server never got the step; the worker drops it and puts the pieces back on the place counted without them."""
    w = world
    a, b = _loc(w, "LR-90"), _loc(w, "LR-91")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    scanned, step = _now(w), uuid.uuid4()
    _count(w, a, w.y, 0)
    assert _drop(w, scanned, "putaway", step, stock_id=st, to_location_id=b, qty="3") == "dropped"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)
    _count(w, a, w.y, 3)
    assert _checks(w, a, w.y) == 0
    assert _drop(w, scanned, "putaway", step, stock_id=st, to_location_id=b, qty="3") == "dropped"      # told twice
    assert _checks(w, a, w.y) == 0


def test_a_tag_move_without_an_answer_dropped_after_a_count(world):
    w = world
    a, b, tag = _loc(w, "LR-92"), _loc(w, "LR-93"), w.tags(1)[0]
    w.received_stock("Y200", 8, to=a, tag_code=tag)
    scanned = _now(w)
    _count_tag(w, a, tag, 0)
    assert _drop(w, scanned, "tag_move", tag_code=tag, to_location_id=b) == "dropped"
    assert (_checks(w, a, w.y), _in_batch(w, _tag_id(w, tag))) == (1, 0)


def test_a_pick_without_an_answer_dropped_after_a_count(world):
    """The count cancels the reservation; the cancelled one still leads from the task to the goods."""
    w = world
    a = _loc(w, "LR-9B")
    w.received_stock("X100", 3, to=a)
    order = _order(w, [("1", "X100", 3)])
    w.do("release", order_id=order)
    with w.db.connect() as c:
        task = c.scalar(f"SELECT task_id FROM {S}.allocation WHERE order_id = %(o)s", {"o": order})
    parcel = w.do("open_parcel", order_id=order, sscc=f"3589999900001{order:05d}")["parcel_id"]
    scanned = _now(w)
    _count(w, a, w.x, 0)
    assert _drop(w, scanned, "pick", task_id=task, location_id=a, qty="3", parcel_id=parcel) == "dropped"
    assert (_checks(w, a, w.x), _in_batch(w, a)) == (1, 0)


def test_a_refused_step_dropped_after_a_count(world):
    """Refused before the count, so nothing was asked for then; the pieces go back only when the worker drops the step."""
    w = world
    a, b = _loc(w, "LR-94"), _loc(w, "LR-95")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 9}
    assert client.post("/v1/commands/putaway", headers=h, json=body).status_code == 409
    _count(w, a, w.y, 0)
    assert _checks(w, a, w.y) == 0
    r = client.post("/v1/commands/drop_refused_step", headers=h, json={
        "step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "dropped_step": body["step_id"],
        "dropped_command": "putaway", "dropped_time": body["client_time"],
        "dropped_args": {"stock_id": st, "to_location_id": b, "qty": "9"}})
    assert (r.status_code, r.json().get("status")) == (200, "dropped"), r.text
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_refused_issue_dropped_after_a_count(world):
    """Its places are in the lines the server kept with the refusal; the scanner does not tell them."""
    w = world
    a = _loc(w, "LR-9A")
    w.received_stock("Y200", 3, to=a)
    client, h = _client(w)
    with w.db.begin() as c:
        insert(c, "user_role", dict(user_id=w.worker, role="supervisor"), returning=False)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "warehouse_id": w.wh, "reason": _reason(w),
            "issue_lines": [{"location_id": a, "item_id": w.y, "qty": 9}]}
    r = client.post("/v1/commands/issue_stock", headers=h, json=body)
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role = 'supervisor'", {"u": w.worker})
    assert r.json()["error"] == "insufficient_stock", r.text
    _count(w, a, w.y, 0)
    assert _checks(w, a, w.y) == 0
    r = client.post("/v1/commands/drop_refused_step", headers=h, json={
        "step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "dropped_step": body["step_id"],
        "dropped_command": "issue_stock", "dropped_time": body["client_time"], "dropped_args": {"warehouse_id": w.wh}})
    assert (r.status_code, r.json().get("status")) == (200, "dropped"), r.text
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_refused_issue_of_many_lines_dropped_after_a_count(world):
    """The kept arguments have a limit; the lines are kept shortened, not left out."""
    w = world
    a, others = _loc(w, "LR-9C"), [_loc(w, f"LR-M{i}") for i in range(30)]
    w.received_stock("Y200", 3, to=a)
    client, h = _client(w)
    with w.db.begin() as c:
        insert(c, "user_role", dict(user_id=w.worker, role="supervisor"), returning=False)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "warehouse_id": w.wh, "reason": _reason(w),
            "issue_lines": [*({"location_id": x, "item_id": w.x, "qty": 1} for x in others),
                            {"location_id": a, "item_id": w.y, "qty": 9}]}
    r = client.post("/v1/commands/issue_stock", headers=h, json=body)
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role = 'supervisor'", {"u": w.worker})
    assert r.json()["error"] == "insufficient_stock", r.text
    _count(w, a, w.y, 0)
    r = client.post("/v1/commands/drop_refused_step", headers=h, json={
        "step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "dropped_step": body["step_id"],
        "dropped_command": "issue_stock", "dropped_time": body["client_time"], "dropped_args": {"warehouse_id": w.wh}})
    assert (r.status_code, r.json().get("status")) == (200, "dropped"), r.text
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_receipt_of_100_lines_without_an_answer_dropped_after_a_count(world):
    """It waits in the queue as other steps, so the server may know its lines only from the drop; the last one counts too."""
    w = world
    a, b = _loc(w, "LR-9D"), _loc(w, "LR-9E")
    w.received_stock("Y200", 10, to=a)
    scanned = _now(w)
    _count(w, a, w.y, 15)
    lines = [*({"location_id": b, "item_id": w.x, "qty": "1"} for _ in range(99)), {"location_id": a, "item_id": w.y, "qty": "5"}]
    assert _drop(w, scanned, "receive_free", warehouse_id=w.wh, receipt_lines=lines) == "dropped"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_damaged_lines_of_a_dropped_step_name_nothing(world):
    w = world
    a = _loc(w, "LR-9F")
    w.received_stock("Y200", 3, to=a)
    scanned = _now(w)
    _count(w, a, w.y, 0)
    lines = ["x", {"location_id": "zle", "item_id": w.y}, {"location_id": True, "tag_code": {}}, {"location_id": a, "item_id": w.y}]
    assert _drop(w, scanned, "receive_free", receipt_lines="x", issue_lines=lines) == "dropped"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_dropped_step_of_a_place_not_counted_since_asks_for_nothing(world):
    w = world
    a, b = _loc(w, "LR-96"), _loc(w, "LR-97")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    _count(w, a, w.y, 2)
    assert _drop(w, _now(w), "putaway", stock_id=st, to_location_id=b, qty="2") == "dropped"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)


def test_a_written_step_dropped_after_a_count_asks_for_nothing(world):
    """Only its answer was lost: the count came after the movement."""
    w = world
    a, b, mine = _loc(w, "LR-98"), _loc(w, "LR-99"), _device(w, "RF-LR4")
    st = w.received_stock("Y200", 3, to=a)["to_stock_id"]
    with w.db.begin() as c:
        session = insert(c, "work_session", dict(user_id=w.worker, device_id=mine))
    step = Ctx(user_id=w.worker, device_id=mine, session_id=session, client_step_id=uuid.uuid4(), client_time=_now(w))
    run(w.db, step, "putaway", stock_id=st, to_location_id=b, qty=1)
    _count(w, a, w.y, 1)
    assert _drop(w, step.client_time, "putaway", step.client_step_id, stock_id=st, to_location_id=b, qty="1") == "written"
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (0, 1)


# ------------------------------------------------------------------ two people on one scanner

def test_the_queue_of_a_person_comes_after_the_count_of_a_colleague_on_the_same_scanner(world):
    """The person signs in again only after the colleague: client_time of the step moves to that sign-in, past the count."""
    w = world
    a, b, shared = _loc(w, "LR-10"), _loc(w, "LR-11"), _device(w, "RF-LR9")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    scanned = _now(w)
    _count(w, a, w.y, 7, lambda: Ctx(user_id=w.boss, device_id=shared, client_step_id=uuid.uuid4(), client_time=_now(w)))
    with w.db.begin() as c:
        session = insert(c, "work_session", dict(user_id=w.worker, device_id=shared))
    run(w.db, Ctx(user_id=w.worker, device_id=shared, session_id=session, client_step_id=uuid.uuid4(), client_time=scanned),
        "putaway", stock_id=st, to_location_id=b, qty=3)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_the_steps_of_a_colleague_on_the_same_scanner_are_not_the_own_ones(world, monkeypatch):
    """Own steps come in the order of their scans, so they ask for nothing; those of a colleague wait for the colleague's
    sign-in, so the place is counted once more rather than trusted (Z107)."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    shared = _device(w, "RF-LRA")

    def step(user, t):
        return Ctx(user_id=user, device_id=shared, client_step_id=uuid.uuid4(), client_time=t)
    for i, (counter, again) in enumerate([(w.worker, False), (w.boss, True)]):
        a, b = _loc(w, f"LR-A{i}"), _loc(w, f"LR-B{i}")              # the count first, the move after it; both late
        st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
        cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
        counted, moved = _now(w), _now(w)
        run(w.db, step(counter, counted), "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=9)
        run(w.db, step(counter, counted), "finish_location", count_id=cid, location_id=a)
        run(w.db, step(w.worker, moved), "putaway", stock_id=st, to_location_id=b, qty=3)
        assert _checks(w, a, w.y) == again
        d, e = _loc(w, f"LR-D{i}"), _loc(w, f"LR-E{i}")              # the move first, the count after it; both late
        st = w.received_stock("Y200", 10, to=d)["to_stock_id"]
        cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[d])["count_id"]
        moved, counted = _now(w), _now(w)
        run(w.db, step(w.worker, moved), "putaway", stock_id=st, to_location_id=e, qty=3)
        r = run(w.db, step(counter, counted), "count_scan", count_id=cid, location_id=d, item_id=w.y, qty=7)
        assert r["needs_recount"] is again


def test_a_tag_move_of_an_earlier_session_is_older_than_the_one_of_a_colleague(world):
    """client_time is moved to the start of the new session; the scan itself decides which move is the later one."""
    w = world
    a, b, d = (_loc(w, f"LR-1{i}") for i in (2, 3, 4))
    mine, other = _device(w, "RF-LR0"), _device(w, "RF-LR1")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 5, to=a, tag_code=tag)
    first, second = _now(w), _now(w)
    with w.db.begin() as c:
        session = insert(c, "work_session", dict(user_id=w.worker, device_id=mine))
    run(w.db, Ctx(user_id=w.worker, device_id=mine, session_id=session, client_step_id=uuid.uuid4(), client_time=first),
        "tag_move", tag_code=tag, to_location_id=b)
    run(w.db, Ctx(user_id=w.boss, device_id=other, client_step_id=uuid.uuid4(), client_time=second), "tag_move",
        tag_code=tag, to_location_id=d)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT parent_id FROM {S}.location WHERE code = %(t)s", {"t": tag}) == d


# ------------------------------------------------------------------ goods not on a receipt, tags

def test_goods_not_on_a_receipt_put_down_before_a_count(world):
    w = world
    a = _loc(w, "LR-20")
    w.received_stock("Y200", 10, to=a)
    step = _late(w, _now(w))
    _count(w, a, w.y, 15)
    run(w.db, step, "receive_unexpected", item_id=w.y, qty=5, location_id=a)
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


@pytest.mark.parametrize("who, again", [("worker", True), ("boss", False)])
def test_a_late_count_and_goods_not_on_a_receipt(world, monkeypatch, who, again):
    """Put down by someone else after the count: count again. By the counter: they come from the same queue in order."""
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a = _loc(w, f"LR-2{1 + again}")
    w.received_stock("Y200", 10, to=a)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    t = _now(w)
    w.do("receive_unexpected", Ctx(user_id=getattr(w, who)), item_id=w.y, qty=5, location_id=a)
    ctx = Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4(), client_time=t)
    assert run(w.db, ctx, "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=10)["needs_recount"] is again


def test_goods_of_a_new_tag_counted_as_loose(world):
    """The system does not know the tag yet, so the counter enters its goods without it; the step then adds them again."""
    w = world
    a, b = _loc(w, "LR-30"), _loc(w, "LR-31")
    tag = w.tags(1)[0]
    st = w.received_stock("Y200", 5, to=b)["to_stock_id"]
    step = _late(w, _now(w))
    _count(w, a, w.y, 5)
    run(w.db, step, "putaway", stock_id=st, to_location_id=a, qty=5, tag_code=tag)
    assert float(w.stock(_tag_id(w, tag), w.y)[0]) == 5
    assert (_checks(w, a, w.y), _in_batch(w, a)) == (1, 0)


def test_a_late_not_found_of_a_tag_that_came_back(world, monkeypatch):
    w = world
    monkeypatch.setattr(counting, "LATE_S", 0)
    a, b = _loc(w, "LR-32"), _loc(w, "LR-33")
    tag = w.tags(1)[0]
    w.received_stock("Y200", 8, to=a, tag_code=tag)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("tag_move", tag_code=tag, to_location_id=b)
    looked = _now(w)
    w.do("tag_move", tag_code=tag, to_location_id=a)
    ctx = Ctx(user_id=w.boss, device_id=_device(w, "RF-LR2"), client_step_id=uuid.uuid4(), client_time=looked)
    assert run(w.db, ctx, "count_scan", count_id=cid, location_id=a, tag_code=tag, qty=0, mode="not_found")["needs_recount"]


def test_a_superseded_tag_move_is_compared_with_the_count_before_it(world):
    w = world
    a, b, d = (_loc(w, f"LR-3{i}") for i in (4, 5, 6))
    tag = w.tags(1)[0]
    w.received_stock("Y200", 8, to=a, tag_code=tag)
    step = _late(w, _now(w))
    _count_tag(w, a, tag, 0)
    run(w.db, Ctx(user_id=w.boss, device_id=_device(w, "RF-LR3"), client_step_id=uuid.uuid4(), client_time=_now(w)),
        "tag_move", tag_code=tag, to_location_id=d)
    assert run(w.db, step, "tag_move", tag_code=tag, to_location_id=b)["superseded"]
    assert (_checks(w, d, w.y), _in_batch(w, _tag_id(w, tag))) == (1, 0)


# ------------------------------------------------------------------ a count at the same moment

@pytest.mark.parametrize("what", ["finish", "scan"])
def test_a_count_and_a_late_move_at_the_same_moment_wait_for_each_other(world, monkeypatch, what):
    """finish: the target has no stock row the two could meet on; scan: the count would read the stock before the move."""
    w = world
    n = 40 if what == "finish" else 42
    a, b = _loc(w, f"LR-{n}"), _loc(w, f"LR-{n + 1}")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    step = _late(w, _now(w))
    place, qty = (b, 3) if what == "finish" else (a, 7)
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[place])["count_id"]
    if what == "finish":
        w.do("count_scan", w.boss_ctx, count_id=cid, location_id=b, item_id=w.y, qty=3)
    looked, done, real, errors = threading.Event(), threading.Event(), counting.late_moves, []

    def slow(c, ctx, moved):
        real(c, ctx, moved)
        if threading.current_thread().name == "late":            # just before its commit
            looked.set()
            done.wait(2)
    monkeypatch.setattr(counting, "late_moves", slow)

    def go(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - shown by the assert below
            errors.append(e)
    late = threading.Thread(name="late", target=go, args=(
        lambda: run(w.db, step, "putaway", stock_id=st, to_location_id=b, qty=3),))
    late.start()
    assert looked.wait(10)
    if what == "finish":
        count = threading.Thread(target=go, args=(lambda: w.do("finish_location", w.boss_ctx, count_id=cid, location_id=b),))
    else:
        count = threading.Thread(target=go, args=(
            lambda: w.do("count_scan", w.boss_ctx, count_id=cid, location_id=a, item_id=w.y, qty=7),))
    count.start()
    count.join(20)
    done.set()
    late.join(20)
    assert errors == []
    if what == "scan":
        w.do("finish_location", w.boss_ctx, count_id=cid, location_id=a)
    assert float(w.stock(place, w.y)[0]) == qty or (_checks(w, place, w.y), _in_batch(w, place)) == (1, 0)


# ------------------------------------------------------------------ checks that end

def _finish_checks(w, loc):
    """The office gives the open checks a round and the place is finished with what the round lists. Returns (status, listed)."""
    cid = w.do("count_checks", w.boss_ctx, warehouse_id=w.wh)["count_id"]
    r = w.do("finish_location", w.boss_ctx, count_id=cid, location_id=loc)
    with w.db.connect() as c:
        listed = c.column(f"SELECT e.item_id FROM {S}.count_entry e JOIN {S}.count_location cl ON cl.id = e.count_location_id "
                          "WHERE cl.count_id = %(c)s", {"c": cid})
    return r["status"], listed


def test_the_check_of_a_place_the_tag_left_ends_with_its_round(world):
    w = world
    a, d, tag, _ = _waiting_tag(w, 50)
    w.do("tag_move", tag_code=tag, to_location_id=d)
    _count_tag(w, d, tag, 7)
    assert _checks(w, a, w.y) == 1
    assert _finish_checks(w, a) == ("done", [])
    assert _checks(w, a, w.y) == 0


def test_goods_booked_to_zero_after_the_batch_was_sent_are_listed(world):
    """The shortage is with the ERP and the late step took the rest: nothing is booked, 3 pieces lie there."""
    w = world
    a, b = _loc(w, "LR-60"), _loc(w, "LR-61")
    st = w.received_stock("Y200", 6, to=a)["to_stock_id"]
    step = _late(w, _now(w))
    _count(w, a, w.y, 3)
    batch = w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)
    run(w.db, step, "putaway", stock_id=st, to_location_id=b, qty=3)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == (0, 1)
    assert _finish_checks(w, a) == ("incomplete", [w.y])
    _count(w, a, w.y, 3)
    assert (float(w.stock(a, w.y)[0]), _checks(w, a, w.y)) == (3, 0)


# ------------------------------------------------------------------ allocation

@pytest.mark.parametrize("kind", ["cart", "receiving"])
def test_goods_carried_off_while_an_order_is_allocated_are_not_reserved(world, monkeypatch, kind):
    w = world
    a, to = _loc(w, f"LR-7{kind[0].upper()}"), _loc(w, f"LR-8{kind[0].upper()}", kind=kind)
    tag = w.tags(1)[0]
    w.received_stock("X100", 5, to=a, tag_code=tag)
    doc, real, carried = w.next_doc("LR"), outbound.plan_candidates, []
    order = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 5)])["order_id"]

    def plan(*args, **kw):
        p = real(*args, **kw)
        if not carried:                                          # the candidates are read, their stock not locked yet
            carried.append(1)
            t = threading.Thread(target=lambda: w.do("tag_move", tag_code=tag, to_location_id=to))
            t.start()
            t.join(10)
        return p
    monkeypatch.setattr(outbound, "plan_candidates", plan)
    w.do("allocate", order_id=order)
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                            f"JOIN {S}.location_effective le ON le.id = s.location_id WHERE a.order_id = %(o)s "
                            "AND a.status = 'open' AND le.effective_kind = %(k)s", {"o": order, "k": kind})
