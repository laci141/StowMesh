"""Review v19 T3 (M2): the move list at the size of real warehouses. A distribution warehouse (14 000 places, 3 600 of
them empty, 2 000 rows on the ramp, the first page all items whose places are full — the nearest empty place for each)
and a workshop (1 600 rows on the receipt location, 10 000 adopted labels as tags, every item on two places — the
nearest place by the source for each). GET /v1/work/putaway answers within a second, says the right total and finds
an item beyond the limit. The data are written directly (no movements), so the module has its own database and no
invariant check."""
import random
import time

import pytest
from fastapi.testclient import TestClient

from stowmesh import putaway as putaway_mod
from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.ddl import install
from stowmesh.domain import _insert
from tests.conftest import DIALECTS
from tests.dbs import fresh_db

S = "stowmesh"
LIMIT_S = 1.0


def _bulk(c, table, cols, rows, chunk=500):
    """Rows of numbers and plain codes as literals in chunks (SQL Server allows 1000 rows and 2100 parameters)."""
    def lit(v):
        return "NULL" if v is None else (str(v) if isinstance(v, int) else f"'{v}'")
    for i in range(0, len(rows), chunk):
        values = ", ".join("(" + ", ".join(lit(v) for v in r) + ")" for r in rows[i:i + chunk])
        c.execute(f"INSERT INTO {S}.{table} ({', '.join(cols)}) VALUES {values}")


def _ids(c, sql, p=None):
    return {r[1]: r[0] for r in (tuple(x.values()) for x in c.all(sql, p))}


class Site:
    def __init__(self, db, n):
        self.db = db
        with db.begin() as c:
            self.wh = _insert(c, "warehouse", dict(code=f"W{n}", name="Sklad"))
            self.zone = _insert(c, "zone", dict(warehouse_id=self.wh, code="A", name="Regály"))
            self.owner = _insert(c, "owner", dict(code=f"O{n}", name="Owner"))
            self.uid = _insert(c, "app_user", dict(login=f"jano{n}", display_name="Jano"))
            _insert(c, "user_role", dict(user_id=self.uid, role="receiver"), returning=False)
        register_device(db, f"RF-0{n}")
        set_pin(db, f"jano{n}", "123456")
        self.client = TestClient(create_app(db))
        token = self.client.post("/v1/auth/login", json={"login": f"jano{n}", "pin": "123456"},
                                 headers={"Authorization": f"Bearer {issue_token(db, f'RF-0{n}')}"}).json()["token"]
        self.h = {"Authorization": f"Bearer {token}"}

    def places(self, c, codes, kind="storage"):
        _bulk(c, "location", ("warehouse_id", "zone_id", "code", "kind", "walk_seq"),
              [(self.wh, self.zone, code, kind, i) for i, code in enumerate(codes)])
        return _ids(c, f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s AND kind = %(k)s",
                    {"w": self.wh, "k": kind})

    def items(self, c, n):
        _bulk(c, "item", ("owner_id", "sku", "name"), [(self.owner, f"P{i:05d}", f"Item {i}") for i in range(n)])
        items = _ids(c, f"SELECT id, sku FROM {S}.item WHERE owner_id = %(o)s", {"o": self.owner})
        ids = [items[f"P{i:05d}"] for i in range(n)]
        _bulk(c, "lot", ("item_id",), [(i,) for i in ids])
        lots = {r.item_id: r.id for r in c.all(f"SELECT id, item_id FROM {S}.lot")}
        return ids, lots

    def stock(self, c, lots, rows, tag=False):
        """rows: (item, location); tag = the locations are tags of the item."""
        _bulk(c, "stock", ("warehouse_id", "item_id", "lot_id", "location_id", "tag_item_id", "qty"),
              [(self.wh, it, lots[it], loc, it if tag else None, 5) for it, loc in rows])

    def get(self, **params):
        t = time.perf_counter()
        r = self.client.get("/v1/work/putaway", headers=self.h, params={"warehouse_id": self.wh, **params})
        assert r.status_code == 200, r.text
        return r.json(), time.perf_counter() - t


@pytest.fixture(scope="module", params=DIALECTS)
def db(request):
    d = fresh_db(request.param, db="sm_putaway_scale")
    install(d)
    yield d
    d.close()


