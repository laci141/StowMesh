"""Simultaneous openings of the Move tile. Synthetic data only, no ledger, isolated DB."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import perf_counter

import pytest

from stowmesh.api.auth import register_device, issue_token, set_pin
from stowmesh.ddl import install
from stowmesh.domain import _insert
from tests.conftest import DIALECTS
from tests.dbs import fresh_db
from tests.test_putaway_scale import Site, _bulk


@pytest.mark.parametrize("dialect", DIALECTS)
def test_concurrent_home_tiles(dialect):
    db = fresh_db(dialect, db="sm_v19_tiles")
    try:
        install(db)
        site = Site(db, 3)
        _prepare(site)
        _measure(site)
    finally:
        db.close()


def _prepare(site):
    with site.db.begin() as c:
        codes = [f"H{i%6}-{i//6:05}" for i in range(14000)]
        loc = site.places(c, codes)
        for i in range(1, 6):
            z = _insert(c, "zone", dict(warehouse_id=site.wh, code=f"H{i}", name=f"Hall {i}"))
            c.execute("UPDATE stowmesh.location SET zone_id=%(z)s WHERE code LIKE %(p)s", {"z": z, "p": f"H{i}-%"})
        ramp = site.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = site.items(c, 34000)
        home = [loc[codes[i%10300]] for i in range(25000)]
        site.stock(c, lots, list(zip(items, home)))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[i], items[i], site.wh, 5, site.uid) for i in range(2000)])
        site.stock(c, lots, [(it, ramp) for it in items[:2000]])


def _measure(site):
    headers = []
    for i in range(40):
        user, device = f"op{i}", f"SC-{i}"
        with site.db.begin() as c:
            uid = _insert(c, "app_user", dict(login=user, display_name=user))
            _insert(c, "user_role", dict(user_id=uid, role="receiver"), returning=False)
        register_device(site.db, device)
        set_pin(site.db, user, "123456")
        r = site.client.post("/v1/auth/login", json={"login": user, "pin": "123456"},
                             headers={"Authorization": f"Bearer {issue_token(site.db, device)}"})
        headers.append({"Authorization": "Bearer " + r.json()["token"]})

    def get(i):
        start.wait(timeout=30)
        t = perf_counter()
        r = site.client.get("/v1/work/putaway", headers=headers[i])
        return perf_counter() - t, r.status_code, r.json().get("total")

    failed = []
    for ttl in (15, 0):
        with site.db.begin() as c:
            if not ttl:
                _insert(c, "setting", dict(warehouse_id=site.wh, name="putaway_reserve_min", value="0"), returning=False)
        site.get()
        for n in (1, 10, 40, 40):
            start = Barrier(n)
            with ThreadPoolExecutor(n) as pool:
                results = list(pool.map(get, range(n)))
            t = sorted(row[0] for row in results)
            print("ttl, workers, p95, max, codes", ttl, n, round(t[(95*n-1)//100], 3),
                  round(t[-1], 3), Counter(row[1] for row in results), flush=True)
            failed.extend(x for x in results if x[1:] != (200, 2000))
    assert not failed, failed
