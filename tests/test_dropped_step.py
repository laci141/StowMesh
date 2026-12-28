"""Review v21 A10 (Z108): a step the worker dropped on the scanner is never written, and the office sees that it was dropped
and what was written later for the same goods, so it does not book them by hand a second time."""
import re
import uuid
from datetime import datetime, timezone

from stowmesh import alerts
from tests.test_refused_steps import _ago, _late_receive, _row, _settle, closed  # noqa: F401
from tests.test_step_identity import _commands, _line, _login
from tests.test_user_warehouse import two  # noqa: F401


def _drop(w, token, step, command="receive", **kw):
    return w.api.cmd("drop_refused_step", token, dropped_step=step, dropped_command=command, **kw)


def _tr(w, step, view="waiting"):
    tr = re.search(rf'<tr id="refused-{_row(w, step).id}".*?</tr>', w.ac_anna.get(f"/web/refused?view={view}").text, re.S)
    return tr and tr.group(0)


def test_a_dropped_step_is_never_written_and_the_office_sees_what_came_after_it(closed):
    w = closed
    step, r = _late_receive(w)
    assert r.status_code == 409 and "Zahodený" not in _tr(w, step)
    r = _drop(w, w.anna, step)
    assert (r.status_code, r.json()["status"]) == (200, "dropped")
    assert _drop(w, w.anna, step).json()["status"] == "dropped"                 # told twice
    assert w.api.cmd("reopen_receipt", w.anna, order_id=w.order_a, reason="omyl").status_code == 200
    before = w.stock(w.dock, w.x)[0]
    r = _late_receive(w, step=step)[1]                                          # a copy of it still on the way
    assert (r.status_code, r.json()["error"]) == (409, "step_dropped")
    assert (w.stock(w.dock, w.x)[0], _row(w, step).tries) == (before, 1)
    tr = _tr(w, step)
    assert "Zahodený na čítačke" in tr and "Vybaviť" in tr
    assert re.findall(r">(\d+) · Anna z A · ", tr) == ["2"]                      # those received before the closing

    assert w.api.cmd("receive", w.anna, inbound_line_id=w.line_a, qty=3, location_id=w.dock).status_code == 200
    tr = _tr(w, step)
    assert "Neskôr zapísané" in tr and re.findall(r">(\d+) · Anna z A · ", tr) == ["2", "3"]
    assert _settle(w.ac_anna, _row(w, step).id, "naskenované znova").status_code == 303
    assert _tr(w, step) is None and "naskenované znova" in _tr(w, step, "settled")
    r = _late_receive(w, step=step)[1]
    assert (r.status_code, w.stock(w.dock, w.x)[0]) == (409, before + 3)


def test_a_step_without_an_answer_dropped_by_its_worker(closed):
    """The server has no record of it: it learns of it from the worker, and the step still on the way is not written."""
    w = closed
    line, step = _line(w, "DR-B"), str(uuid.uuid4())
    before = w.stock(w.dock, w.x)[0]
    r = _drop(w, w.anna, step, dropped_time=_ago(hours=1),
              dropped_args={"inbound_line_id": line, "qty": "4", "location_id": w.dock, "note": "x" * 900, "item_id": "zle"})
    assert (r.status_code, r.json()["status"]) == (200, "dropped"), r.text
    row = _row(w, step)
    assert (row.code, row.warehouse_id, bool(row.late), row.user_id) == ("no_answer", w.wh, True, w.only_a)
    tr = _tr(w, step)
    for text in ("DR-B", "X-100", ">4<", "nedostala odpoveď", "Zahodený na čítačke"):
        assert text in tr, (text, tr)
    r = w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=line, qty=4, location_id=w.dock)
    assert (r.json()["error"], w.stock(w.dock, w.x)[0]) == ("step_dropped", before)


def test_a_written_step_stays_written(closed):
    """Only its answer was lost: the scanner is told, so the worker knows the goods are booked."""
    w = closed
    line, step = _line(w, "DR-C"), str(uuid.uuid4())
    assert w.api.cmd("receive", w.anna, step_id=step, inbound_line_id=line, qty=2, location_id=w.dock).status_code == 200
    before = w.stock(w.dock, w.x)[0]
    again = _login(w, "DR-1")                                                   # connected as another device meanwhile
    assert _drop(w, again, step).json()["status"] == "written"
    assert (w.stock(w.dock, w.x)[0], _row(w, step)) == (before, None)
    assert [bool(x.final) for x in _commands(w, step)] == [True]