def _timed(site, **params):
    """The best of two openings after the first one. The first one loads the code paths — it gets twice the time."""
    _, first = site.get(**params)
    assert first < 2 * LIMIT_S, f"the first GET /work/putaway took {first:.2f} s"
    return min((site.get(**params) for _ in range(2)), key=lambda x: x[1])


def test_T3_distribution_warehouse(db):
    site = Site(db, 1)
    rnd = random.Random(1)
    with db.begin() as c:
        codes = [f"H{h}-{a:02d}-{r:02d}-{lv}" for h in range(1, 5) for a in range(1, 36) for r in range(1, 21)
                 for lv in range(1, 6)]
        loc = site.places(c, codes)
        ramp = site.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = site.items(c, 13000)
        shelf = list(codes)
        rnd.shuffle(shelf)
        home = {items[i]: loc[shelf[i]] for i in range(10400)}            # 3 600 places stay empty
        site.stock(c, lots, list(home.items()))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[items[i]], items[i], site.wh, 5, site.uid) for i in range(1000)])
        # the ramp: first 1 000 items with full places (each needs an empty place), 500 lying elsewhere, 500 new
        on_ramp = [items[i] for i in list(range(1000)) + list(range(1000, 1500)) + list(range(10400, 10900))]
        site.stock(c, lots, [(it, ramp) for it in on_ramp])
    body, took = _timed(site, limit=200)                             # more than the page of the app (30)
    rows = body["rows"]
    assert body["total"] == 2000 and len(rows) == 200
    empty = [r["suggestion"]["location_code"] for r in rows if r["suggestion"]["rule"] == "empty_near"]
    assert len(empty) == 200 and len(set(empty)) == 200          # each item its own empty place
    assert took < LIMIT_S, f"GET /work/putaway took {took:.2f} s"
    last = on_ramp[-1]
    found, took = _timed(site, item_id=[last])
    assert [r["item_id"] for r in found["rows"]] == [last] and found["rows"][0]["suggestion"]["location_id"] is None
    assert took < LIMIT_S


def test_B1v4_every_place_has_a_capacity(db):
    """B1 variant 4 (Z100): 14 000 places, each with a capacity — the places of the items take 7, the goods on the ramp
    (5) do not fit to them (5 + 5); of the 3 600 empty places every other one takes 4, too few. Each row gets its own
    empty place that takes 10, within the time of a warehouse without capacities."""
    site = Site(db, 5)
    rnd = random.Random(3)
    with db.begin() as c:
        codes = [f"C{h}-{a:02d}-{r:02d}-{lv}" for h in range(1, 5) for a in range(1, 36) for r in range(1, 21)
                 for lv in range(1, 6)]
        shelf = list(codes)
        rnd.shuffle(shelf)
        homes = set(shelf[:10400])
        empty = [x for x in codes if x not in homes]
        room = {x: 7 for x in homes} | {x: 4 if i % 2 else 10 for i, x in enumerate(empty)}
        _bulk(c, "location", ("warehouse_id", "zone_id", "code", "kind", "walk_seq", "max_qty"),
              [(site.wh, site.zone, x, "storage", i, room[x]) for i, x in enumerate(codes)])
        loc = _ids(c, f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s AND kind = 'storage'",
                   {"w": site.wh})
        ramp = site.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = site.items(c, 13000)
        site.stock(c, lots, [(items[i], loc[shelf[i]]) for i in range(10400)])
        site.stock(c, lots, [(items[i], ramp) for i in range(2000)])
    body, took = _timed(site, limit=200)
    got = [r["suggestion"] for r in body["rows"]]
    assert len(got) == 200 and {s["rule"] for s in got} == {"empty_near"}
    codes = [s["location_code"] for s in got]
    assert len(set(codes)) == 200 and {room[x] for x in codes} == {10}
    assert took < LIMIT_S, f"GET /work/putaway took {took:.2f} s"


