"""Review v20 A9 (Z104): a step of a scanner the server refused is kept for the office — who, when, what and why; the late
ones (from the queue of a scanner without network) are listed on the page Not through and settled with a note."""
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from stowmesh import alerts
from stowmesh.api import commands
from stowmesh.core import S, insert
from stowmesh.db import DatabaseError, Overloaded, Unavailable
from tests.test_user_warehouse import _web, get, two  # noqa: F401


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def _row(w, step):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": uuid.UUID(step)})


@pytest.fixture(scope="module")
def closed(two):
    """The receipt UW-A-1 closed by the office after 2 of 5 pieces."""
    w = two
    assert w.api.cmd("receive", w.anna, inbound_line_id=w.line_a, qty=2, location_id=w.dock).status_code == 200
    assert w.api.cmd("close_receipt", w.anna, order_id=w.order_a, confirm_discrepancies=True).status_code == 200
    web = _web(w)
    w.ac_anna, w.ac_boris = web.client(), web.client()
    assert web.login(w.ac_anna, "anna", "314159").status_code == 303
    assert web.login(w.ac_boris, "boris", "271828").status_code == 303
    return w


def _late_receive(w, qty=3, step=None, **kw):
    step = step or str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=qty,
                  location_id=w.dock, **kw)
    return step, r


def _settle(client, rid, note):
    page = client.get("/web/refused").text
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', page)
    return client.post("/web/refused", data={"csrf": client.cookies.get("sm_csrf"), "refused": str(rid), "note": note,
                                             "step": step.group(1) if step else str(uuid.uuid4())})


def test_a_late_refused_step_is_seen_and_settled_by_the_office(closed):
    w = closed
    step, r = _late_receive(w)
    assert (r.status_code, r.json()["error"]) == (409, "bad_state")
    row = _row(w, step)
    assert (row.command, row.code, row.user_id, row.warehouse_id, bool(row.late), row.tries) == \
        ("receive", "bad_state", w.only_a, w.wh, True, 1)
    _late_receive(w, step=step)
    assert _row(w, step).tries == 2                                  # sent again, refused again: one row

    page = w.ac_anna.get("/web/refused").text
    tr = re.search(rf'<tr id="refused-{row.id}".*?</tr>', page, re.S).group(0)
    for text in ("Anna z A", "RF-01", "Príjem", "UW-A-1", "X-100", ">3<", "Vybaviť"):
        assert text in tr, (text, tr)
    assert "{" not in tr
    assert "Práca na čítačke, ktorá neprešla" in w.ac_anna.get("/web/picking").text
    assert f'id="refused-{row.id}"' not in w.ac_boris.get("/web/refused?view=all").text     # another warehouse
    assert _settle(w.ac_boris, row.id, "x").status_code == 409 and _row(w, step).settled_at is None

    assert _settle(w.ac_anna, row.id, " ").status_code == 409
    r = _settle(w.ac_anna, row.id, "prijaté novým dokladom")
    assert (r.status_code, r.headers["location"]) == (303, "/web/refused?done=settled")
    assert f'id="refused-{row.id}"' not in w.ac_anna.get("/web/refused").text
    assert "prijaté novým dokladom" in w.ac_anna.get("/web/refused?view=settled").text


def test_a_settled_step_is_never_written(closed):
    """The office received the goods by hand; the scanner sends the step again after the receipt was opened again."""
    w = closed
    step, _ = _late_receive(w, qty=1)
    other, _ = _late_receive(w, qty=1)
    rid = _row(w, step).id
    assert _settle(w.ac_anna, rid, "ručne").status_code == 303
    before = w.stock(w.dock, w.x)
    r = w.api.cmd("reopen_receipt", w.anna, order_id=w.order_a, reason="omyl")
    assert r.status_code == 200, r.text
    for qty in (1, 2):                                               # also with corrected data
        _, r = _late_receive(w, qty=qty, step=step)
        assert (r.status_code, r.json()["error"]) == (409, "step_settled")
    assert w.stock(w.dock, w.x) == before and _row(w, step).tries == 1
    # a step not settled goes through and leaves the list by itself; the office cannot settle it any more
    oid = _row(w, other).id
    assert f'id="refused-{oid}"' in w.ac_anna.get("/web/refused").text
    assert _late_receive(w, qty=1, step=other)[1].status_code == 200
    assert f'id="refused-{oid}"' not in w.ac_anna.get("/web/refused").text
    assert "poslaný znova a zapísaný" in w.ac_anna.get("/web/refused?view=all").text
    assert w.api.cmd("settle_refused_step", w.anna, refused_step_id=oid, note="x").json()["error"] == "bad_state"


