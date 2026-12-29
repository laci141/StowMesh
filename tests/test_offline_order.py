"""Two people work at the same places, each with a scanner that loses the network for a while (review v20 chapter C).
What they do happens at once, their steps reach the server late and in any mixture of the two queues. At the end the
stock is what really lies there, or the place and item are on a list somebody works off: an open check, an open round or
a refused step. After that work the stock is right everywhere."""
import os
import random
import time
import uuid
from datetime import timezone

import pytest

from stowmesh import counting, refusals
from stowmesh.core import NOW, insert
from stowmesh.domain import Ctx, DomainError, _insert, run
from stowmesh.i18n import Msg

from tests.test_e4 import _item, _order
from tests.test_review_v4e import _loc, _stock_id

S = "stowmesh"
PARTS, STEPS = 5, 40


class Floor:
    """The real warehouse next to the recorded one: five places, two loose items and three tags of a third one."""

    most = 6                            # pieces carried at once

    def __init__(self, w, seed, picks=False):
        self.w, self.rnd, self.log = w, random.Random(seed), []
        self.picks, seed = picks, f"{seed}P" if picks else seed
        self.name = f"OO{seed}I"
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

    clock = None                        # the last time given

    def now(self):
        """Never the same time twice: the steps are known by the time of their scan (ids), so two people would send one step."""
        while True:
            time.sleep(0.012)           # the clock of SQL Server steps by 4 ms and more, on a busy machine it stands longer
            with self.w.db.connect() as c:
                t = c.scalar(f"SELECT {NOW[c.dialect]}")
            time.sleep(0.012)
            t = t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)
            if self.clock is None or t > self.clock:
                self.clock = t
                return t

    def scan(self, d, command, touched, **kw):
        self.queue[d].append((self.now(), command, touched, kw))
        self.log.append(f"{d} {command} {kw}")

    def move(self, d):
        p, item = self.rnd.choice([k for k, q in self.real.items() if q > 0])
        to = self.rnd.choice([x for x in self.places if x != p])
        q = self.rnd.randint(1, min(self.most, self.real[p, item]))
        self.scan(d, "putaway", {(p, item), (to, item)}, stock_id=self.row[p, item], to_location_id=to, qty=q)
        self.real[p, item] -= q
        self.real[to, item] += q

    def carry(self, d):
        tag = self.rnd.choice(sorted(self.tag_at))
        to = self.rnd.choice([x for x in self.places if x != self.tag_at[tag]])
        self.scan(d, "tag_move", set(), tag_code=tag, to_location_id=to)
        self.tag_at[tag] = to

    def pick(self, d):
        """An order released a moment ago: its parcel opens with the network, the picks wait in the queue."""
        order = _order(self.w, [("1", f"{self.name}{self.rnd.randrange(2)}", self.rnd.randint(1, 4))])
        if self.w.do("allocate", order_id=order)["status"] == "short":
            return
        self.w.do("release", order_id=order)
        parcel = self.w.do("open_parcel", order_id=order, sscc=f"3589999900000{order:05d}")["parcel_id"]
        with self.w.db.connect() as c:
            tasks = c.all(f"SELECT a.task_id, a.qty, s.location_id, s.item_id FROM {S}.allocation a "
                          f"JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.outbound_line l ON l.id = a.outbound_line_id "
                          "WHERE l.order_id = %(o)s ORDER BY a.id", {"o": order})
        for t in tasks:
            key, q = (t.location_id, t.item_id), int(t.qty)
            if self.real[key] < q:                              # the goods are on the way by a step not sent yet
                self.scan(d, "pick_short", {key}, task_id=t.task_id)
                continue
            self.scan(d, "pick", {key}, task_id=t.task_id, location_id=t.location_id, qty=q, parcel_id=parcel)
            self.real[key] -= q

    def count(self, d, key=None):
        if self.picks and key is None and self.rnd.random() < 0.6:      # where the other one's pick still waits
            key = next((k for _, command, touched, _ in self.queue[1 - d] if command == "pick" for k in touched), None)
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

    def ctx(self, d, t):
        device, user = self.devices[d]
        return Ctx(user_id=user, device_id=device, client_step_id=uuid.uuid4(), client_time=t)

    def sent(self, d, ctx, command, touched, kw, code=None):
        """After the answer of the server; code = refused."""

    def between(self, d):
        """After each thing done by the person d."""

    def send(self, d, n):
        for _ in range(min(n, len(self.queue[d]))):
            t, command, touched, kw = self.queue[d].pop(0)
            try:
                ctx = self.ctx(d, t)
                for _ in range(4):                              # sent again after a replan, like the scanner does
                    r = run(self.w.db, ctx, command, **kw)
                    if r.get("status") != "pending_replan":
                        break
                else:
                    raise DomainError("pending_replan", "still waits for a replan")
                self.log.append(f"   {d} sent {command} {kw}")
                if command == "finish_location" and r["status"] == "done":      # counted after the refused step
                    self.refused = {k: x for k, x in self.refused.items() if k not in touched or x > t}
                self.sent(d, ctx, command, touched, kw)
            except DomainError as e:
                self.refused |= {k: max(t, self.refused.get(k, t)) for k in touched}     # an older one may come again
                self.log.append(f"   {d} REFUSED {command} {kw}: {e.code}")
                self.sent(d, ctx, command, touched, kw, e.code)
            if command == "finish_location":
                self.counted -= touched

    def work(self, steps):
        for _ in range(steps):
            d = self.rnd.randrange(2)
            if self.rnd.random() < 0.15:
                self.online[d] = not self.online[d]
            does, share = [self.move, self.carry, self.count], [5, 2, 2]
            self.rnd.choices(does + [self.pick], share + [3])[0](d) if self.picks else self.rnd.choices(does, share)[0](d)
            if self.online[d]:
                self.send(d, len(self.queue[d]))
            elif self.rnd.random() < 0.1:
                self.send(d, self.rnd.randint(1, 3))            # a moment of the network at the end of an aisle
            self.between(d)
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


