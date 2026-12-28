"""Review v21 A3, A8 (Z107): a step is one step also when the scanner comes back connected as another device, and the queue
of a scanner belongs to the installation of the server, not to its address."""
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import domain
from stowmesh.api.auth import issue_token, new_installation, register_device, revoke_device
from stowmesh.core import Ctx, DomainError, S, insert
from tests.test_refused_steps import _row, _settle, closed  # noqa: F401
from tests.test_user_warehouse import _web, get, two  # noqa: F401


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def _ctx(w, user, device, step, at=None):
    """A step of a signed-in person, as from the API."""
    with w.db.begin() as c:
        sid = insert(c, "work_session", dict(user_id=user, device_id=device))
    return Ctx(user_id=user, device_id=device, session_id=sid, client_step_id=step, client_time=at)


def _login(w, code):
    register_device(w.db, code, "scanner")
    return w.api.login(issue_token(w.db, code), "anna", "314159")


def _line(w, no, qty=20):
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=no, erp_doc_no=no,
             lines=[["1", "X100", str(qty)]])
    return o["lines"][0]["line_id"]


def _commands(w, step):
    with w.db.connect() as c:
        return c.all(f"SELECT * FROM {S}.client_command WHERE client_step_id = %(s)s", {"s": uuid.UUID(step)})


def test_a_step_with_a_lost_answer_is_written_once_after_a_reconnection(two):
    w = two
    line, step, at = _line(w, "RC-A"), str(uuid.uuid4()), _ago(minutes=20)
    args = dict(client_time=at, inbound_line_id=line, qty=5, location_id=w.dock)
    before = w.stock(w.dock, w.x)[0]
    first = w.api.cmd("receive", w.anna, step_id=step, **args)
    assert first.status_code == 200
    revoke_device(w.db, "RF-01")
    again = _login(w, "RC-1")
    assert get(w, again, "/v1/sync/steps", step_id=step).json()["written"] == [step]
    r = w.api.cmd("receive", again, step_id=step, **args)
    assert r.status_code == 200 and r.json()["replayed"] is True
    assert w.stock(w.dock, w.x)[0] == before + 5
    r = w.api.cmd("receive", again, step_id=step, **{**args, "qty": 6})             # a written step with other data
    assert (r.status_code, r.json()["error"]) == (409, "step_conflict")
    assert w.stock(w.dock, w.x)[0] == before + 5
    w.anna = again


def test_nobody_gets_a_step_of_another_person(two):
    """K11 stays: the same id from another person on another device is not found, neither the result nor that it exists."""
    w = two
    line, step = _line(w, "RC-B"), str(uuid.uuid4())
    args = dict(inbound_line_id=line, qty=1, location_id=w.dock)
    assert w.api.cmd("receive", w.anna, step_id=step, **args).status_code == 200
    register_device(w.db, "RC-7", "scanner")
    boris = w.api.login(issue_token(w.db, "RC-7"), "boris", "271828")
    assert get(w, boris, "/v1/sync/steps", step_id=step).json()["written"] == []
    r = w.api.cmd("receive", boris, step_id=step, **args)
    assert r.json().get("replayed") is None and r.json().get("error") != "step_conflict"


def test_a_refused_step_passes_to_the_new_device_and_stays_one_row(closed):
    """Refused, the scanner connected as another device, refused again: one row for the office; settled = never written;
    another one accepted at last leaves the list."""
    w = closed
    steps = [str(uuid.uuid4()) for _ in range(2)]
    args = dict(client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1, location_id=w.dock)
    for s in steps:
        assert w.api.cmd("receive", w.anna, step_id=s, **args).status_code == 409
    again = _login(w, "RC-2")
    for s in steps:
        assert w.api.cmd("receive", again, step_id=s, **args).status_code == 409
        assert _row(w, s).tries == 2                       # c.one would refuse two rows
    settled, other = steps
    assert _settle(w.ac_anna, _row(w, settled).id, "ručne").status_code == 303
    third = _login(w, "RC-3")
    assert w.api.cmd("reopen_receipt", third, order_id=w.order_a, reason="omyl").status_code == 200
    before = w.stock(w.dock, w.x)[0]
    r = w.api.cmd("receive", third, step_id=settled, **args)
    assert (r.status_code, r.json()["error"]) == (409, "step_settled")
    assert w.stock(w.dock, w.x)[0] == before
    assert f'id="refused-{_row(w, other).id}"' in w.ac_anna.get("/web/refused").text
    assert w.api.cmd("receive", third, step_id=other, **args).status_code == 200
    assert w.stock(w.dock, w.x)[0] == before + 1
    assert f'id="refused-{_row(w, other).id}"' not in w.ac_anna.get("/web/refused").text
    r = w.api.cmd("settle_refused_step", third, refused_step_id=_row(w, other).id, note="x")
    assert r.json()["error"] == "bad_state"                # written under another device than it was refused on


