"""Review v24: a late step and a count of its place meet at every statement (one of them stands before its k-th statement or
commit while the other runs to its end, or until it waits for a lock). Ten pieces lie on the place, three of them were carried
away before the count, so the counter sees seven. Whatever the order: the stock says seven, or somebody knows of the place -
a false difference must not get into a batch for the ERP. RACE_STEP=n looks at every n-th statement only,
RACE_ALL=1 at every kind of count, loose goods and queued steps too (minutes for each database). Known and left: a
whole round planned, counted and closed within the last statements of one step."""
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import counting
from stowmesh.core import S, insert
from stowmesh.db import Conn
from stowmesh.domain import Ctx, DomainError, run

from tests.test_late_moves import _checks, _in_batch
from tests.test_review_v4e import _loc

EVERY = int(os.environ.get("RACE_STEP", 1))
WAIT = float(os.environ.get("RACE_WAIT", 0.3))
ALL = os.environ.get("RACE_ALL") == "1"


class Stop:
    """Stops the thread "stopped" before its k-th statement (a commit counts as one)."""

    def __init__(self, monkeypatch):
        self.k, self.n, self.reached, self.go, self.sql = None, 0, threading.Event(), threading.Event(), None
        run_, commit = Conn._run, Conn.commit

        def stop(sql):
            if threading.current_thread().name == "stopped":
                self.n += 1
                if self.n == self.k:
                    self.sql = " ".join(sql.split())[:110]
                    self.reached.set()
                    self.go.wait(30)

        def new_run(conn, sql, *a):
            stop(sql)
            return run_(conn, sql, *a)

        def new_commit(conn):
            stop("COMMIT")
            return commit(conn)
        monkeypatch.setattr(Conn, "_run", new_run)
        monkeypatch.setattr(Conn, "commit", new_commit)

    def meet(self, k, first, second):
        self.k, self.n, self.sql = k, 0, None
        self.reached.clear()
        self.go.clear()
        out = {}

        def go(name, work):
            try:
                out[name] = work()
            except DomainError as e:
                out[name] = e.code
            except Exception as e:  # noqa: BLE001
                out[name] = repr(e)
        a = threading.Thread(name="stopped", target=go, args=("first", first))
        b = threading.Thread(name="other", target=go, args=("second", second))
        a.start()
        while a.is_alive() and not self.reached.wait(0.02):
            pass
        met = self.reached.is_set()
        b.start()
        b.join(WAIT)
        self.go.set()
        a.join(60)
        b.join(60)
        assert not a.is_alive() and not b.is_alive(), (k, self.sql)
        self.k = None
        return met, out


def _setup(w, n, tag):
    a, b = _loc(w, f"RC-{n}A"), _loc(w, f"RC-{n}B")
    code = w.tags(1)[0] if tag else None
    st = w.received_stock("Y200", 10, to=a, tag_code=code)["to_stock_id"]
    return a, b, code, st


def _known(w, a, code, item):
    """Somebody knows of the place: an open check, or an entry to be counted again in an open round."""
    with w.db.connect() as c:
        t = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": code}) if code else None
        again = c.scalar(f"SELECT COUNT(*) FROM {S}.count_entry e JOIN {S}.count_location cl ON cl.id = e.count_location_id "
                         f"WHERE cl.location_id IN (%(a)s, %(t)s) AND e.item_id = %(i)s AND cl.status = 'counting' "
                         "AND e.needs_recount = %(y)s", {"a": a, "t": t or a, "i": item, "y": True})
        waiting = c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE location_id = %(a)s AND status = 'pending'", {"a": a})
    return bool(_checks(w, a, item) or (t and _checks(w, t, item)) or again or waiting), t


def _scanner(w, name):
    with w.db.begin() as c:
        d = c.scalar(f"SELECT id FROM {S}.device WHERE code = %(c)s", {"c": name})
        return d or insert(c, "device", dict(code=name, kind="scanner"))


# what the counter does; the round is planned before unless it is part of it
COUNTS = {
    "first scan": (lambda w, x: x.scan(), lambda w, x: None),
    "scan and finish": (lambda w, x: (x.scan(), x.finish()), lambda w, x: None),
    "finish": (lambda w, x: x.finish(), lambda w, x: x.scan()),
}


class Counter:
    def __init__(self, w, a, code, late):
        self.w, self.a, self.code, self.cid = w, a, code, None
        self.ctx = dict(user_id=w.boss, device_id=_scanner(w, "RF-COUNT"))
        self.t = datetime.now(timezone.utc) - timedelta(seconds=30) if late else None

    def _ctx(self):
        return Ctx(**self.ctx, client_step_id=uuid.uuid4(), client_time=self.t or datetime.now(timezone.utc))

    def plan(self):
        self.cid = run(self.w.db, self._ctx(), "create_count", warehouse_id=self.w.wh, location_ids=[self.a])["count_id"]

    def scan(self):
        return run(self.w.db, self._ctx(), "count_scan", count_id=self.cid, location_id=self.a, qty=7,
                   **({"tag_code": self.code} if self.code else {"item_id": self.w.y}))

    def finish(self):
        return run(self.w.db, self._ctx(), "finish_location", count_id=self.cid, location_id=self.a)


def _step(w, how, a, b, code, st):
    ctx = Ctx(user_id=w.worker, device_id=w.device, client_step_id=uuid.uuid4(),
              client_time=datetime.now(timezone.utc) - timedelta(seconds=60))
    if how == "move":
        return lambda: run(w.db, ctx, "putaway", stock_id=st, to_location_id=b, qty=3)
    if how == "issue":
        return lambda: run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SCRAP", issue_lines=[
            {"stock_id": st, "location_id": a, "item_id": w.y, "qty": 3}])
    raise AssertionError(how)


@pytest.mark.parametrize("late", [False, True] if ALL else [False], ids=["now", "queued"] if ALL else ["now"])
@pytest.mark.parametrize("stopped", ["step", "count"])
@pytest.mark.parametrize("tag", [False, True] if ALL else [True], ids=["loose", "tag"] if ALL else ["tag"])
@pytest.mark.parametrize("count", list(COUNTS) if ALL else ["first scan"])
def test_a_late_move_and_a_count_never_miss_each_other(world, monkeypatch, count, tag, stopped, late):
    w = world
    stop = Stop(monkeypatch)
    work, before = COUNTS[count]
    k, bad = 1, []
    while True:
        a, b, code, st = _setup(w, uuid.uuid4().hex[:8].upper(), tag)
        x = Counter(w, a, code, late)
        if before is not None:
            x.plan()
            before(w, x)
        step = _step(w, "move", a, b, code, st)
        met, out = stop.meet(k, *((step, lambda: work(w, x)) if stopped == "step" else (lambda: work(w, x), step)))
        if x.cid is not None and count == "first scan":
            try:
                x.finish()
            except DomainError:
                pass
        known, t = _known(w, a, code, w.y)
        have = float(w.stock(t or a, w.y)[0])
        gone = float(w.stock(b, w.y)[0])
        errors = [o for o in out.values() if isinstance(o, str)]
        if (have, gone) != (7, 3) and not known or not known and _in_batch(w, t or a) and gone == 3 or errors:
            bad.append((k, stop.sql, have, gone, known, errors))
        if not met:
            break
        k += EVERY
    print(f"#race {w.dialect} {count} {tag} {stopped} {late}: {k} statements, bad {len(bad)}")
    assert not bad, "\n".join(map(str, bad))
