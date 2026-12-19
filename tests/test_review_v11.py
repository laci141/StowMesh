"""Findings T1–T6 (docs/decisions.md; sixth code review of the published code) — regression tests. Both dialects,
checker after the module.

T1: the body depth check sent every body with more than 66 brackets through json.loads and a Python traversal.
T2: a new version of a released order did not see the goods it had just freed — the line stayed short for good.
T3: re-allocation of one item allocated the whole order, including an item with a competing request.
T4: a new version cancelled replanning requests line by line (two concurrent versions deadlocked).
T5: environment variables accepted 1e-400, -0, 1e3 … and a huge parameter gave an English error.
T6: error table in docs/http-api.md, Content-Type in the body check, duplicate error reporting in the planner.
"""
import json
import random

from decimal import Decimal

from stowmesh.core import MAX_DEPTH, bad_text
from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status, api  # noqa: F401
from tests.test_review_v10 import _alloc, _deep, _replan

S = "stowmesh"


def _lines(w, order_id):
    """{erp_line_id: (state, allocated, undelivered)}"""
    return {r.erp_line_id: (r.status, r.qty_allocated, r.qty_short) for r in _q(
        w, f"SELECT erp_line_id, status, qty_allocated, qty_short FROM {S}.outbound_line WHERE order_id = %(o)s",
        o=order_id)}


# ------------------------------------------------------------------ T2: new version of a released order

def test_T2_released_order_new_line_gets_own_stock(world):
    """Released order C: the ERP replaces line 1 (X, 2 pcs) with line 3 (X, 2 pcs). Line 3 gets the goods C has
    just let go — even when a short order with higher priority waits (previously line 3 stayed short 2 and C went to
    the ERP as picked with a shortage)."""
    w = world
    iid = _item(w, "V11T2")
    L = _loc(w, "V11T2-01", 10)
    w.received_stock("V11T2", 2, to=L)
    oc, _, _ = _order(w, [("1", "V11T2", 2)])
    high, _, _ = _order(w, [("1", "V11T2", 2)], release=False, priority=90)
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V11T2", 2)])
    assert r["status"] == "released" and r["refilled"] == [], r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    assert _status(w, "outbound_order", high) == "short"
    for oid in (oc, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_T2_released_order_moves_qty_between_lines(world):
    """Moving quantity between lines of the same item (3 + 1 → 1 + 3): both lines fully allocated, nothing
    undelivered (previously line 2 short 2 although 2 pcs lay free)."""
    w = world
    iid = _item(w, "V11T2B")
    L = _loc(w, "V11T2B-01", 10)
    w.received_stock("V11T2B", 4, to=L)
    oc, _, _ = _order(w, [("1", "V11T2B", 3), ("2", "V11T2B", 1)])
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2,
             lines=[("1", "V11T2B", 1), ("2", "V11T2B", 3)])
    assert r["status"] == "released", r
    assert _lines(w, oc) == {"1": ("allocated", 1, 0), "2": ("allocated", 3, 0)}
    assert w.stock(L, iid) == (Decimal(4), Decimal(4))
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T5: strict environment variables

def test_T5_strict_environment_numbers(world, monkeypatch):
    """1e-400 and -0 no longer silently disable the idle limit; 1e3, 1_000, spaces, sign, other digits and True are
    an error; a huge parameter has a Slovak message; same for STOWMESH_POOL_SIZE."""
    import pytest
    from stowmesh.api import create_app
    from stowmesh.api.__main__ import database
    for raw in ("1e-400", "-0", "1e3", "1_000", " 5 ", "+5", "٥", "５", "inf", "nan", ""):
        monkeypatch.setenv("STOWMESH_IDLE_MINUTES", raw)
        with pytest.raises(ValueError, match="must be a number"):
            create_app(world.db)
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "45")
    assert create_app(world.db).state.idle_minutes == 45
    monkeypatch.delenv("STOWMESH_IDLE_MINUTES")
    with pytest.raises(ValueError, match="must be a number"):
        create_app(world.db, idle_minutes=True)
    with pytest.raises(ValueError, match="^idle_minutes = 1000.*too large"):
        create_app(world.db, idle_minutes=10 ** 400)
    monkeypatch.setenv("STOWMESH_POOL_SIZE", "1e3")
    with pytest.raises(ValueError, match="STOWMESH_POOL_SIZE = '1e3': must be a number"):
        database()