# 22 and 48: a tag brought back to where the system still had it; with picks: 1, 2 and 4 meet a pick sent after
# the count of its place
@pytest.mark.parametrize("seed, picks", [(1, False), (22, False), (48, False), (1, True), (2, True), (4, True)])
def test_the_stock_is_right_or_somebody_is_asked_to_count(world, monkeypatch, seed, picks):
    monkeypatch.setattr(counting, "LATE_S", 0)                  # hours of delay are milliseconds here
    f = Floor(world, seed, picks)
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


class Crew(Floor):
    """Review v21: both people on one scanner, each signing in again with steps waiting (A2), or each on an own scanner
    that is connected as another device after an answer got lost (A3); the office sends differences to the ERP meanwhile.
    A refused step (A1) is no excuse where its place was counted after the scan: the server itself must ask for a count.
    A refused step may be sent again later (A9), some were refused only for a mistyped quantity."""

    most = 40                           # often everything: a count before the late step leaves it nothing to move

    def __init__(self, w, seed, shared):
        super().__init__(w, f"{seed}{'S' if shared else 'D'}")
        self.shared, self.signed, self.session, self.last = shared, None, [None, None], [None, None]
        self.finished, self.seen = {}, {"refused": 0, "replayed": 0, "confirmed": 0, "again": 0, "asked_later": 0}
        self.hand = random.Random(f"{seed} again")
        self.ids, self.right, self.redo = {}, {}, [[], []]      # by the time of the scan
        self.asked = {}                 # time of the scan -> place x item the refused step asked to count
        if shared:
            self.devices[1] = (w.device, w.boss)
        for d in (0, 1):
            self.login(d)

    def login(self, d):
        device, user = self.devices[d]
        with self.w.db.begin() as c:
            c.execute(f"UPDATE {S}.work_session SET ended_at = {NOW[c.dialect]} WHERE device_id = %(d)s AND ended_at IS NULL",
                      {"d": device})
            self.session[d] = insert(c, "work_session", dict(device_id=device, user_id=user))
        self.signed = d
        self.log.append(f"{d} signs in on {device}")

    def ctx(self, d, t):
        if self.shared and self.signed != d:
            self.login(d)
        device, user = self.devices[d]
        return Ctx(user_id=user, device_id=device, session_id=self.session[d], client_time=t,
                   client_step_id=self.ids.setdefault(t, uuid.uuid4()))

    def scan(self, d, command, touched, **kw):
        super().scan(d, command, touched, **kw)
        if command == "putaway" and self.hand.random() < 0.15:
            t = self.queue[d][-1][0]
            self.right[t], self.queue[d][-1] = kw, (t, command, touched, {**kw, "qty": 9999})

    def reconnect(self, d):
        """The answer to the last step got lost, the scanner gets a new code and sends the step again."""
        with self.w.db.begin() as c:
            self.devices[d] = (_insert(c, "device", dict(code=f"RF-{uuid.uuid4().hex[:12]}", kind="scanner")), self.devices[d][1])
        self.login(d)
        if self.last[d]:
            step, t, command, kw = self.last[d]
            before = [self.w.stock(*k) for k in sorted(self.real)]
            device, user = self.devices[d]
            r = run(self.w.db, Ctx(user_id=user, device_id=device, session_id=self.session[d], client_step_id=step,
                                   client_time=t), command, **kw)
            assert r["replayed"] and [self.w.stock(*k) for k in sorted(self.real)] == before, "\n".join(self.log)
            self.seen["replayed"] += 1

    def sent(self, d, ctx, command, touched, kw, code=None):
        who = self.devices[d]
        if code is None:
            self.last[d] = (ctx.client_step_id, ctx.client_time, command, kw)
            if command == "count_scan":
                for k in touched:
                    self.finished.setdefault(k, []).append((self.now(), ctx.client_time, who))
            return
        if command in counting.COMMANDS:
            return
        refusals.keep(self.w.db, ctx, command, kw, code, Msg(code), self.w.wh)      # as the API does after a refusal
        t = ctx.client_time
        first = t not in self.asked
        self.seen["refused" if first else "again"] += 1
        self.redo[d].append((t, command, touched, self.right.get(t, kw)))
        with self.w.db.connect() as c:
            asked = {(r.location_id, r.item_id) for r in c.all(
                f"SELECT location_id, item_id FROM {S}.stock_check WHERE status = 'open' UNION "
                f"SELECT location_id, item_id FROM {S}.count_location WHERE status IN ('pending', 'counting')")}
        for k in touched:
            late = [x for x in self.finished.get(k, ()) if x[0] > t and (x[2] != who or x[1] > t)]
            if late and k not in self.asked.get(t, ()):         # once: what is counted after that is right
                assert k in asked, f"{k} was counted after the refused step\n" + "\n".join(self.log)
                self.asked.setdefault(t, set()).add(k)
                self.seen["asked_later"] += not first
        self.asked.setdefault(t, set())

    def between(self, d):
        if self.online[d] and self.rnd.random() < 0.1:
            self.login(d) if self.shared else self.reconnect(d)
        if self.redo[d] and self.hand.random() < 0.2:           # Send again
            self.queue[d].insert(0, self.redo[d].pop(self.hand.randrange(len(self.redo[d]))))
            if self.online[d]:
                self.send(d, 1)
        if self.rnd.random() < 0.15:
            self.office()

    def office(self):
        w = self.w
        with w.db.connect() as c:
            batch = c.scalar(f"SELECT id FROM {S}.difference_batch WHERE warehouse_id = %(w)s AND status = 'draft'", {"w": w.wh})
            waits = c.all(f"SELECT d.id FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d ON d.id = "
                          f"bl.stock_difference_id JOIN {S}.stock_check k ON k.location_id = d.location_id AND k.item_id = d.item_id "
                          "AND k.status = 'open' AND k.reason = 'incomplete_count' WHERE bl.batch_id = %(b)s", {"b": batch or 0})
        assert not waits, "a difference waiting for a count is in the batch\n" + "\n".join(self.log)
        try:
            if batch is None:
                w.do("create_difference_batch", w.boss_ctx, warehouse_id=w.wh)
            elif self.rnd.random() < 0.5:
                w.do("confirm_difference_batch", w.boss_ctx, batch_id=batch)
                self.seen["confirmed"] += 1
        except DomainError as e:
            assert e.code == "nothing_to_batch", "\n".join(self.log)


