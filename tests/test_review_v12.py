"""Findings H1–H5 (docs/decisions.md; seventh code review of the published code) — regression tests. Both dialects,
checker after the module.

H1: the plan of a new version took released goods even for an unreleased order — it kept them ahead of a released order
    with a competing replan request (Q1) and ahead of a short order with higher priority (S5).
H2: a valid but too deep body was still fully parsed by the check.
H3: a Content-Type with a Unicode space (\\xa0) bypassed the body check, although FastAPI read the body as JSON.
H4: 0.<400 zeros>1 turned into 0 and silently disabled the limit or the scheduler; serve --tick-seconds took a float.
H5: a typo in STOWMESH_POOL_SIZE also blocked revoke (_near_first: test in test_space.py).
"""
import json

from decimal import Decimal

from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _status
from tests.test_review_v10 import _alloc, _replan
from tests.test_review_v11 import _lines


# ------------------------------------------------------------------ H1: version goods only for a released order

def test_H1_unreleased_version_yields_to_contesting_replan(world):
    """Released A (priority 50) lost goods on L (request expired). Unreleased C (priority 5) holds X on M
    and the ERP replaces its line 1 with line 3. A's request gets M (A stays released without shortage) and C is
    topped up with goods on L that A let go (before, C kept M, A ended with shortage 2 and the ERP got pick.confirmed
    with an undelivered line)."""
    w = world
    iid = _item(w, "V12H1")
    L, M = _loc(w, "V12H1-01", 10), _loc(w, "V12H1-02", 20)
    w.received_stock("V12H1", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V12H1", 2)], priority=50)
    w.received_stock("V12H1", 2, to=M)
    oc, _, _ = _order(w, [("1", "V12H1", 2)], release=False, priority=5)
    assert _status(w, "outbound_order", oc) == "allocated"
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V12H1", 2)])
    assert r["refilled"] == [{"order_id": oc, "status": "allocated"}], r
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, la)] == [M]            # A got M, stayed released
    assert _status(w, "outbound_order", oa) == "released"
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(2), Decimal(2)) and w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_H1_unreleased_version_yields_to_higher_priority(world):
    """Unreleased C (priority 10) holds X; a short order with priority 90 waits. A new version of C (line 1 -> line 3)
    releases goods to the order with higher priority (S5), C stays short (before, C kept them)."""
    w = world
    iid = _item(w, "V12H1P")
    L = _loc(w, "V12H1P-01", 10)
    w.received_stock("V12H1P", 2, to=L)
    oc, _, _ = _order(w, [("1", "V12H1P", 2)], release=False, priority=10)
    high, _, _ = _order(w, [("1", "V12H1P", 2)], release=False, priority=90)
    assert _status(w, "outbound_order", high) == "short"
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V12H1P", 2)])
    assert r["status"] == "short", r
    assert _status(w, "outbound_order", high) == "allocated"
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("short", 0, 0)}
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oc, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ H2, H3: body check

def test_H2_deep_valid_body_not_parsed(monkeypatch):
    """A valid but too deep body without suspicious text: depth without json.loads (before, a 6 MB body took 260 ms,
    of which the C test 77 ms). Odd quotes or mismatched brackets are not JSON — parsing decides those."""
    from stowmesh.api import errors
    real = json.loads
    calls = []

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(errors.json, "loads", spy)
    deep = f"The data is nested deeper than {errors.MAX_DEPTH} levels"
    body = ('{"a":[' + ",".join(["{}"] * 100_000) + '],"b":' + "[" * 70 + "]" * 70 + "}").encode()
    assert errors._needs_check(body) == (False, True) and not errors._depth_ok(body)
    assert errors._body_problem(body, False) == deep and calls == []
    for bad in (b'{"a":"' + b"[" * 70 + b"]" * 70 + b"}", b'{"a":' + b"[" * 70 + b"]" * 69 + b"}"):
        assert errors._body_problem(bad, False) is None and calls, bad[:40]
        calls.clear()


def _guarded_app():
    """App with InputGuard called directly via ASGI — TestClient would re-encode the header bytes to UTF-8."""
    import anyio
    from fastapi import FastAPI
    from stowmesh.api import errors
    app = FastAPI()
    app.add_middleware(errors.InputGuard)

    @app.post("/x")
    def x(body: dict):
        return {"ok": True}

    def post(body, content_type):
        data = body.encode()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": "/x", "raw_path": b"/x", "query_string": b"", "root_path": "", "server": ("t", 80),
                 "client": ("c", 1), "headers": [(b"content-type", content_type),
                                                 (b"content-length", str(len(data)).encode())]}
        sent, out = [], {}

        async def receive():
            if sent:
                await anyio.sleep_forever()
            sent.append(1)
            return {"type": "http.request", "body": data, "more_body": False}

        async def send(m):
            if m["type"] == "http.response.start":
                out["status"] = m["status"]
            elif m["type"] == "http.response.body":
                out["body"] = out.get("body", b"") + m.get("body", b"")

        async def run():
            await app(scope, receive, send)
        anyio.run(run)
        return out["status"], json.loads(out["body"])
    return post