def test_an_online_refusal_and_a_foreign_warehouse(closed):
    """A refusal the worker sees at once is kept, but not listed as waiting; a step refused for another warehouse
    belongs to that warehouse."""
    w = closed
    step = str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, inbound_line_id=w.line_a, qty=1, location_id=999999)
    assert r.status_code == 404 and not _row(w, step).late
    assert f'id="refused-{_row(w, step).id}"' not in w.ac_anna.get("/web/refused").text
    assert f'id="refused-{_row(w, step).id}"' in w.ac_anna.get("/web/refused?view=all").text
    step = str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(minutes=5), inbound_line_id=w.line_b, qty=1,
                  location_id=w.loc_b)
    assert r.status_code == 403 and _row(w, step).warehouse_id == w.wh2
    assert f'id="refused-{_row(w, step).id}"' in w.ac_boris.get("/web/refused").text
    r = w.api.cmd("settle_refused_step", w.anna, refused_step_id=_row(w, step).id, note="x")
    assert r.status_code == 403
    # her own receipt with a place of B: the step is hers, the code of the place is not shown to her
    step = str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(minutes=5), inbound_line_id=w.line_a, qty=1,
                  location_id=w.loc_b)
    page = w.ac_anna.get("/web/refused").text
    assert r.status_code == 403 and f'id="refused-{_row(w, step).id}"' in page and "B-01" not in page


def test_the_office_gets_an_email_about_a_late_refusal(closed):
    w = closed
    step = str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1,
                  location_id=999999)
    assert r.status_code == 404
    with w.db.connect() as c:
        events = alerts.due(c, w.wh, datetime.now(timezone.utc), ("refused",))
    assert f"refused:{_row(w, step).id}" in {k for _, k, _ in events}


def _listed(w, step):
    """The row of the step and its line on the page Not through (None = not listed)."""
    row = _row(w, step)
    assert row is not None, "the refused step was not kept"
    tr = re.search(rf'<tr id="refused-{row.id}".*?</tr>', w.ac_anna.get("/web/refused").text, re.S)
    return row, tr and tr.group(0)


def test_a_role_taken_away_while_the_scanner_was_offline(closed):
    """Review run 313: the roles are read with each request, so the steps already in the queue are refused."""
    w = closed
    with w.db.begin() as c:
        gone = [r for r in c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": w.only_a})
                if r in ("receiver", "supervisor")]
        c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role IN ('receiver', 'supervisor')", {"u": w.only_a})
    try:
        step, r = _late_receive(w)
        assert gone and (r.status_code, r.json()["error"]) == (403, "forbidden")
        row, tr = _listed(w, step)
        assert (row.command, row.code, row.user_id, row.warehouse_id, bool(row.late)) == \
            ("receive", "forbidden", w.only_a, w.wh, True)
        assert "Anna z A" in tr and "UW-A-1" in tr and ">3<" in tr
    finally:
        with w.db.begin() as c:
            for role in gone:
                insert(c, "user_role", dict(user_id=w.only_a, role=role), returning=False)


def test_a_step_with_data_the_server_does_not_know(closed):
    """Review run 313: a request that does not fit the command (another version of the app) never reaches it."""
    w = closed
    step, r = _late_receive(w, colour="red")
    assert (r.status_code, r.json()["error"], r.json()["fields"][0]["field"]) == (422, "invalid_request", "colour")
    row, tr = _listed(w, step)
    assert (row.command, row.code, row.user_id, row.warehouse_id, bool(row.late)) == \
        ("receive", "invalid_request", w.only_a, w.wh, True)
    assert "Anna z A" in tr and "UW-A-1" in tr and "Neplatné údaje" in tr and "colour: red" in tr
    # values of a wrong type or size are shown as text and do not break the page
    step, r = _late_receive(w, qty="veľa", tag_code=5, note={"a": [1]})
    assert r.status_code == 422 and "qty: veľa" in _listed(w, step)[1]
    step = str(uuid.uuid4())
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=2**70, qty=1)
    assert r.status_code == 422 and _listed(w, step)[1]
    # nothing to keep it under: no step_id, or not an object
    head = {"Authorization": f"Bearer {w.anna}"}
    for body in ({"qty": 1}, {"step_id": "x", "qty": 1}, [1], "x", None):
        assert w.api.client.post("/v1/commands/receive", json=body, headers=head).status_code == 422