class Office(Crew):
    """Review v22: a refused step ends in one of two more ways. Its worker drops it and puts the goods back or leaves them, or
    the office settles it and books the move by hand (or has the places counted). Only a step still waiting for the
    office is on a list; one that ended is not."""

    def __init__(self, w, seed, shared):
        super().__init__(w, f"{seed}O", shared)
        self.open, self.bad_counts = {}, {}                     # time of the scan -> [touched, kw, the goods are at the target]
        self.ended = {"dropped": 0, "settled": 0}

    def sent(self, d, ctx, command, touched, kw, code=None):
        if code in ("step_settled", "step_dropped") or command == "drop_refused_step":
            assert command != "drop_refused_step" or code is None, code
            return
        super().sent(d, ctx, command, touched, kw, code)
        t = ctx.client_time
        if command in counting.COMMANDS:
            for k in touched:
                if code:
                    self.bad_counts[k] = t
                elif command == "finish_location":
                    self.bad_counts.pop(k, None)
        elif code is None:
            self.open.pop(t, None)
        elif command == "putaway":
            self.open.setdefault(t, [touched, self.right.get(t, kw), True])

    def listed(self):
        self.refused = dict(self.bad_counts)
        for t, (touched, *_) in self.open.items():
            self.refused |= {k: max(t, self.refused.get(k, t)) for k in touched}
        return super().listed()

    def between(self, d):
        super().between(d)
        if self.redo[d] and self.hand.random() < 0.15:
            t, command, touched, kw = self.redo[d].pop(self.hand.randrange(len(self.redo[d])))
            if command == "putaway" and t in self.open:
                (p, item), to = next(k for k, v in self.row.items() if v == kw["stock_id"]), kw["to_location_id"]
                if self.hand.random() < 0.6 and self.real[to, item] >= kw["qty"]:
                    self.real[to, item] -= kw["qty"]
                    self.real[p, item] += kw["qty"]
                    self.open[t][2] = False
                self.scan(d, "drop_refused_step", touched, dropped_step=self.ids[t], dropped_command="putaway",
                          dropped_time=t, dropped_args={**kw, "qty": str(kw["qty"])})
                self.ended["dropped"] += 1
                if self.online[d]:
                    self.send(d, len(self.queue[d]))
        if self.open and self.hand.random() < 0.15:
            self.settle(self.hand.choice(sorted(self.open)))

    def settle(self, t):
        w, (touched, kw, moved) = self.w, self.open[t]
        with w.db.connect() as c:
            row = c.one(f"SELECT id, settled_at FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": self.ids[t]})
        if row is None or row.settled_at is not None:
            return
        try:
            w.do("settle_refused_step", w.boss_ctx, refused_step_id=row.id, note="by hand")
        except DomainError as e:
            assert e.code == "bad_state", e
            return
        self.log.append(f"office settles {kw} moved={moved}")
        self.ended["settled"] += 1
        self.redo = [[x for x in r if x[0] != t] for r in self.redo]
        del self.open[t]
        if not moved:
            return
        try:
            run(w.db, Ctx(user_id=w.boss), "putaway", **kw)
        except DomainError:                                     # nothing to book it from
            for p, item in sorted(touched):
                try:
                    w.do("create_count", warehouse_id=w.wh, location_ids=[p], scope="item", item_id=item)
                except DomainError:
                    pass


