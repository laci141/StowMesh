"""Review v23: the random warehouse of tests/test_offline_order.Unanswered with what the other generators do not do at once -
picking, an order cancelled while its pick waits in the queue (and its goods booked back from the parcel by the office), a
step settled by the office and written by hand, the office and the worker on the same step, a scanner whose clock runs
otherwise. After each part the stock equals the shelf, or somebody knows of the place. SEEDS23=n: more seeds."""
import os
import uuid
from datetime import timedelta

import pytest

from stowmesh import counting
from stowmesh.core import S
from stowmesh.domain import Ctx, DomainError, run
from tests.test_offline_order import PARTS, STEPS, Unanswered


class Mixed(Unanswered):
    def __init__(self, w, seed, shared, skew=0):
        super().__init__(w, f"{seed}M", shared)
        self.picks, self.name = True, f"OO{seed}MX{'S' if shared else 'D'}I"
        self.skew = timedelta(milliseconds=skew)
        self.orders = {}                                     # order -> [parcel, {key: pieces in it}, cancelled]
        self.seen |= {"settled": 0, "by_hand": 0, "cancelled": 0, "unpicked": 0, "asked": 0, "needless": 0}

    # ---- workers
    def scan(self, d, command, touched, **kw):
        super().scan(d, command, touched, **kw)
        if d == 1 and self.skew:
            t, *rest = self.queue[d][-1]
            new = t + self.skew
            if t in self.right:
                self.right[new] = self.right.pop(t)
            self.queue[d][-1] = (new, *rest)
        if command == "pick":
            self.orders.setdefault(self.order_of(kw["parcel_id"]), [kw["parcel_id"], {}, False])

    def order_of(self, parcel):
        with self.w.db.connect() as c:
            return c.scalar(f"SELECT outbound_order_id FROM {S}.parcel WHERE id = %(p)s", {"p": parcel})

    def sent(self, d, ctx, command, touched, kw, code=None):
        super().sent(d, ctx, command, touched, kw, code)
        if command == "pick" and code is None:
            box = self.orders[self.order_of(kw["parcel_id"])][1]
            k = next(iter(touched))
            box[k] = box.get(k, 0) + kw["qty"]

    def back(self, d, command, kw):
        if command == "pick":                                # the goods from the parcel back to the place
            with self.w.db.connect() as c:
                item = c.scalar(f"SELECT item_id FROM {S}.task WHERE id = %(t)s", {"t": kw["task_id"]})
            self.real[kw["location_id"], item] += kw["qty"]
            return True
        return super().back(d, command, kw)

    def between(self, d):
        i = next((n for n, x in enumerate(self.redo[d]) if x[1] == "pick" and x[0] in self.open), None)
        if i is not None and self.luck.random() < 0.3:
            self.drop(d, *self.redo[d].pop(i))
        super().between(d)
        if self.luck.random() < 0.15:
            self.cancel()
        if self.open and self.luck.random() < 0.12:
            self.settle_one(self.luck.choice(sorted(self.open)))

    # ---- office
    def cancel(self):
        live = [o for o, x in self.orders.items() if not x[2]]
        if not live:
            return
        o = self.luck.choice(live)
        parcel, box, _ = self.orders[o]
        try:
            r = self.w.do("cancel_order", self.w.boss_ctx, order_id=o, reason="cancelled")
        except DomainError as e:
            self.log.append(f"office cannot cancel {o}: {e.code}")
            return
        self.orders[o][2] = True
        self.seen["cancelled"] += 1
        self.log.append(f"office cancels {o}: {r['status']} {box}")
        for (p, item), q in list(box.items()):
            self.w.do("unpick", self.w.boss_ctx, parcel_id=parcel, item_id=item, qty=q, location_id=p)
            self.real[p, item] += q
            self.seen["unpicked"] += 1
        box.clear()

    def settle_one(self, t):
        w = self.w
        found = next(((d, x) for d in (0, 1) for x in self.redo[d] if x[0] == t), None)
        with w.db.connect() as c:
            row = c.one(f"SELECT id, settled_at FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": self.ids.get(t)})
        if found is None or row is None or row.settled_at is not None:
            return
        d, (_, command, touched, kw) = found
        w.do("settle_refused_step", w.boss_ctx, refused_step_id=row.id, note="by hand")
        self.log.append(f"office settles {command} {kw}")
        self.seen["settled"] += 1
        self.redo[d].remove(found[1])
        self.open.pop(t)
        self.gone.add(t)
        if command in ("putaway", "issue_stock"):
            try:
                run(w.db, Ctx(user_id=w.boss), command, **kw)
                self.seen["by_hand"] += 1
                return
            except DomainError:
                pass
        for p, item in sorted(touched):                      # nothing to write it from: let it be counted
            try:
                w.do("create_count", warehouse_id=w.wh, location_ids=[p], scope="item", item_id=item)
            except DomainError:
                pass


N = int(os.environ.get("SEEDS23", 3))
FIRST = int(os.environ.get("FIRST23", 1))
# ms by which the clock of the second scanner is off; the steps are milliseconds apart, so 60 ms are here as minutes in a warehouse
SKEWS = [int(x) for x in os.environ.get("SKEW23", "0").split(",")]


@pytest.mark.parametrize("skew", SKEWS)
@pytest.mark.parametrize("seed, shared", [(s, x) for s in range(FIRST, FIRST + N) for x in (True, False)])
def test_everything_at_once(world, monkeypatch, seed, shared, skew):
    monkeypatch.setattr(counting, "LATE_S", 0)
    f = Mixed(world, f"{seed}{'N' if skew < 0 else 'P' if skew else ''}", shared, skew)
    for part in range(PARTS):
        f.work(STEPS)
        asked = f.asked_now() & set(f.real)
        f.seen["asked"] += len(asked)
        f.seen["needless"] += len(asked - f.wrong())
        lost = f.wrong() - f.listed()
        story = "\n".join(f.log[-200:])
        assert not lost, f"part {part + 1}: {[(k, f.real[k], float(world.stock(*k)[0])) for k in lost]} nobody knows\n{story}"
        assert f.tags() == f.tag_at, story
    print(f"#mixed {seed} {shared} {skew} {f.seen}")