def test_T3_workshop(db):
    site = Site(db, 2)
    with db.begin() as c:
        codes = [f"R{r:02d}-{s:02d}" for r in range(1, 41) for s in range(1, 51)]
        loc = site.places(c, codes + ["PREVZATIE"])
        _insert(c, "setting", dict(warehouse_id=site.wh, name="receipt_location", value="PREVZATIE"), returning=False)
        items, lots = site.items(c, 5000)
        tags = []
        for i, it in enumerate(items):                    # 10 000 adopted labels: every item in two tags
            for k in (0, 1):
                tags.append((site.wh, f"D{2 * i + k:07d}", "tag", loc[codes[(7 * i + 1000 * k) % len(codes)]],
                             "storage", it))
        _bulk(c, "location", ("warehouse_id", "code", "kind", "parent_id", "parent_kind", "tag_item_id"), tags)
        tag_ids = _ids(c, f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s AND kind = 'tag'",
                       {"w": site.wh})
        site.stock(c, lots, [(t[5], tag_ids[t[1]]) for t in tags], tag=True)
        site.stock(c, lots, [(items[i], loc["PREVZATIE"]) for i in range(1600)])
    body, took = _timed(site, limit=200)
    rows = body["rows"]
    assert body["total"] == 1600 and len(rows) == 200
    assert {r["suggestion"]["rule"] for r in rows} == {"same_item"} and all(len(r["suggestion"]["others"]) == 1
                                                                           for r in rows)
    assert took < LIMIT_S, f"GET /work/putaway took {took:.2f} s"
    found, took = _timed(site, item_id=[items[1599]])
    assert [r["item_id"] for r in found["rows"]] == [items[1599]]
    assert took < LIMIT_S


def test_V5_many_workers_open_the_app_at_once(db):
    """Review v19 V5: at the start of a shift 40 workers open the app at once — the counter of the move tile is only a
    count (no list, no suggestion) and answers every one; 10 open the list itself at once and each gets it; neither
    writes a reservation (before the fix: deadlocks on putaway_reserve, answers 500 and 503)."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    site = Site(db, 3)
    with db.begin() as c:
        codes = [f"Q{i % 4}-{i // 4:04d}" for i in range(4000)]
        loc = site.places(c, codes)
        ramp = site.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = site.items(c, 3000)
        site.stock(c, lots, [(items[i], loc[codes[i]]) for i in range(3000)])
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(loc[codes[i]], items[i], site.wh, 5, site.uid) for i in range(500)])
        site.stock(c, lots, [(it, ramp) for it in items[:500]])
    headers = []
    for i in range(40):
        with db.begin() as c:
            uid = _insert(c, "app_user", dict(login=f"op{i}", display_name=f"Op {i}"))
            _insert(c, "user_role", dict(user_id=uid, role="receiver"), returning=False)
        register_device(db, f"SC-{i}")
        set_pin(db, f"op{i}", "123456")
        r = site.client.post("/v1/auth/login", json={"login": f"op{i}", "pin": "123456"},
                             headers={"Authorization": f"Bearer {issue_token(db, f'SC-{i}')}"})
        headers.append({"Authorization": "Bearer " + r.json()["token"]})

    def at_once(n, path, params=None):
        start = Barrier(n)

        def get(i):
            start.wait(timeout=30)
            r = site.client.get(path, headers=headers[i], params={"warehouse_id": site.wh, **(params or {})})
            return r.status_code, r.json().get("total"), len(r.json().get("rows") or [])
        with ThreadPoolExecutor(n) as pool:
            return list(pool.map(get, range(n)))
    assert set(at_once(40, "/v1/work/putaway/count")) == {(200, 500, 0)}
    assert set(at_once(10, "/v1/work/putaway")) == {(200, 500, 30)}                 # the page (review v19 #2 A4)
    assert set(at_once(10, "/v1/work/putaway", {"limit": 200})) == {(200, 500, 200)}
    with db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.putaway_reserve") == 0


def test_A4_twenty_workers_open_the_ramp_at_once(db):
    """AI review v19 #2 A4 (the reviewer's test, adapted): warehouse A — 14 000 places, 2 000 rows on the ramp, the
    first 1 000 items with full places. 20 workers open the move list at the same moment in one server process: every
    answer 200, a page of 30 rows with suggestions, each within 2 s, nothing reserved (before: 200 rows with suggestions
    each, median 4.4 s on PostgreSQL, 24 s on MariaDB, 37 s on SQL Server)."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    site = Site(db, 4)
    rnd = random.Random(1)
    with db.begin() as c:
        codes = [f"H{h}-{a:02d}-{r:02d}-{lv}" for h in range(1, 5) for a in range(1, 36) for r in range(1, 21)
                 for lv in range(1, 6)]
        loc = site.places(c, [f"W4{x}" for x in codes])
        ramp = site.places(c, ["W4RAMPA"], kind="receiving")["W4RAMPA"]
        items, lots = site.items(c, 13000)
        shelf = [f"W4{x}" for x in codes]
        rnd.shuffle(shelf)
        home = {items[i]: loc[shelf[i]] for i in range(10400)}
        site.stock(c, lots, list(home.items()))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[items[i]], items[i], site.wh, 5, site.uid) for i in range(1000)])
        site.stock(c, lots, [(items[i], ramp) for i in range(2000)])
    headers = [site.h]
    for i in range(1, 20):
        with db.begin() as c:
            uid = _insert(c, "app_user", dict(login=f"a4w{i}", display_name=f"W {i}"))
            _insert(c, "user_role", dict(user_id=uid, role="receiver"), returning=False)
        register_device(db, f"A4-{i}")
        set_pin(db, f"a4w{i}", "123456")
        r = site.client.post("/v1/auth/login", json={"login": f"a4w{i}", "pin": "123456"},
                             headers={"Authorization": f"Bearer {issue_token(db, f'A4-{i}')}"})
        headers.append({"Authorization": "Bearer " + r.json()["token"]})
    site.get()                                                       # the code paths loaded once
    start = Barrier(20)

    def get(i):
        start.wait(timeout=30)
        t = time.perf_counter()
        r = site.client.get("/v1/work/putaway", headers=headers[i], params={"warehouse_id": site.wh})
        took = time.perf_counter() - t
        return r.status_code, took, len(r.json().get("rows") or []), r.json().get("total")
    best = None
    for _ in range(3):                                              # a busy machine is not a slow list: the best of three
        putaway_mod._EMPTIES.clear()                                 # the empty places not read yet by anyone
        with ThreadPoolExecutor(20) as pool:
            got = list(pool.map(get, range(20)))
        slow = sorted(g[1] for g in got)
        print(f"\n{db.dialect}: 20 parallel GET /work/putaway: max {slow[-1]:.2f} s, median {slow[10]:.2f} s")
        assert {(g[0], g[2], g[3]) for g in got} == {(200, 30, 2000)}
        best = min(best or slow[-1], slow[-1])
        if best < 2.0:
            break
    with db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.putaway_reserve WHERE warehouse_id = %(w)s", {"w": site.wh}) == 0
    assert best < 2.0, f"the slowest of 20 parallel reads took {best:.2f} s in the best of three runs"