class Unanswered(Crew):
    """Review v22 C4: steps without an answer - written or never sent - wait in Not through, are sent again late or dropped with
    the goods taken back; issues of several lines. A refused step that is over (written later, dropped) is no excuse."""

    def __init__(self, w, seed, shared):
        super().__init__(w, f"{seed}X", shared)
        self.luck = random.Random(f"{seed} drop")
        self.lost = {}                  # time of the scan -> "never" | "written": the worker got no answer
        self.open = {}                  # refused or lost steps still open: time -> place x item not checked since
        self.gone = set()               # dropped
        self.seen |= {"dropped": 0, "drop_written": 0, "lost": 0, "issue": 0}
        w.set("issue_unannounced", "1")
        with w.db.connect() as c:
            self.reason = c.scalar(f"SELECT MIN(code) FROM {S}.issue_reason")
        if self.reason is None:
            w.do("upsert_issue_reason", w.boss_ctx, code="ROZBITE", name="Rozbite")
            self.reason = "ROZBITE"
        with w.db.begin() as c:
            for role in ("picker", "receiver", "counter", "supervisor", "office"):
                for u in (w.worker, w.boss):
                    if not c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role = %(r)s", {"u": u, "r": role}):
                        c.execute(f"INSERT INTO {S}.user_role (user_id, role) VALUES (%(u)s, %(r)s)", {"u": u, "r": role})

    # ---- what people do
    def move(self, d):
        if self.luck.random() < 0.15:
            return self.issue(d)
        super().move(d)

    def issue(self, d):
        have = [k for k, q in self.real.items() if q > 0]
        keys = self.luck.sample(have, min(2, len(have)))
        lines = [dict(location_id=p, item_id=i, qty=self.luck.randint(1, min(2, self.real[p, i]))) for p, i in keys]
        super().scan(d, "issue_stock", set(keys), warehouse_id=self.w.wh, reason=self.reason, issue_lines=lines)
        for ln in lines:
            self.real[ln["location_id"], ln["item_id"]] -= ln["qty"]
        self.seen["issue"] += 1

    def back(self, d, command, kw):
        """The worker takes the goods of a dropped step back; False = they are not where the step put them any more."""
        if command == "putaway":
            row = next(k for k, r in self.row.items() if r == kw["stock_id"])
            to, q = (kw["to_location_id"], row[1]), kw["qty"]
            if self.real[to] < q:
                return False
            self.real[to] -= q
            self.real[row] += q
        elif command == "issue_stock":
            for ln in kw["issue_lines"]:
                self.real[ln["location_id"], ln["item_id"]] += ln["qty"]
        else:
            return False
        return True

    def send(self, d, n):
        """Some steps get no answer: never sent, or written with the answer lost. Both wait in Not through."""
        for _ in range(min(n, len(self.queue[d]))):
            t, command, touched, kw = self.queue[d][0]
            if command in ("putaway", "issue_stock") and t not in self.lost and t not in self.asked and self.luck.random() < 0.15:
                how = self.lost[t] = self.luck.choice(["never", "written"])
                self.seen["lost"] += 1
                if how == "never":
                    self.queue[d].pop(0)
                    self.log.append(f"   {d} NO ANSWER, not sent {command} {kw}")
                    self.open[t] = set(touched)
                    self.redo[d].append((t, command, touched, self.right.get(t, kw)))
                    continue
            super().send(d, 1)
            if self.lost.get(t) == "written" and t not in self.open and t not in self.gone:
                self.log.append(f"   {d} the answer of {command} was lost")
                self.redo[d].append((t, command, touched, kw))

    def sent(self, d, ctx, command, touched, kw, code=None):
        t = ctx.client_time
        if code is None:
            self.open.pop(t, None)
        elif command not in counting.COMMANDS:
            self.open[t] = set(touched)
        super().sent(d, ctx, command, touched, kw, code)
        if command == "finish_location" and code is None:
            for t0, left in self.open.items():
                if t0 < t:
                    left -= touched

    def between(self, d):
        if self.redo[d] and self.luck.random() < 0.15:
            t, command, touched, kw = self.redo[d][0]
            if command in ("putaway", "issue_stock"):
                self.redo[d].pop(0)
                self.drop(d, t, command, touched, kw)
        super().between(d)

    def drop(self, d, t, command, touched, kw):
        written = self.lost.get(t) == "written" and t not in self.open
        if not written and not self.back(d, command, kw):
            self.redo[d].append((t, command, touched, kw))
            return
        now = self.now()
        ctx = self.ctx(d, now)
        ctx = Ctx(user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id, client_step_id=uuid.uuid4(), client_time=now)
        r = run(self.w.db, ctx, "drop_refused_step", dropped_step=self.ids.setdefault(t, uuid.uuid4()), dropped_command=command,
                dropped_time=t, dropped_args=kw)
        self.log.append(f"   {d} DROPPED {command} {kw}: {r['status']}")
        assert r["status"] == ("written" if written else "dropped"), "\n".join(self.log)
        self.seen["drop_written" if written else "dropped"] += 1
        if not written:
            self.open.pop(t, None)
            self.gone.add(t)
            waits = {(k, i) for k, i in touched if any(x[0] > t and (x[2] != self.devices[d] or x[1] > t) for x in self.finished.get((k, i), ()))}
            assert waits <= self.asked_now(), f"counted while away: {waits}\n" + "\n".join(self.log)

    def asked_now(self):
        with self.w.db.connect() as c:
            rows = c.all(f"SELECT location_id, item_id FROM {S}.stock_check WHERE status = 'open' UNION "
                         f"SELECT location_id, item_id FROM {S}.count_location WHERE status IN ('pending', 'counting')")
        return {(r.location_id, r.item_id) for r in rows}

    def listed(self):
        out = self.asked_now()
        for left in self.open.values():
            out |= left
        return out & set(self.real)

    def settle(self):
        """The office deals with what is left: every open step goes again, what is refused is counted."""
        for d in (0, 1):
            for t, command, touched, kw in self.redo[d]:
                self.queue[d].append((t, command, touched, kw))
            self.redo[d] = []
            while self.queue[d]:
                self.send(d, 1)


