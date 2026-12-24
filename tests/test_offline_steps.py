"""B2 offline (design 20, 4.3): a step from the queue of a device without the network comes late, with the time of its
scan. The server keeps the time within (start of the session, now], and a late count is not compared with the stock
after movements that came meanwhile — the item is counted again (as Z20)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import counting
from stowmesh.core import NOW
from stowmesh.domain import Ctx, _insert, run

from tests.test_review_v4e import _loc, _stock_id

S = "stowmesh"


def _utc(t):
    return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def _now(w):
    with w.db.connect() as c:
        return _utc(c.scalar(f"SELECT {NOW[c.dialect]}"))


def _late(w, t, session_id=None):
    return Ctx(user_id=w.worker, device_id=w.device, session_id=session_id, client_step_id=uuid.uuid4(), client_time=t)


@pytest.fixture
def late(monkeypatch):
    monkeypatch.setattr(counting, "LATE_S", 0)      # every step with a time counts as late, no waiting in the test


def test_a_late_count_after_a_movement_is_counted_again(world, late):
    w = world
    loc, other = _loc(w, "OF-01"), _loc(w, "OF-02")
    w.received_stock("Y200", 10, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    scanned = _now(w)                                                   # the counter counts 10 offline ...
    w.do("putaway", stock_id=_stock_id(w, loc, w.y), to_location_id=other, qty=3)   # ... someone moves 3 online
    r = run(w.db, _late(w, scanned), "count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=10)
    assert r["needs_recount"] is True                                   # not a surplus against the 7 left
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=7, mode="recount")
    assert w.do("finish_location", count_id=cid, location_id=loc)["changes"] == []


def test_a_late_count_without_a_movement_stays(world, late):
    w = world
    loc = _loc(w, "OF-03")
    w.received_stock("Y200", 10, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    r = run(w.db, _late(w, _now(w)), "count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=10)
    assert (r["needs_recount"], float(r["qty_counted"])) == (False, 10)
    assert w.do("finish_location", count_id=cid, location_id=loc)["changes"] == []


def test_the_time_of_a_step_is_kept_within_the_session(world):
    w = world
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.work_session SET ended_at = {NOW[c.dialect]} WHERE device_id = %(d)s AND ended_at IS NULL",
                  {"d": w.device})
        sid = _insert(c, "work_session", dict(user_id=w.worker, device_id=w.device))
        started = _utc(c.scalar(f"SELECT started_at FROM {S}.work_session WHERE id = %(s)s", {"s": sid}))
    loc = _loc(w, "OF-04")
    w.received_stock("Y200", 2, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    times = {}
    for name, t in (("future", datetime.now(timezone.utc) + timedelta(days=1)), ("before", started - timedelta(hours=3)),
                    ("naive", (started + timedelta(microseconds=1)).replace(tzinfo=None))):
        ctx = _late(w, t, sid)
        run(w.db, ctx, "count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=1, mode="add")
        with w.db.connect() as c:
            times[name] = _utc(c.scalar(f"SELECT client_time FROM {S}.client_command WHERE client_step_id = %(s)s",
                                        {"s": ctx.client_step_id}))
    assert started <= times["future"] <= _now(w)
    assert times["before"] == started
    assert times["naive"] == started + timedelta(microseconds=1)       # a time without a zone = UTC, as the API reads it