@pytest.mark.parametrize("dialect", DIALECTS)
def test_statistics_older_than_the_data(dialect):
    """The first goods of a new warehouse come faster than the database refreshes its statistics: they still say that
    the tables are empty. The list answers in time also then (before: SQL Server read the stock again for every place —
    120 s; CI run 51645737806 took 90 s)."""
    db = fresh_db(dialect, db="sm_putaway_stale")
    install(db)
    with db.connect(autocommit=True) as c:
        if dialect == "mssql":
            c.execute("ALTER DATABASE sm_putaway_stale SET AUTO_UPDATE_STATISTICS OFF")
            c.execute("ALTER DATABASE sm_putaway_stale SET AUTO_CREATE_STATISTICS OFF")
        for t in ("stock", "location", "lot", "item"):
            if dialect == "postgresql":
                c.execute(f"ALTER TABLE {S}.{t} SET (autovacuum_enabled = false)")
            elif dialect == "mssql":
                c.execute(f"UPDATE STATISTICS {S}.{t}")
    site = Site(db, 1)
    rnd = random.Random(1)
    with db.begin() as c:
        codes = [f"H{h}-{a:02d}-{r:02d}-{lv}" for h in range(1, 5) for a in range(1, 36) for r in range(1, 21)
                 for lv in range(1, 6)]
        loc = site.places(c, codes)
        ramp = site.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = site.items(c, 13000)
        shelf = list(codes)
        rnd.shuffle(shelf)
        home = {items[i]: loc[shelf[i]] for i in range(10400)}
        site.stock(c, lots, list(home.items()))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[items[i]], items[i], site.wh, 5, site.uid) for i in range(1000)])
        site.stock(c, lots, [(items[i], ramp) for i in range(2000)])
    body, took = site.get()
    db.close()
    assert body["total"] == 2000
    assert {r["suggestion"]["rule"] for r in body["rows"]} == {"empty_near"}
    assert took < 5, f"GET /work/putaway took {took:.2f} s"