# OFFLINE_SEEDS=n: more beginnings before a release
@pytest.mark.parametrize("seed, shared", [(s, x) for s in range(1, int(os.environ.get("OFFLINE_SEEDS", 3)) + 1) for x in (True, False)])
def test_dropped_and_settled_steps(world, monkeypatch, seed, shared):
    monkeypatch.setattr(counting, "LATE_S", 0)
    f = Office(world, seed, shared)
    for _ in range(PARTS):
        f.work(STEPS)
        lost, story = f.wrong() - f.listed(), "\n".join(f.log[-150:])
        assert not lost, f"nobody knows of {lost} {f.ended}\n{story}"
    assert f.ended["dropped"] and f.ended["settled"]


@pytest.mark.parametrize("seed, shared", [(s, x) for s in range(1, int(os.environ.get("OFFLINE_SEEDS", 3)) + 1) for x in (True, False)])
def test_steps_without_an_answer(world, monkeypatch, seed, shared):
    monkeypatch.setattr(counting, "LATE_S", 0)
    f = Unanswered(world, seed, shared)
    for _ in range(PARTS):
        f.work(STEPS)
        story = "\n".join(f.log[-150:])
        assert f.wrong() <= f.listed(), f"nobody knows of {f.wrong() - f.listed()}\n{story}"
        assert f.tags() == f.tag_at, story
    assert f.seen["lost"] and f.seen["dropped"] and f.seen["issue"]


@pytest.mark.parametrize("seed, shared", [(1, True), (2, True), (3, True), (1, False), (2, False), (3, False)])
def test_a_shared_scanner_a_new_connection_and_refused_steps(world, monkeypatch, seed, shared):
    monkeypatch.setattr(counting, "LATE_S", 0)
    f = Crew(world, seed, shared)
    for _ in range(PARTS):
        f.work(STEPS)
        story = "\n".join(f.log)
        assert f.wrong() <= f.listed(), f"nobody knows of {f.wrong() - f.listed()}\n{story}"
        assert f.tags() == f.tag_at, story
    for _ in range(3):
        for key in sorted(f.listed()):
            f.count(0, key)
            f.send(0, len(f.queue[0]))
    assert (f.wrong(), f.listed()) == (set(), set()), story
    print(f.seen)