def test_H3_unicode_space_in_content_type(monkeypatch):
    """Content-Type with \\xa0 or \\x85 (h11 lets them through, FastAPI strips them via email.message and parses
    the body as JSON) does not bypass the body check: deep body and \\u0000 = 422 invalid_value (before: endpoint)."""
    from tests.test_review_v10 import _deep
    from stowmesh.api.errors import _json_body
    post = _guarded_app()
    variants = (b"application/json\xa0", b"\xa0application/json", b"APPLICATION/JSON\xa0; charset=utf-8",
                b"application/json\x85", b"application/problem+json\xa0")
    for head in variants:
        assert _json_body({"headers": [(b"content-type", head)]}), head
        for body in ('{"a":%s}' % _deep(70), '{"a":"x\\u0000"}'):
            status, data = post(body, head)
            assert (status, data.get("error")) == (422, "invalid_value"), (head, data)
        assert post('{"a":1}', head) == (200, {"ok": True}), head     # FastAPI really reads it as JSON
    for head in (b"text/plain", b"application/jsonx", b"application", b"application/json/x"):
        assert not _json_body({"headers": [(b"content-type", head)]}), head


# ------------------------------------------------------------------ H4, H5: environment variables and CLI

def test_H4_underflow_to_zero_is_error(world, monkeypatch):
    """0.<400 zeros>1 and Fraction(1, 10**400) turn into 0 as float — an error, not a silently disabled idle limit
    or scheduler. A real zero stays allowed."""
    from fractions import Fraction
    import pytest
    from stowmesh.api import create_app
    tiny = "0." + "0" * 400 + "1"
    for name in ("STOWMESH_IDLE_MINUTES", "STOWMESH_TICK_SECONDS"):
        monkeypatch.setenv(name, tiny)
        with pytest.raises(ValueError, match="too small"):
            create_app(world.db)
        monkeypatch.setenv(name, "0.000")
        create_app(world.db)
        monkeypatch.delenv(name)
    with pytest.raises(ValueError, match="^tick_seconds = .*too small"):
        create_app(world.db, tick_seconds=Fraction(1, 10 ** 400))
    with pytest.raises(ValueError, match="^idle_minutes = .*too small"):
        create_app(world.db, idle_minutes=tiny)
    assert create_app(world.db, idle_minutes=Fraction(0)).state.idle_minutes == 0


def test_H4_cli_tick_seconds_checked_like_variable(monkeypatch):
    """serve --tick-seconds passes text to create_app: 1e-400, -0, 0e5, 1_0 and " 7 " are errors (before, argparse
    accepted them as float and 1e-400 silently disabled the scheduler)."""
    import sys
    import pytest
    import stowmesh.api.__main__ as cli
    seen = []

    class FakeDb:
        def close(self):
            pass
    monkeypatch.setattr(cli, "database", lambda serve=True: FakeDb())
    monkeypatch.setattr("stowmesh.schema_state.missing", lambda db: [])        # no database: nothing to compare
    monkeypatch.setitem(sys.modules, "uvicorn", type(sys)("uvicorn"))
    sys.modules["uvicorn"].run = lambda app, **kw: seen.append(app.state)

    def run(tick):
        monkeypatch.setattr(sys, "argv", ["stowmesh.api", "serve", "--tick-seconds", tick])
        cli.main()
    for bad in ("1e-400", "-0", "0e5", "1_0", " 7 "):
        with pytest.raises(ValueError, match="^tick_seconds"):
            run(bad)
    assert not seen
    run("7")
    run("0")
    assert len(seen) == 2


def test_H5_bad_pool_size_does_not_block_revoke(monkeypatch):
    """A typo in STOWMESH_POOL_SIZE does not block revoke or device — only serve reads the variable."""
    import sys
    import pytest
    import stowmesh.api.__main__ as cli
    made = []

    class FakeDb:
        def __init__(self, *a, pool_size, **kw):
            made.append(pool_size)

        def close(self):
            pass
    monkeypatch.setattr(cli, "Database", FakeDb)
    monkeypatch.setattr(cli.auth, "revoke_device", lambda db, code: 0)
    for k in ("DIALECT", "HOST", "PORT", "USER", "PASSWORD", "NAME"):
        monkeypatch.setenv(f"STOWMESH_DB_{k}", "x")
    monkeypatch.setenv("STOWMESH_POOL_SIZE", "2O")
    monkeypatch.setattr(sys, "argv", ["stowmesh.api", "revoke", "RF-H5"])
    cli.main()
    assert made == [2]
    monkeypatch.setattr(sys, "argv", ["stowmesh.api", "serve"])
    with pytest.raises(ValueError, match="STOWMESH_POOL_SIZE = '2O'"):
        cli.main()
