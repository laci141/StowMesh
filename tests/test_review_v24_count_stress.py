"""Review v24: late moves in both directions and counts of the same few places at once: nobody ends in a deadlock that the
repeats do not solve, and in the end the stock equals the shelf or somebody knows of the place."""
import collections
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from stowmesh.core import S, insert
from stowmesh.domain import Ctx, DomainError, run

from tests.test_late_moves import _checks
from tests.test_review_v4e import _loc

SECONDS = 8


def test_moves_and_counts_of_the_same_places(world):
    w = world
    places = [_loc(w, f"ST-{n}") for n in range(4)]
    for p in places:
        w.received_stock("Y200", 200, to=p)
    with w.db.begin() as c:
        devs = [insert(c, "device", dict(code=f"ST-{n}", kind="scanner")) for n in range(8)]
    codes, times, stop = collections.Counter(), [], time.time() + SECONDS

    def ctx(n, late):
        return Ctx(user_id=w.worker if n < 5 else w.boss, device_id=devs[n], client_step_id=uuid.uuid4(),
                   client_time=datetime.now(timezone.utc) - timedelta(seconds=60 if late else 0))

    def do(n, late, command, **kw):
        t = time.time()
        try:
            r = run(w.db, ctx(n, late), command, **kw)
            codes[command, "ok"] += 1
            return r
        except DomainError as e:
            codes[command, e.code] += 1
        except Exception as e:  # noqa: BLE001
            codes[command, repr(e)[:90]] += 1
        finally:
            times.append(time.time() - t)

    def mover(n):
        luck = random.Random(n)
        while time.time() < stop:
            a, b = luck.sample(places, 2)
            with w.db.connect() as c:
                st = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND qty > 3", {"l": a})
            if st:
                do(n, True, "putaway", stock_id=luck.choice(st), to_location_id=b, qty=1)

    def counter(n):
        luck = random.Random(n)
        while time.time() < stop:
            p = luck.choice(places)
            r = do(n, False, "create_count", warehouse_id=w.wh, location_ids=luck.sample(places, 2))
            for p in r and sorted(places) or ():
                do(n, luck.random() < 0.5, "count_scan", count_id=r["count_id"], location_id=p, item_id=w.y, qty=200)
                do(n, False, "finish_location", count_id=r["count_id"], location_id=p)
    ts = [threading.Thread(target=mover, args=(n,)) for n in range(5)] + [threading.Thread(target=counter, args=(n,)) for n in range(5, 8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    times.sort()
    print(f"#stress {w.dialect} n {len(times)} p50 {times[len(times) // 2] * 1000:.0f} p95 {times[int(len(times) * .95)] * 1000:.0f} "
          f"max {times[-1] * 1000:.0f} ms {dict(codes)}")
    assert not [k for k in codes if "(" in k[1]], codes
    assert _checks(w, places[0], w.y) <= 1