def test_a_settled_step_and_a_step_of_somebody_else(closed):
    w = closed
    step = str(uuid.uuid4())
    assert w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1,
                     location_id=999999).status_code == 404
    assert _drop(w, w.boris, step).status_code == 404 and _row(w, step).dropped_at is None
    line, other = _line(w, "DR-D"), str(uuid.uuid4())
    assert w.api.cmd("receive", w.anna, step_id=other, inbound_line_id=line, qty=1, location_id=w.dock).status_code == 200
    assert _drop(w, w.boris, other).status_code == 404
    assert _settle(w.ac_anna, _row(w, step).id, "ručne").status_code == 303
    assert _drop(w, w.anna, step).json()["status"] == "settled"
    assert _row(w, step).dropped_at is not None and "ručne" in _tr(w, step)    # the office looks at it again (v23 B1)
    for bad in ("DROP TABLE", "x" * 41):
        assert _drop(w, w.anna, str(uuid.uuid4()), command=bad).json()["error"] == "invalid_value"


def _mailed(w, known=()):
    with w.db.connect() as c:
        return {k for _, k, _ in alerts.due(c, w.wh, datetime.now(timezone.utc), ("refused",), known=known, limit=None)}


def test_a_step_dropped_after_the_office_settled_it_waits_for_the_office_again(closed):
    """Review v23 B1: the worker may have taken the goods back by the old instruction, only the office can put it right. It
    sees its own note, is mailed once more, and the drop told again does not bring back what it settled the second time."""
    w = closed
    step = str(uuid.uuid4())
    assert w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1,
                     location_id=999999).status_code in (404, 409)
    rid, before = _row(w, step).id, w.stock(w.dock, w.x)[0]
    known = _mailed(w)
    assert f"refused:{rid}" in known and "pred zahodením" not in _tr(w, step)
    assert _settle(w.ac_anna, rid, "zapísané rukou").status_code == 303 and _tr(w, step) is None

    assert _drop(w, w.anna, step).json()["status"] == "settled"
    tr = _tr(w, step)
    for text in ("Zahodený na čítačke", "pred zahodením: zapísané rukou (Anna z A)", "Vybaviť"):
        assert text in tr, (text, tr)
    assert _tr(w, step, "settled") is None
    assert _mailed(w, known) == {f"refused_again:{rid}"}

    assert _settle(w.ac_anna, rid, "tovar je späť").status_code == 303
    assert _drop(w, w.anna, step).json()["status"] == "settled"
    assert _tr(w, step) is None and "tovar je späť" in _tr(w, step, "settled")
    r = _late_receive(w, step=step)[1]                                          # still never written
    assert (r.json()["error"], w.stock(w.dock, w.x)[0]) == ("step_settled", before)


def test_a_settled_step_only_cleared_from_the_scanner_stays_settled(closed):
    """Capability review 419: the scanner never told the worker to take the goods back, only that the office has settled the
    step (told_settled). Clearing it from the list is no work for the office. Before the settling the word changes nothing."""
    w = closed
    steps = [str(uuid.uuid4()) for _ in range(3)]
    for step in steps:
        assert w.api.cmd("receive", w.anna, step_id=step, client_time=_ago(hours=1), inbound_line_id=w.line_a, qty=1,
                         location_id=999999).status_code in (404, 409)
    known, (cleared, moved, open_) = _mailed(w), steps
    for step in (cleared, moved):
        assert _settle(w.ac_anna, _row(w, step).id, "zapísané rukou").status_code == 303

    for _ in range(2):                                                          # told twice
        assert _drop(w, w.anna, cleared, told_settled=True).json()["status"] == "settled"
    assert _row(w, cleared).dropped_at is not None and _tr(w, cleared) is None
    assert "zapísané rukou" in _tr(w, cleared, "settled")
    assert _drop(w, w.anna, moved).json()["status"] == "settled" and "Vybaviť" in _tr(w, moved)
    assert _drop(w, w.anna, open_, told_settled=True).json()["status"] == "dropped" and "Vybaviť" in _tr(w, open_)
    assert _mailed(w, known) == {f"refused_again:{_row(w, moved).id}"}
