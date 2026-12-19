"""Findings Q1–Q8 (docs/decisions.md; fourth code review of the published code) — regression tests. Both dialects,
checker after the module.

Q1: a young replanning request lost to re-allocation — the released order got a shortage, the checker stayed silent.
Q2: the checker reported an allocated line without an allocation for a cancel_pending order.
Q3: a cancel did not re-allocate — the released goods were taken by anyone out of priority order.
Q4–Q8: tracking number shape, empty barcodes, responses to a bad body, environment variable limits, large body
    only with a user or ERP token.
"""
from decimal import Decimal

import pytest

from stowmesh.core import DomainError
from stowmesh.dispatch import tracking_numbers
from stowmesh.invariants import check
from tests.test_review_v6 import (_clean, _item, _loc, _open_allocs, _order, _q, _status, _task,
                                  api)  # noqa: F401 — fixture
from tests.test_review_v8 import _barcodes, _login_role

S = "stowmesh"


# ------------------------------------------------------------------ Q1, Q3: replanning and cancel before re-allocation

def test_Q1_young_replan_wins_over_refill(world):
    """Released order A awaits replanning (request younger than 2 min), cancelling C frees goods: they go to
    A, not unreleased S (previously S, and A ended with a permanent shortage, the checker stayed silent)."""
    w = world
    _item(w, "V9Q1")
    L, M = _loc(w, "V9Q1-01", 10), _loc(w, "V9Q1-02", 20)
    w.received_stock("V9Q1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V9Q1", 2)], priority=50)
    ox, (lx,), _ = _order(w, [("1", "V9Q1", 2)])
    w.received_stock("V9Q1", 2, to=M)
    oc, _, _ = _order(w, [("1", "V9Q1", 2)], release=False)
    os_, _, _ = _order(w, [("1", "V9Q1", 2)], release=False, priority=10)
    assert (_status(w, "outbound_order", oc), _status(w, "outbound_order", os_)) == ("allocated", "short")
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, lx), location_id=L)["replans"]
    r = w.do("cancel_order", order_id=oc, reason="storno")
    # S1 (test_review_v10): re-allocation after a cancel processes the request at once, without waiting for the planner
    assert r["refilled"] == [] and _status(w, "outbound_order", os_) == "short"
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    for oid in (oa, ox, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Q3_cancel_refills_by_priority(world):
    """A cancel right after the step offers the freed goods to short orders in priority order (previously it waited for
    the planner and anyone took them)."""
    w = world
    iid = _item(w, "V9Q3")
    L = _loc(w, "V9Q3-01", 10)
    w.received_stock("V9Q3", 2, to=L)
    oc, _, _ = _order(w, [("1", "V9Q3", 2)], release=False)
    low, _, _ = _order(w, [("1", "V9Q3", 2)], release=False, priority=10)
    high, _, _ = _order(w, [("1", "V9Q3", 2)], release=False, priority=54)
    r = w.do("cancel_order", order_id=oc, reason="storno")
    assert r["refilled"] == [{"order_id": high, "status": "allocated"}]
    assert (_status(w, "outbound_order", high), _status(w, "outbound_order", low)) == ("allocated", "short")
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (low, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ Q2: checker on cancel_pending

def test_Q2_cancel_pending_line_is_not_reported(world):
    """Cancel of a partially picked order: an allocated line without an allocation awaits the return of goods from the
    parcel — the checker does not report it (previously 12_line_status_qty until unpick)."""
    w = world
    iid = _item(w, "V9Q2")
    L = _loc(w, "V9Q2-01", 10)
    w.received_stock("V9Q2", 3, to=L)
    oid, (line,), pid = _order(w, [("1", "V9Q2", 3)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    assert w.do("cancel_order", order_id=oid, reason="storno")["status"] == "cancel_pending"
    assert _status(w, "outbound_line", line) == "allocated"
    with w.db.connect() as c:
        assert "12_line_status_qty" not in check(c)
    w.do("unpick", parcel_id=pid, item_id=iid, qty=1, location_id=L)
    assert _status(w, "outbound_order", oid) == "cancelled"
    _clean(w)


# ------------------------------------------------------------------ Q4, Q5: ERP and warehouse input

def test_Q4_tracking_shape_in_domain():
    """Parcel key only as a plain positive integer; two keys of the same parcel and non-printable characters = error
    (previously "05" and "5" silently the same parcel, "1_0" parcel 10, \\n and U+202E into documents)."""
    assert tracking_numbers({"5": "A1", 7: " B2 "}) == {5: "A1", 7: "B2"}
    for bad in ({"05": "A"}, {" 5": "A"}, {"+5": "A"}, {"5.0": "A"}, {"1_0": "A"}, {"-5": "A"}, {"0": "A"},
                {-5: "A"}, {True: "A"}, {"5": "A", 5: "B"}, {"5": "A\nB"}, {"5": "A\tB"}, {"5": "\u202eAB"},
                {"5": "A\U0001F600"}):
        with pytest.raises(DomainError) as e:
            tracking_numbers(bad)
        assert e.value.code == "invalid_value", bad


def test_Q4_tracking_shape_over_http(world, api):
    """Same over HTTP: a bad key and a negative parcel = 422 (previously "05" passed and a negative one gave 409)."""
    w = world
    _item(w, "V9Q4")
    L = _loc(w, "V9Q4-01", 10)
    w.received_stock("V9Q4", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V9Q4", 1)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    packer = _login_role(w, api, "v9-balic", "packer", "RF-V9Q4")
    for bad in ({"0" + str(pid): "DPD"}, {"-1": "DPD"}, {str(pid): "DPD\u202e1"}, {"1_0": "DPD"}):
        r = api.cmd("ship_order", packer, order_id=oid, tracking=bad)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (bad, r.text)
    r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "DPD-Q4"})
    assert r.status_code == 200 and r.json()["status"] == "shipped", r.text
    assert _q(w, f"SELECT tracking_no FROM {S}.parcel WHERE id = %(p)s", p=pid)[0].tracking_no == "DPD-Q4"
    _clean(w)


def test_Q5_blank_barcode_is_skipped(world):
    """An empty text in the barcode list is a bad code: skipped and returned, the item codes remain (previously [""]
    deleted all codes without skipped_barcodes). An empty list still means "no codes"."""
    from tests.test_review_v6 import _erp
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V9Q5", 1, {"sku": "V9Q5", "name": "Kód", "barcodes": ["8590000950001"]})
    iid = r["result"]["item_id"]
    for v, bad in ((2, [""]), (3, ["   "])):
        r = send("item", "upsert", "V9Q5", v, {"sku": "V9Q5", "name": "Kód", "barcodes": bad})
        assert r["status"] == "applied" and r["result"]["skipped_barcodes"] == [""], r
        assert _barcodes(w, iid) == ["8590000950001"]
    r = send("item", "upsert", "V9Q5", 4, {"sku": "V9Q5", "name": "Kód", "barcodes": ["", "8590000950002"]})
    assert r["result"]["skipped_barcodes"] == [""] and _barcodes(w, iid) == ["8590000950002"]
    r = send("item", "upsert", "V9Q5", 5, {"sku": "V9Q5", "name": "Kód", "barcodes": []})
    assert _barcodes(w, iid) == []
    _clean(w)


# ------------------------------------------------------------------ Q6, Q7, Q8: bad body responses, startup, large body

def _deep(n):
    return '{"a":' * n + "1" + "}" * n


def test_Q6_same_answer_for_same_bad_input(world, api):
    """The same input = the same response with and without escapes: 63 nested objects in payload pass, 64 is
    invalid_value (previously bad_payload without escape, 63 = 422 with it; InputGuard counted from the body root)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    for n, ok in ((63, True), (64, False)):
        answers = set()
        for k, name in enumerate(("Kód", "K\\ud83d\\ude00d")):
            body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V9Q6-%d-%d","erp_version":1,'
                    '"payload":{"sku":"V9Q6","name":"%s","x":%s}}') % (n, k, name, _deep(n))
            r = api.client.post("/v1/inbox", content=body, headers=head)
            answers.add((r.status_code, r.json().get("error")))
        assert len(answers) == 1, (n, answers)
        status, error = answers.pop()
        assert (status < 400) == ok and (ok or error == "invalid_value"), (n, status, error)
    _clean(world)


def test_Q6_unreadable_body_is_422(api):
    """A body that is not UTF-8 = 422 invalid_request with a Slovak message (previously 400 with an English one)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    body = b'{"doc_kind":"item","action":"upsert","erp_doc_id":"V9Q6\xe9","erp_version":1,"payload":{}}'
    r = api.client.post("/v1/inbox", content=body, headers=head)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), r.text[:200]
    assert "The request body" in r.json()["message"]
    # S4 (test_review_v10): an extremely nested body = invalid_value like any too-deep one


def test_Q7_environment_bounds(world, monkeypatch):
    """A session shorter than 1 min and a planner interval under 1 s stop startup (previously the session expired right
    after login and the planner ran without pause)."""
    from stowmesh.api import create_app
    for name, bad in (("STOWMESH_SESSION_HOURS", "0"), ("STOWMESH_SESSION_HOURS", "0.001"),
                      ("STOWMESH_TICK_SECONDS", "1e-9"), ("STOWMESH_TICK_SECONDS", "0.5")):
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError):
            create_app(world.db)
        monkeypatch.delenv(name)
    monkeypatch.setenv("STOWMESH_SESSION_HOURS", "0.02")
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", "0")
    assert create_app(world.db).state.session_hours == 0.02


def test_Q7_bad_tick_does_not_break_other_subcommands(monkeypatch):
    """A bad STOWMESH_TICK_SECONDS value does not break revoke, pin or device (previously int() at parser build)."""
    import sys
    import stowmesh.api.__main__ as cli
    closed = []

    class FakeDb:
        def close(self):
            closed.append(True)
    monkeypatch.setattr(cli, "database", lambda serve=True: FakeDb())
    monkeypatch.setattr(cli.auth, "revoke_device", lambda db, code: 0)
    for bad in ("30.5", "inf"):
        monkeypatch.setenv("STOWMESH_TICK_SECONDS", bad)
        monkeypatch.setattr(sys, "argv", ["stowmesh.api", "revoke", "RF-Q7"])
        cli.main()
    assert closed == [True, True]


def test_Q8_big_body_needs_login(api, monkeypatch):
    """A body over 64 KB with a scanner token without login = 403 before the body is parsed (previously a 12 MB body was
    parsed whole); with login it proceeds."""
    import stowmesh.api.errors as errors
    seen, real = [], errors._off_loop

    async def spy(fn, *args):
        seen.append(fn.__name__)
        return await real(fn, *args)
    monkeypatch.setattr(errors, "_off_loop", spy)
    body = '{"login": "jano", "pin": "123456", "x": "\\ud83d\\ude00%s"}' % ("y" * 70_000)
    r = api.client.post("/v1/auth/login", content=body,
                        headers={"Authorization": f"Bearer {api.rf2}", "Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"]) == (403, "login_required") and not seen, r.text[:200]
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.post("/v1/commands/upsert_issue_reason", content=body,
                        headers={"Authorization": f"Bearer {office}", "Content-Type": "application/json"})
    assert r.status_code == 422 and seen == ["_body_problem"], r.text[:200]