def test_a_step_waiting_for_a_replan_goes_again_corrected_and_from_another_device(world):
    from tests.test_fefo import _allocs, _item, _order, _receive, _today
    w, today = world, _today(world)
    code, _ = _item(w)
    first, _ = _receive(w, code, [(4, today + timedelta(days=3), w.a1), (4, today + timedelta(days=20), w.a2)])
    oid = _order(w, code, 2)
    w.do("allocate", order_id=oid)
    a, = _allocs(w, oid)
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc=f"{910000000000000000 + oid:018d}")["parcel_id"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id = %(l)s", {"d": today - timedelta(days=1), "l": first})
    step = uuid.uuid4()
    args = dict(task_id=w.task(a.id), parcel_id=parcel, location_id=w.a1)
    r = domain.run(w.db, _ctx(w, w.worker, register_device(w.db, "RC-4A", "scanner"), step), "pick", qty=2, **args)
    assert (r["status"], r["code"]) == ("pending_replan", "expired")
    dev = register_device(w.db, "RC-4", "scanner")
    ctx = _ctx(w, w.worker, dev, step)
    try:
        r = domain.run(w.db, ctx, "pick", qty=1, **args)
        assert r.get("status") == "pending_replan"
    except DomainError as e:
        assert e.code != "step_conflict"
    rec, = _commands(w, str(step))
    assert (rec.step_scope, rec.device_id, bool(rec.final)) == (dev, dev, False)


def test_a_step_still_being_written_under_the_former_device_is_not_written_twice(two, monkeypatch):
    """The first request waits long for the database, the scanner is connected as another device meanwhile and its queue
    sends the step again: the second one waits for the stock and then finds the first."""
    w = two
    line, step, at = _line(w, "RC-R"), str(uuid.uuid4()), datetime.now(timezone.utc) - timedelta(minutes=5)
    devs = [register_device(w.db, x, "scanner") for x in ("RC-5", "RC-6")]
    before, real, wrote, go = w.stock(w.dock, w.x)[0], domain.COMMANDS["receive"], threading.Event(), threading.Event()

    def slow(c, ctx, **kw):
        r = real(c, ctx, **kw)
        if ctx.device_id == devs[0]:
            wrote.set()
            go.wait(20)
        return r
    slow.__signature__ = __import__("inspect").signature(real)
    monkeypatch.setitem(domain.COMMANDS, "receive", slow)
    out, ctxs = [None, None], [_ctx(w, w.only_a, d, uuid.UUID(step), at) for d in devs]

    def send(i):
        ctx = ctxs[i]
        try:
            out[i] = domain.run(w.db, ctx, "receive", inbound_line_id=line, qty=5, location_id=w.dock)
        except Exception as e:  # noqa: BLE001
            out[i] = e
    a, b = (threading.Thread(target=send, args=(i,)) for i in (0, 1))
    a.start()
    assert wrote.wait(20)
    b.start()
    time.sleep(1.5)
    go.set()
    a.join(40), b.join(40)
    assert [isinstance(x, dict) for x in out] == [True, True], out
    assert out[1].get("replayed") is True
    assert w.stock(w.dock, w.x)[0] == before + 5
    assert len(_commands(w, step)) == 1


def test_the_installation_has_its_number_and_a_copy_gets_another(two):
    w = two
    mine = get(w, w.anna, "/v1/auth/me").json()["installation"]
    assert uuid.UUID(mine) and get(w, w.anna, "/v1/auth/me").json()["installation"] == mine
    def named(number):                                      # what the scanner says with each call
        return w.api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {w.anna}", "X-Stowmesh-Installation": number})
    assert named(mine.upper()).status_code == 200
    r = named(str(uuid.uuid4()))                            # the session was copied with the database (review v22 A9)
    assert (r.status_code, r.json()["error"]) == (401, "other_installation")
    other = new_installation(w.db)
    assert get(w, w.anna, "/v1/auth/me").status_code == 401                  # review v22 A9: the logins of the original end
    assert other != mine and get(w, _login(w, "RC-NEW"), "/v1/auth/me").json()["installation"] == other
    with pytest.raises(Exception), w.db.begin() as c:
        c.execute(f"INSERT INTO {S}.installation (id, installation) VALUES (2, %(n)s)", {"n": uuid.uuid4()})