def test_T6_tick_reports_failed_replan_once(world, monkeypatch):
    """A process_replan error already logged by the planner in the request pass is not logged again in re-allocation."""
    import stowmesh.domain as domain
    from stowmesh.core import DomainError
    w = world
    iid = _item(w, "V11T6")
    L, M = _loc(w, "V11T6-01", 10), _loc(w, "V11T6-02", 20)
    w.received_stock("V11T6", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V11T6", 2)])
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    with w.deferred_replans():
        w.received_stock("V11T6", 2, to=M)
    real = domain.run

    def failing(db, ctx, command, **kw):
        if command == "process_replan":
            raise DomainError("bad_state", "skúška")
        return real(db, ctx, command, **kw)
    monkeypatch.setattr(domain, "run", failing)
    errors = [{"step": "process_replan", "id": rid, "code": "bad_state", "message": "skúška"}]
    domain._contesting_replans(w.db, w.boss_ctx, w.wh, {iid}, errors)
    assert len(errors) == 1, errors
    errors = []
    domain._contesting_replans(w.db, w.boss_ctx, w.wh, {iid}, errors)
    assert [x["id"] for x in errors] == [rid]
    monkeypatch.undo()
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    w.do("cancel_order", order_id=oa, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T3, T4: re-allocation and request cancellation

def test_T3_refill_takes_only_its_items(world):
    """Released order A has a competing request for item Y and Y lies free. Receipt of item X re-allocates
    order S only in X — Y stays for request A (previously S also took Y and A ended short 2)."""
    w = world
    _item(w, "V11T3X")
    iy = _item(w, "V11T3Y")
    L, M, N = _loc(w, "V11T3-01", 10), _loc(w, "V11T3-02", 20), _loc(w, "V11T3-03", 30)
    w.received_stock("V11T3Y", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V11T3Y", 2)])
    os_, (sx, sy), _ = _order(w, [("1", "V11T3X", 1), ("2", "V11T3Y", 2)], release=False, priority=90)
    rid = _replan(w, L, iy, _alloc(w, la), "expired")
    with w.deferred_replans():
        assert w.received_stock("V11T3Y", 2, to=M)["refilled"] == []      # Y waits for request A
        r = w.received_stock("V11T3X", 1, to=N)
    assert r["refilled"] == [{"order_id": os_, "status": "short"}], r
    assert _status(w, "outbound_line", sx) == "allocated" and _status(w, "outbound_line", sy) == "short"
    assert w.stock(M, iy) == (Decimal(2), Decimal(0))
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_T4_version_cancels_replans_once(world, monkeypatch):
    """A new version cancelling two lines with requests cancels the requests in one call with locks in id order
    (previously line by line — two concurrent versions deadlocked, 40P01)."""
    import stowmesh.orders as orders
    w = world
    ia, ib = _item(w, "V11T4A"), _item(w, "V11T4B")
    L = _loc(w, "V11T4-01", 10)
    w.received_stock("V11T4A", 1, to=L)
    w.received_stock("V11T4B", 1, to=L)
    oc, (l1, l2), _ = _order(w, [("1", "V11T4A", 1), ("2", "V11T4B", 1)])
    r1 = _replan(w, L, ia, _alloc(w, l1), "expired")
    r2 = _replan(w, L, ib, _alloc(w, l2), "expired")
    calls, real = [], orders.cancel_replans

    def spy(c, ctx, alloc_ids, reason):
        calls.append(sorted(alloc_ids))
        return real(c, ctx, alloc_ids, reason)
    monkeypatch.setattr(orders, "cancel_replans", spy)
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V11T4A", 1)])
    assert len(calls) == 1 and len(calls[0]) == 2, calls
    assert (_status(w, "replan_request", r1), _status(w, "replan_request", r2)) == ("cancelled", "cancelled")
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T1: body depth in C

def _reference(body):
    """The previous check (json.loads + full bad_text traversal)."""
    try:
        return bad_text(json.loads(body), MAX_DEPTH + 1)
    except ValueError:
        return None
    except RecursionError:
        return f"The data is nested deeper than {MAX_DEPTH} levels"


def _guard(body):
    """What InputGuard decides: cheap tests in the loop, _body_problem on suspicion."""
    from stowmesh.api import errors
    text, deep = errors._needs_check(body)
    if text or (deep and not errors._depth_ok(body)):
        return errors._body_problem(body, text)
    return None


def _random_body(rnd):
    """A body at the depth limit: strings with brackets, quotes and backslashes, sometimes an escaped NUL or
    a surrogate half, sometimes malformed."""
    plain = ['"a"', '"[["', '"\\\\"', '"\\"[{"', '"x\\\\\\"]"', '1', 'null', '"\\u0022["', '"}}}"']
    text = ['"\\u0000"', '"\\ud83d"', '"\\ud83d\\ude00"', '"\\\\u0000"']
    target = rnd.randint(60, 70)

    def value(d):
        if d >= target:
            return rnd.choice(plain + text if rnd.random() < 0.1 else plain)
        if rnd.random() < 0.003:
            return rnd.choice(text)
        kids = [value(d + 1)] + [rnd.choice(plain) if rnd.random() < 0.9 else value(d + 3)
                                 for _ in range(rnd.randint(0, 1))]
        rnd.shuffle(kids)
        if rnd.random() < 0.5:
            return "[" + ",".join(kids) + "]"
        keys = rnd.sample(plain[:5], len(kids))
        return "{" + ",".join(f"{k}:{v}" for k, v in zip(keys, kids)) + "}"
    s = value(0)
    for _ in range(rnd.choice((0, 0, 0, 1, 2))):
        i = rnd.randrange(max(len(s), 1))
        s = s[:i] + rnd.choice(['"', "\\", "[", "]", "}", "{", ""]) + s[i + 1:]
    return s.encode()


def test_T1_depth_test_matches_full_check():
    """The fast depth test gives the same answer as json.loads + bad_text on 3 000 random bodies at the limit."""
    rnd = random.Random(11)
    seen = set()
    deep = f"The data is nested deeper than {MAX_DEPTH} levels"
    for _ in range(3000):
        body = _random_body(rnd)
        expected = _reference(body)
        got = _guard(body)
        try:
            json.loads(body)
        except ValueError:                   # H2: an invalid deep body without suspicious text may also get depth
            assert got in (expected, deep), body[:300]
            continue
        assert got == expected, body[:300]
        seen.add(expected)
    assert len(seen) == 4                    # the trial covers all responses: OK, NUL, surrogate half, depth


def test_T1_shallow_body_without_python_walk(monkeypatch):
    """A shallow body with a million brackets: no json.loads, no bad_text pass (previously 4.5 MB `{}` = 1.5 s CPU)."""
    from stowmesh.api import errors

    def boom(*a, **k):
        raise AssertionError("pomalá cesta")
    monkeypatch.setattr(errors, "bad_text", boom)
    monkeypatch.setattr(errors.json, "loads", boom)
    body = b"[" + b",".join([b'{"a":["[x]",{"b":"\\\\"}]}'] * 200_000) + b"]"
    assert errors._needs_check(body) == (False, True)
    assert errors._body_problem(body, False) is None


def test_T1_small_body_checked_in_loop(monkeypatch):
    """A body up to 1 MB with many brackets is measured in the loop without a thread; only a deep body gets a thread."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import stowmesh.api.errors as errors
    seen, real = [], errors._off_loop

    async def spy(fn, *args):
        seen.append(fn.__name__)
        return await real(fn, *args)
    monkeypatch.setattr(errors, "_off_loop", spy)
    app = FastAPI()
    app.add_middleware(errors.InputGuard)

    @app.post("/x")
    def x():
        return {}
    client = TestClient(app)
    head = {"Content-Type": "application/json"}
    r = client.post("/x", content="[" + ",".join(['{"a":[1]}'] * 20_000) + "]", headers=head)
    assert r.status_code == 200 and seen == []
    r = client.post("/x", content=_deep(70), headers=head)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value") and seen == ["_body_problem"]


def test_T1_duplicate_key_does_not_hide_depth(monkeypatch):
    """A deep value of a duplicate key (json.loads drops it) is a deep body with and without escapes."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import stowmesh.api.errors as errors
    app = FastAPI()
    app.add_middleware(errors.InputGuard)

    @app.post("/x")
    def x():
        return {}
    client = TestClient(app)
    for name in ("a", "\\u00e9", "\\ud83d\\ude00"):
        body = '{"k": %s, "k": "%s"}' % (_deep(70), name)
        r = client.post("/x", content=body, headers={"Content-Type": "application/json"})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (name, r.text[:200])


def test_T1_T6_non_json_body_not_checked(world, api):
    """A body with Content-Type text/plain: shallow and deep get the same response from the endpoint (previously
    shallow invalid_request and deep invalid_value)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "text/plain"}
    codes = set()
    for x in ("1", _deep(80)):
        body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V11T1","erp_version":1,'
                '"payload":{"sku":"V11T1","name":"N","x":%s}}') % x
        r = api.client.post("/v1/inbox", content=body, headers=head)
        codes.add((r.status_code, r.json()["error"]))
    assert codes == {(422, "invalid_request")}, codes
    _clean(world)
