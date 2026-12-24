"""Review v20 A9 (Z104): a step of a scanner the server refused is kept for the office — who, when, what and why; the late
ones (from the queue of a scanner without network) are listed on the page Not through and settled with a note."""
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts
from stowmesh.core import S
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


def test_a_photo_is_not_kept(closed):
    from stowmesh.refusals import _args
    import json
    kept = json.loads(_args({"qty": 1, "photos": ["x" * 100000], "note": None, "item_id": 5}))
    assert kept == {"qty": 1, "item_id": 5}