def test_a_step_the_server_fails_on(closed, monkeypatch):
    """Review run 313: a value the database refuses, and a step the server fails on (the app gives it up after several
    tries). A database that is away is not a refusal: the scanner keeps the step."""
    w = closed
    client = TestClient(w.api.client.app, raise_server_exceptions=False)
    broken = []

    def run(db, ctx, name, **kw):
        if broken[0] == "value":
            with db.begin() as c:
                insert(c, "device", dict(code=None, kind="scanner"))
        raise broken[0]

    def send(step):
        return client.post("/v1/commands/receive", headers={"Authorization": f"Bearer {w.anna}"}, json={
            "step_id": step, "client_time": _ago(hours=1), "inbound_line_id": w.line_a, "qty": 1, "location_id": w.dock})

    with monkeypatch.context() as m:
        m.setattr(commands, "run", run)
        for what, status, code in (("value", 422, "invalid_value"), (RuntimeError("x"), 500, "internal"),
                                   (DatabaseError(Exception("x")), 500, "internal")):
            broken[:] = [what]
            step = str(uuid.uuid4())
            for _ in range(2):
                r = send(step)
                assert (r.status_code, r.json()["error"]) == (status, code), what
            row, tr = _listed(w, step)
            assert (row.code, row.tries, bool(row.late), row.warehouse_id) == (code, 2, True, w.wh) and "UW-A-1" in tr
        for away in (Unavailable(Exception("x")), Overloaded("x")):
            broken[:] = [away]
            step = str(uuid.uuid4())
            assert send(step).status_code == 503 and _row(w, step) is None


def test_a_late_step_sent_again_at_once_stays_listed(closed):
    """Corrected on the scanner with a new time and refused again: the goods still lie somewhere since the first scan."""
    w = closed
    step = str(uuid.uuid4())
    for at in (_ago(hours=1), _ago(seconds=1)):
        r = w.api.cmd("receive", w.anna, step_id=step, client_time=at, inbound_line_id=w.line_a, qty=1, location_id=999999)
        assert r.status_code in (404, 409)                           # the tests before may have closed the receipt
    row, tr = _listed(w, step)
    assert (bool(row.late), row.tries) == (True, 2) and tr


def test_a_refusal_of_a_service_account_is_not_work_of_a_person(closed):
    """An adapter reads its refusals itself; the page Not through lists goods somebody carried."""
    from stowmesh.api.auth import issue_token
    w = closed
    step, args = str(uuid.uuid4()), dict(client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1, location_id=999999)
    r = w.api.cmd("receive", issue_token(w.db, "RF-01", "anna"), step_id=step, **args)
    assert r.status_code in (404, 409) and _row(w, step) is None
    assert w.api.cmd("receive", w.anna, step_id=step, **args).status_code in (404, 409) and _row(w, step)


def test_a_pick_waiting_for_a_replan_is_seen_by_the_office(world):
    """202 is not written either; when the order is not planned again, nobody but the picker knows of the step."""
    from tests.test_fefo import _allocs, _item, _order, _receive, _today
    from tests.test_putaway import _client
    w, today = world, _today(world)
    code, _ = _item(w)
    first, _ = _receive(w, code, [(4, today + timedelta(days=3), w.a1), (4, today + timedelta(days=20), w.a2)])
    oid = _order(w, code, 2)
    w.do("allocate", order_id=oid)
    a, = _allocs(w, oid)
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc=f"{920000000000000000 + oid:018d}")["parcel_id"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id = %(l)s", {"d": today - timedelta(days=1), "l": first})
    client, head = _client(w)
    step = str(uuid.uuid4())
    r = client.post("/v1/commands/pick", headers=head, json={
        "step_id": step, "client_time": _ago(hours=1), "task_id": w.task(a.id), "parcel_id": parcel, "location_id": w.a1, "qty": 2})
    assert (r.status_code, r.json()["status"]) == (202, "pending_replan"), r.text
    row = _row(w, step)
    assert (row.command, row.code, row.user_id, bool(row.late)) == ("pick", "expired", w.worker, True)


def test_a_photo_is_not_kept(closed):
    from stowmesh.refusals import _args
    import json
    kept = json.loads(_args({"qty": 1, "photos": ["x" * 100000], "note": None, "item_id": 5}))
    assert kept == {"qty": 1, "item_id": 5}
