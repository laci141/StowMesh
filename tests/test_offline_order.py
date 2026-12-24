"""Two people work at the same places, each with a scanner that loses the network for a while (review v20 chapter C).
What they do happens at once, their steps reach the server late and in any mixture of the two queues. At the end the
stock is what really lies there, or the place and item are on a list somebody works off: an open check, an open round or
a refused step. After that work the stock is right everywhere."""
import random
import time
import uuid
from datetime import timezone

import pytest

from stowmesh import counting
from stowmesh.core import NOW
from stowmesh.domain import Ctx, DomainError, _insert, run

from tests.test_e4 import _item
from tests.test_review_v4e import _loc, _stock_id

S = "stowmesh"
PARTS, STEPS = 5, 40


class Floor:
    """The real warehouse next to the recorded one: five places, two loose items and three tags of a third one."""

    def __init__(self, w, seed):
        self.w, self.rnd, self.log = w, random.Random(seed), []
        self.places = [_loc(w, f"OO{seed}-{i}") for i in range(5)]
        self.items = [_item(w, f"OO{seed}I{i}") for i in range(3)]
        self.real, self.row, self.tag_at = {}, {}, {}
        for n, item in enumerate(self.items[:2]):
            dock = w.received_stock(f"OO{seed}I{n}", 100)["stock_id"]
            for p in self.places:
                w.do("putaway", stock_id=dock, to_location_id=p, qty=20)
                self.real[p, item], self.row[p, item] = 20, _stock_id(w, p, item)
        for tag in w.tags(3):
            p = self.rnd.choice(self.places)
            w.received_stock(f"OO{seed}I2", 5, to=p, tag_code=tag)
            self.tag_at[tag] = p
        with w.db.begin() as c:
            other = _insert(c, "device", dict(code=f"RF-OO{seed}", kind="scanner"))
        self.devices = [(w.device, w.worker), (other, w.boss)]
        self.queue, self.online = [[], []], [True, True]
        self.counted = set()            # place x item somebody has counted, the steps are still on the device
        self.refused = {}               # place x item -> when the last refused step was scanned

    def now(self):
        time.sleep(0.012)               # the clock of SQL Server steps by 4 ms and more
        with self.w.db.connect() as c:
            t = c.scalar(f"SELECT {NOW[c.dialect]}")
        time.sleep(0.012)
        return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)

    def scan(self, d, command, touched, **kw):
        self.queue[d].append((self.now(), command, touched, kw))
        self.log.append(f"{d} {command} {kw}")

    def move(self, d):
        p, item = self.rnd.choice([k for k, q in self.real.items() if q > 0])
        to = self.rnd.choice([x for x in self.places if x != p])
        q = self.rnd.randint(1, min(6, self.real[p, item]))
        self.scan(d, "putaway", {(p, item), (to, item)}, stock_id=self.row[p, item], to_location_id=to, qty=q)
        self.real[p, item] -= q
        self.real[to, item] += q

    def carry(self, d):
        tag = self.rnd.choice(sorted(self.tag_at))
        to = self.rnd.choice([x for x in self.places if x != self.tag_at[tag]])
        self.scan(d, "tag_move", set(), tag_code=tag, to_location_id=to)
        self.tag_at[tag] = to

    def count(self, d, key=None):
        p, item = key or self.rnd.choice(sorted(self.real))
        if (p, item) in self.counted:
            return
        with self.w.db.connect() as c:
            r = c.one(f"SELECT count_id, status FROM {S}.count_location WHERE location_id = %(l)s AND item_id = %(i)s "
                      "AND status IN ('pending', 'counting') ORDER BY id", {"l": p, "i": item})
        cid = r.count_id if r else self.w.do("create_count", warehouse_id=self.w.wh, location_ids=[p], scope="item",
                                             item_id=item)["count_id"]
        self.counted.add((p, item))
        self.scan(d, "count_scan", {(p, item)}, count_id=cid, location_id=p, item_id=item, qty=self.real[p, item],
                  mode="recount" if r and r.status == "counting" else "set")
        self.scan(d, "finish_location", {(p, item)}, count_id=cid, location_id=p)

    def send(self, d, n):
        device, user = self.devices[d]
        for _ in range(min(n, len(self.queue[d]))):
            t, command, touched, kw = self.queue[d].pop(0)
            try:
                r = run(self.w.db, Ctx(user_id=user, device_id=device, client_step_id=uuid.uuid4(), client_time=t),
                        command, **kw)
                self.log.append(f"   {d} sent {command} {kw}")
                if command == "finish_location" and r["status"] == "done":      # counted after the refused step
                    self.refused = {k: x for k, x in self.refused.items() if k not in touched or x > t}
            except DomainError as e:
                self.refused |= dict.fromkeys(touched, t)
                self.log.append(f"   {d} REFUSED {command} {kw}: {e.code}")
            if command == "finish_location":
                self.counted -= touched

    def work(self, steps):
        for _ in range(steps):
            d = self.rnd.randrange(2)
            if self.rnd.random() < 0.15:
                self.online[d] = not self.online[d]
            self.rnd.choices([self.move, self.carry, self.count], [5, 2, 2])[0](d)
            if self.online[d]:
                self.send(d, len(self.queue[d]))
            elif self.rnd.random() < 0.1:
                self.send(d, self.rnd.randint(1, 3))            # a moment of the network at the end of an aisle
        while self.queue[0] or self.queue[1]:
            self.send(self.rnd.randrange(2), self.rnd.randint(1, 5))

    def wrong(self):
        """Place x item recorded otherwise than it is."""
        return {k for k, q in self.real.items() if float(self.w.stock(*k)[0]) != q}

    def listed(self):
        with self.w.db.connect() as c:
            rows = c.all(f"SELECT location_id, item_id FROM {S}.stock_check WHERE status = 'open' UNION "
                         f"SELECT location_id, item_id FROM {S}.count_location WHERE status IN ('pending', 'counting')")
        return ({(r.location_id, r.item_id) for r in rows} | set(self.refused)) & set(self.real)

    def tags(self):
        with self.w.db.connect() as c:
            return {t: c.scalar(f"SELECT parent_id FROM {S}.location WHERE code = %(t)s", {"t": t}) for t in self.tag_at}


@pytest.mark.parametrize("seed", [1, 22, 48])       # 22 and 48: a tag brought back to where the system still had it
def test_the_stock_is_right_or_somebody_is_asked_to_count(world, monkeypatch, seed):
    monkeypatch.setattr(counting, "LATE_S", 0)                  # hours of delay are milliseconds here
    f = Floor(world, seed)
    for _ in range(PARTS):                                      # a later count would hide what is lost before it
        f.work(STEPS)
        story = "\n".join(f.log)
        assert f.wrong() <= f.listed(), f"nobody knows of {f.wrong() - f.listed()}\n{story}"
        assert f.tags() == f.tag_at, story
    for _ in range(3):                                          # the office gives the lists to people with the network
        for key in sorted(f.listed()):
            f.count(0, key)
            f.send(0, len(f.queue[0]))
    assert (f.wrong(), f.listed()) == (set(), set()), story
