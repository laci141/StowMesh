"""Synthetic warehouse (tools/synth.py): same seed = same warehouse, invented data has the right shape and the
scenario can be loaded in bulk and through domain commands on both databases without invariant-checker findings."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from stowmesh import calibrate, picksim, route, waves
from stowmesh.core import PICKABLE
from stowmesh.db import MS, PG
from tools import synth
from tools.fill_builder import local

# Fingerprint of the tiny scenario with seed 1. Changes only on an intentional generator change — then bump
# GENERATOR_VERSION and rewrite the fingerprint. Same fingerprint on Windows and Linux (CI) = platform independent.
TINY_SEED1 = "dec8ef8f971991737f71a585b09750a9e94f02be14ae10d108af39cb63e6a608"


@pytest.fixture(scope="module")
def tiny():
    return synth.generate(1, "tiny")


def test_same_seed_same_warehouse(tiny):
    assert tiny.digest == synth.generate(1, "tiny").digest == TINY_SEED1
    assert synth.generate(2, "tiny").digest != tiny.digest
    assert synth.generate(1, "tiny", ["days=4"]).digest != tiny.digest
    # changing operations does not change the world (people, items, locations have their own random streams)
    other = synth.generate(1, "tiny", ["orders_per_day=30"])
    assert [w.display for w in other.world.workers] == [w.display for w in tiny.world.workers]
    assert [i.sku for i in other.world.items] == [i.sku for i in tiny.world.items]


def test_invented_data_shape():
    sc = synth.generate(2, "small", ["days=30"])
    w = sc.world
    logins = [x.login for x in w.workers]
    assert len(set(logins)) == len(logins) and all(x.isascii() and x.islower() for x in logins)
    people = [synth.person(synth.Rng(9, "t", k)) for k in range(300)]
    accented = sum(1 for f, s in people if not (f + s).isascii())
    assert 0.2 < accented / len(people) < 0.5                     # about a third of names with diacritics
    assert len({i.sku for i in w.items}) == len(w.items)
    eans = [e for i in w.items for e in i.eans]
    assert len(set(eans)) == len(eans)
    assert all(len(e) == 13 and e[0] == "2" and synth.ean13(e[:12]) == e for e in eans)
    codes = [c for c, _ in w.locations]
    assert len(set(codes)) == len(codes) and all(len(c) <= 20 for c in codes)
    sscc = [s for o in sc.orders for s in o.sscc]
    assert len(set(sscc)) == len(sscc) and all(len(s) == 18 and synth.sscc18(s[:17]) == s for s in sscc)
    # operations also include cancellations, new document versions, pallet-slot replenishment and planted shortages
    assert sc.stats["orders cancelled (before)"] + sc.stats["orders cancelled (during)"] > 0
    assert any(o.first_lines for o in sc.orders) and sc.shrink and sc.moves


@pytest.mark.parametrize("dialect", (PG, MS))
def test_bulk_fill(tiny, dialect, tmp_path):
    res = synth.bulk(tiny, "sm_test_synth_bulk", (dialect,), quiet=True, rows=str(tmp_path))
    ok, found = res[dialect]
    assert ok, found
    st = res["stats"]
    assert "opening stock: pieces" not in st                       # the scenario is consistent with itself
    # every planted piece is found: by a recount after "Not found" during history or by the final count
    assert st.get("final count: shortage pieces", 0) - st.get("counts during history: pieces", 0) \
        == sum(x[3] for x in tiny.shrink)


def _morning_preview(db, dr):
    """Morning after the scenario: ERP allocates the overnight orders and the supervisor views a preview of active rules
    and a comparison with the "each order separately" rule."""
    with db.connect() as c:
        heads = c.all("SELECT erp_doc_no, channel, carrier_code, due_at, attrs FROM stowmesh.outbound_order "
                      "ORDER BY erp_doc_no")
        new = c.column("SELECT id FROM stowmesh.outbound_order WHERE status = 'new' ORDER BY id")
    for oid in new:
        dr.erp("allocate", order_id=oid)
    with db.connect() as c:
        cur = waves.preview(c, dr.wh)
        alt = waves.preview(c, dr.wh, rules=[{"name": "One by one", "pick": "discrete"}])
        # returned goods: lots from returns — how many pieces are on hold and how many were already shipped again
        ret = ("SELECT l.id FROM stowmesh.lot l JOIN stowmesh.inbound_line il ON il.id = l.inbound_line_id "
               "JOIN stowmesh.inbound_order io ON io.id = il.order_id WHERE io.kind = 'customer_return'")
        returns = {"held": c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM stowmesh.stock WHERE hold_code IS NOT NULL "
                                    f"AND lot_id IN ({ret})"),
                   "sellable": c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM stowmesh.stock WHERE hold_code IS NULL "
                                        f"AND location_id IS NOT NULL AND lot_id IN ({ret})")}
        back = c.all(f"SELECT s.item_id, i.sku FROM stowmesh.stock s JOIN stowmesh.item i ON i.id = s.item_id "
                     f"WHERE s.hold_code IS NULL AND s.qty > s.allocated_qty AND s.lot_id IN ({ret}) ORDER BY s.id")
        free = back and c.scalar("SELECT SUM(qty - allocated_qty) FROM stowmesh.stock WHERE item_id = %(i)s "
                                 "AND hold_code IS NULL AND location_id IS NOT NULL", {"i": back[0].item_id})
    if back:      # reshipping: an order for all free stock of the item also takes pieces from the return
        o = dr.erp("create_outbound_order", warehouse_id=dr.wh, erp_system_id=dr.erp_id, erp_doc_id="REISSUE",
                   erp_doc_no="REISSUE", lines=[("1", back[0].sku, int(free))])
        dr.erp("allocate", order_id=o["order_id"])
        with db.connect() as c:
            returns["reissued"] = c.scalar(
                f"SELECT COALESCE(SUM(a.qty), 0) FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                f"WHERE a.order_id = %(o)s AND a.status = 'open' AND s.lot_id IN ({ret})", {"o": o["order_id"]})
    return {"heads": [(h.erp_doc_no, h.channel, h.carrier_code, h.due_at.astimezone(timezone.utc).replace(tzinfo=None),
                       json.loads(h.attrs) if h.attrs else None) for h in heads],
            "new": len(new), "cur": cur, "alt": {k: alt[k] for k in ("orders", "runs", "total_s", "total_m", "current",
                                                                      "diff")},
            "returns": {k: int(v) for k, v in returns.items()}, "fefo": _fefo(db, dr.sc),
            "scope": _work_scope(db, dr),
            # the morning wave is worked by the rules (E4: batch, merge, shared parcels); the cage profile
            # has the wave already split among workers in _work_scope
            "wave": None if dr.w.profile.restricted_zones else dr.work_wave(),
            "history": _history_places(db, dr)}            # only after the wave (cart picking is in history)


def _scenario_created(c, dr, day, tz):
    """U16: created_at of orders is the real test run time (DB now()), different on PG and MSSQL. For simulation it is
    replaced (no commit) by scenario time: creation hour and minute on sim days, older days that many days earlier."""
    created = {o.doc: o.created for o in dr.sc.orders}
    last = max(t.date() for t in created.values())
    for r in c.all("SELECT id, erp_doc_no FROM stowmesh.outbound_order WHERE warehouse_id = %(w)s", {"w": dr.wh}):
        t = created.get(r.erp_doc_no)
        if t is not None:
            at = datetime.combine(day - (last - t.date()), t.time(), tz)
            c.execute("UPDATE stowmesh.outbound_order SET created_at = %(t)s WHERE id = %(i)s", {"t": at, "i": r.id})


def _history_places(db, dr):
    """Simulation on history after the morning wave: simulation and calibration use the rack place goods came from —
    for cart picking (batch, merge) the rack → cart move, not the pick from cart to parcel at sorting or merge."""
    wh = dr.wh
    with db.connect() as c:
        kind = dict((r.id, r.effective_kind) for r in c.all("SELECT id, effective_kind FROM stowmesh.location_effective"))
        last = c.scalar("SELECT MAX(occurred_at) FROM stowmesh.stock_movement WHERE kind = 'pick'")
        day = last.astimezone(picksim._tz(c, wh)).date()
        carted = set(c.column(
            "SELECT DISTINCT m.outbound_line_id FROM stowmesh.stock_movement m JOIN stowmesh.location_effective le "
            "ON le.id = m.to_location_id WHERE m.kind = 'move' AND m.outbound_line_id IS NOT NULL "
            "AND le.effective_kind = 'cart'"))
        _, by_order, _ = picksim.day_tasks(c, wh, day)
        tasks = [t for ts in by_order.values() for t in ts]
        # hourly release (default) by scenario creation time — the same on both databases
        _scenario_created(c, dr, day, picksim._tz(c, wh))
        sim = picksim.simulate_day(c, wh, day)
        one = picksim.simulate_day(c, wh, day, rules=[{"name": "One by one", "pick": "discrete"}])
        c.rollback()
        a = picksim.datetime.combine(day, picksim.time(0), picksim._tz(c, wh))
        stops = calibrate._stops(c, wh, a, a + timedelta(days=1))
    return {"carted": len(carted), "carted_in_day": sum(1 for t in tasks if t["task_id"] in carted),
            "place_kinds": sorted({kind[p] for t in tasks for p in t["places"]}),
            "stop_kinds": sorted({kind[s["loc"]] for s in stops}), "stops": len(stops),
            "runs": sim["runs"], "lines": sim["lines"], "meters": sim["meters"], "orders": sim["orders"],
            "work_s": sim["work_s"],
            "one": {k: one[k] for k in ("orders", "runs", "lines", "meters", "work_s")}}


def _work_scope(db, dr):
    """Work scope (cage profile): the supervisor releases morning orders into a wave; a worker without cage access takes
    "Next work" while there is any (the supervisor reassigns a taken run to himself) and must not get a run with cage
    goods — those stay for the authorized worker."""
    prof = dr.w.profile
    if not prof.restricted_zones:
        return None

    def zones(run_id):
        with db.connect() as c:
            return set(c.column(
                "SELECT DISTINCT z.code FROM stowmesh.task t JOIN stowmesh.allocation a ON a.task_id = t.id "
                "JOIN stowmesh.stock s ON s.id = a.stock_id JOIN stowmesh.location l ON l.id = s.location_id "
                "JOIN stowmesh.zone z ON z.id = l.zone_id WHERE t.pick_run_id = %(r)s AND a.status = 'open'",
                {"r": run_id}))

    with db.connect() as c:
        ids = c.column("SELECT id FROM stowmesh.outbound_order WHERE status = 'allocated' AND wave_id IS NULL "
                       "ORDER BY id")
    boss_id = dr.user[dr.boss][0]
    dr.do(dr.boss, "create_wave", device=False, warehouse_id=dr.wh, order_ids=ids, release=True)
    restricted, cleared = dr.w.workers[-1].login, dr.w.workers[1].login
    took = []
    while True:
        r = dr.do(restricted, "take_next_run", device=False, warehouse_id=dr.wh)
        if not r.get("run_id"):
            break
        took.append(zones(r["run_id"]))
        dr.do(dr.boss, "assign_run", device=False, run_id=r["run_id"], user_id=boss_id)
    k = set(prof.restricted_zones)
    with db.connect() as c:
        runs = c.all("SELECT * FROM stowmesh.pick_run WHERE status = 'open' ORDER BY id")
        left = [zones(r.id) for r in runs]
        # cage runs may wait for a previous part (pass), so check work scope directly: authorized may, the other not
        m = route.model(c, dr.wh)
        cage = [r for r, z in zip(runs, left) if z & k]
        allowed = {who: sum(1 for r in cage if waves._run_allowed(c, r, *waves._scope(c, dr.user[who][0], dr.wh),
                                                                  None, m))
                   for who in (restricted, cleared)}
    return {"took": len(took), "took_restricted": sum(1 for z in took if z & k), "left": len(left),
            "left_restricted": len(cage), "cleared_restricted": allowed[cleared],
            "restricted_allowed": allowed[restricted]}


def _lot_dates(db):
    with db.connect() as c:
        return c.scalar("SELECT COUNT(*) FROM stowmesh.lot WHERE best_before IS NOT NULL")


def _fefo(db, sc):
    """Allocations vs lot expiry dates per the scenario (independent of the core, P1): how many open allocations sit
    on a lot expiring later than free usable stock of that item on the rack, and how many on an expired lot."""
    bb = {(d.doc, n): v for d in sc.inbound for n, v in d.best_before.items()}
    if not bb:
        return None
    with db.connect() as c:
        lots = {r.id: bb.get((r.erp_doc_id, r.erp_line_id)) for r in c.all(
            "SELECT l.id, io.erp_doc_id, il.erp_line_id FROM stowmesh.lot l "
            "JOIN stowmesh.inbound_line il ON il.id = l.inbound_line_id "
            "JOIN stowmesh.inbound_order io ON io.id = il.order_id")}
        alloc = c.all("SELECT a.item_id, s.lot_id FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                      "WHERE a.status = 'open' ORDER BY a.id")
        free = c.all("SELECT s.item_id, s.lot_id FROM stowmesh.stock s "
                     "JOIN stowmesh.location_effective le ON le.id = s.location_id "
                     "JOIN stowmesh.lot l ON l.id = s.lot_id WHERE s.hold_code IS NULL AND s.qty > s.allocated_qty "
                     "AND le.effective_kind IN ('storage', 'pick') "
                     "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)")
    today = sc.horizon.date() + timedelta(days=1)
    earliest = {}
    for r in free:
        if lots.get(r.lot_id) and lots[r.lot_id] >= today:
            earliest[r.item_id] = min(earliest.get(r.item_id, lots[r.lot_id]), lots[r.lot_id])
    dated = [(a.item_id, lots[a.lot_id]) for a in alloc if lots.get(a.lot_id)]
    return {"allocations": len(dated), "later_than_free": sum(1 for i, d in dated if d > earliest.get(i, d)),
            "expired": sum(1 for _, d in dated if d < today)}


def _rule_use(cur):
    """Rule -> largest number of orders in one cart run of that rule (preview)."""
    use = {}
    for x in cur["runs"]:
        use[x["rule"]] = max(use.get(x["rule"], 0), len(x["orders"]))
    return use


# tiny with a larger backlog: in the morning there must be a b2b order without pallet goods (rule "Garage route")
DOMAIN_SET = ["orders_per_day=14"]


def test_domain_fill():
    tiny = synth.generate(1, "tiny", DOMAIN_SET)
    res = synth.domain(tiny, "sm_test_synth_domain", then=_morning_preview)
    pg, ms = res[PG], res[MS]
    for r in (pg, ms):
        assert r["invariants"] == {} and r["errors"] == {}, r
        assert r["calls"]["ship_order"] > 0 and r["calls"]["planted shortage"] > 0
    assert pg["calls"] == ms["calls"] and pg["found"] == ms["found"]      # same course on both databases
    # order header from ERP (channel, carrier, ship time, attrs) is in the database as the scenario invented it
    want = sorted((o.doc, o.channel, o.carrier, local(o.due_at).astimezone(timezone.utc).replace(tzinfo=None), o.attrs)
                  for o in tiny.orders)
    assert pg["then"]["heads"] == ms["then"]["heads"] == want
    assert {o.channel for o in tiny.orders} == {"b2b", "web", "counter"}
    # preview: overnight orders in the backlog, cart runs by rules with time and metres from the spatial model
    pv = pg["then"]
    cur, alt = pv["cur"], pv["alt"]
    assert pv["new"] >= 3 and cur["orders"] >= 3
    assert cur["runs"] and all(r["estimated_m"] > 0 and r["estimated_s"] > 0 for r in cur["runs"])
    assert {r["rule"] for r in cur["runs"]} <= {r["name"] for r in synth.PROFILES["parts"].pick_rules}
    assert cur["total_m"] == round(sum(r["estimated_m"] for r in cur["runs"]), 1)
    # comparison: "each order separately" = one cart run per order; difference vs the active rules
    assert alt["orders"] == cur["orders"] and len(alt["runs"]) == alt["orders"]
    assert alt["current"] == {"orders": cur["orders"], "runs": len(cur["runs"]), "total_s": cur["total_s"],
                              "total_m": cur["total_m"]}
    assert alt["diff"] == {"runs": len(alt["runs"]) - len(cur["runs"]), "s": round(alt["total_s"] - cur["total_s"], 1),
                           "m": round(alt["total_m"] - cur["total_m"], 1)}
    assert pg["then"]["cur"] | {"warehouse_id": 0} == ms["then"]["cur"] | {"warehouse_id": 0}
    assert pg["then"]["alt"] == ms["then"]["alt"] and pg["then"]["wave"] == ms["then"]["wave"]
    for r in (pg, ms):
        _check_core("parts", r)


# Fingerprints of tiny with seed 1 for the other profiles (tools/synth_profiles.py) — same on every platform
PROFILE_SEED1 = {
    "campus": "a016e80db9103635f63cc71210ad9e6501af210542e7e1625c89df9f4e88fac1",
    "books": "fe8bf5acf301a2abdb3d67bbd868c497c46ee9acb1c707df3533dee17d571bdc",
    "fashion": "2754ab755d0fc9a3e8d466034a9ad9d6f7a6fa1869c52d58d0a9ea2275099858",
    "food": "9be080a21b0ea72715a8651c542bc43596f8ea63dd3e7378b6c92cb956e663b1",
    "pallet": "b5a651332941d1b4b6129408505eba67dc355474163822cc1ef9816d9ce0773f",
    "electronics": "d5861b22bdd96e4a8524c5fa14440d0345b32a675360418cec1f98118a878636",
}
# tiny size change so the profile specifics have time to show (returns come only after shipping, damaged are rare,
# the backlog should have more single-piece orders than the small cart has compartments)
CART_PROFILES = {"books", "food"}     # morning wave picks onto a cart (batch + sorting, concurrent parts + merge)
PROFILE_SET = {"fashion": ["days=6", "orders_per_day=16"], "electronics": ["days=6", "orders_per_day=14"],
               "pallet": ["days=5", "orders_per_day=18"],   # morning: 2 orders of one store (handling_unit)
               "food": ["orders_per_day=14"],   # food: expired goods are not shipped (P1), morning needs 2 restaurants
               "books": ["days=4", "orders_per_day=14"]}   # morning: 3 single-piece web (batch), 2× a pair of orders
                                                           # of a customer with one carrier that day (shared parcel)
# what the profile scenario must contain to exercise its specifics
PROFILE_STATS = {
    "campus": ("picks in another building", "orders channel b2b"),
    "books": ("orders with a preorder", "orders channel web", "orders channel b2b"),
    "fashion": ("returns", "returns: pieces back to stock", "returns: damaged pieces"),
    "food": ("lots with a use-by date", "lots with a short shelf life", "orders channel horeca"),
    "pallet": ("orders channel wholesale", "orders channel b2b", "orders channel counter"),
    "electronics": ("returns", "returns: damaged pieces", "orders channel b2b", "orders channel counter"),
}
# what the core must actually do with the profile; a rule must not get lost in the catch-all "Other"
PROFILE_CORE = {
    # rule -> minimum number of orders in its largest cart run of the morning preview
    "rules": {
        "parts": {"Counter pickup": 1, "Garage route": 1, "Pallet goods": 1},
        "campus": {"Counter pickup": 1, "Second building": 1},
        "books": {"Web single": 2, "Bookshop": 1},                  # cluster TOTE12 with more orders, bookshops
        "fashion": {"Single item": 7, "Boutique": 1},               # TOTE16: more orders than TOTE6 has compartments
        "food": {"Cash and carry": 1, "Restaurant": 2, "Store by unit": 1},
        "pallet": {"Own pickup": 1, "Wholesale pallets": 1, "Store cartons": 2},   # handling_unit merging
        "electronics": {"Store pickup": 1, "Business": 1, "Big goods": 1, "Web small": 2},
    },
    # rule -> minimum number of parts of its cart run (split by units)
    "split_parts": {"food": {"Store by unit": 3},                        # dry store, cooler, freezer
                    "pallet": {"Store cartons": 2},
                    "electronics": {"Business": 3}},                    # small, large, cage                      # floor slots, then forklift rack
    # rule -> minimum average cart-run speed (m/s incl. stops): faster than a hand cart = forklift
    "speed": {"pallet": {"Wholesale pallets": 1.0}},
    # counts of domain steps that must occur
    "calls": {
        # a pre-order without stock stays short; on release day the warehouse allocates it at receipt (P4), not ERP
        # … and a customer's orders with one carrier on one day go into a shared shipment parcel (parcel)
        "books": ("preorder: short", "preorder: allocated later", "shared parcel of a shipment"),
        "fashion": ("receive_return",),
        "electronics": ("receive_return",),
        "pallet": ("ship_shipment",),                                    # handling_unit shipment leaves at once
    },
    # morning wave worked by the rules (E4): step -> minimum count
    "wave": {
        "books": {"batch: runs": 1, "batch: orders": 2, "batch: sorted pieces": 2,   # batch + sorting
                  "shared parcels: pieces": 1},                                           # parcel merging
        # concurrent parts dry store / cooler / freezer and merge; frozen waits for the other parts (P6)
        "food": {"merge: parts": 3, "merge: orders": 1, "last part": 1, "last part waits (rounds)": 1},
    },
}


def _check_core(profile, r):
    use = _rule_use(r["then"]["cur"])
    for rule, n in PROFILE_CORE["rules"][profile].items():
        assert use.get(rule, 0) >= n, (rule, use)
    assert all(r["calls"].get(k, 0) > 0 for k in PROFILE_CORE["calls"].get(profile, ())), r["calls"]
    wave = r["then"]["wave"]
    if wave is not None:                         # morning wave: all cart runs done, checker without findings
        assert wave["invariants"] == {} and wave["steps"]["runs not finished"] == 0, wave
        assert wave["steps"].get("last part before the others", 0) == 0, wave
        for k, n in PROFILE_CORE["wave"].get(profile, {}).items():
            assert wave["steps"].get(k, 0) >= n, (k, wave)
    for rule, n in PROFILE_CORE["split_parts"].get(profile, {}).items():
        assert max(x["parts"] for x in r["then"]["cur"]["runs"] if x["rule"] == rule) >= n, rule
    for rule, mps in PROFILE_CORE["speed"].get(profile, {}).items():
        assert all(x["estimated_m"] / x["estimated_s"] > mps for x in r["then"]["cur"]["runs"] if x["rule"] == rule)
    fefo = r["then"]["fefo"]
    if synth.PROFILES[profile].shelf_life:
        # P1 (FEFO): a short-dated lot received later is allocated before goods that expire
        # later; an expired lot is not allocated
        assert fefo["allocations"] > 0 and fefo["later_than_free"] == 0 and fefo["expired"] == 0, fefo
    else:
        assert fefo is None
    scope = r["then"]["scope"]
    if synth.PROFILES[profile].restricted_zones:
        # the worker without cage access got work but never a cage run; that stayed with the authorized worker
        assert scope["took"] > 0 and scope["took_restricted"] == 0 and scope["left_restricted"] > 0, scope
        assert scope["cleared_restricted"] == scope["left_restricted"] and scope["restricted_allowed"] == 0, scope
    else:
        assert scope is None
    ret = r["then"]["returns"]
    if synth.PROFILES[profile].returns:
        # damaged goods from a return are on hold, sellable goods are back in stock and get shipped again
        assert ret["held"] > 0 and ret["sellable"] > 0 and ret.get("reissued", 0) > 0, ret
    else:
        assert ret == {"held": 0, "sellable": 0}, ret


def _within_a_day(work):
    """The databases are compared by "today" of the warehouse: a run over its midnight says nothing and is done again."""
    def today():
        return datetime.now(ZoneInfo("Europe/Bratislava")).date()           # the default of warehouse.time_zone
    while True:
        day = today()
        out = work()
        if today() == day:
            return out


@pytest.mark.parametrize("profile", sorted(set(synth.PROFILES) - {"parts"}))
def test_profile_tiny(profile, tmp_path):
    sets = PROFILE_SET.get(profile, [])
    sc = synth.generate(1, "tiny", sets, profile=profile)
    assert sc.digest == synth.generate(1, "tiny", sets, profile=profile).digest == PROFILE_SEED1[profile]
    assert all(sc.stats[k] > 0 for k in PROFILE_STATS[profile]), dict(sc.stats)
    dated = sum(len(d.best_before) for d in sc.inbound)
    for dialect in (PG, MS):
        res = synth.bulk(sc, f"sm_test_{profile}_bulk", (dialect,), quiet=True, rows=str(tmp_path / dialect),
                         then=_lot_dates)
        ok, found = res[dialect]
        assert ok, found
        # lot expiry date from the delivery is in lot.best_before
        assert res["then"][dialect] == dated
    res = _within_a_day(lambda: synth.domain(sc, f"sm_test_{profile}_domain", then=_morning_preview))
    pg, ms = res[PG], res[MS]
    for r in (pg, ms):
        assert r["invariants"] == {} and r["errors"] == {}, r
        assert r["calls"].get("ship_order", 0) + r["calls"].get("ship_shipment", 0) > 0
    assert pg["calls"] == ms["calls"] and pg["then"]["alt"] == ms["then"]["alt"]
    cur = pg["then"]["cur"]
    assert cur["runs"] and all(x["estimated_m"] > 0 for x in cur["runs"])
    assert {x["rule"] for x in cur["runs"]} <= {r["name"] for r in synth.PROFILES[profile].pick_rules}
    # profile specifics must hold on both databases and give the same result
    for k in ("returns", "fefo", "scope", "wave", "history"):
        assert pg["then"][k] == ms["then"][k], k
    # the wave day in simulation and calibration has only rack places, including cart-picked lines (batch, merge)
    h = pg["then"]["history"]
    assert set(h["place_kinds"]) <= set(PICKABLE) and set(h["stop_kinds"]) <= set(PICKABLE), h
    assert h["runs"] and h["meters"] and h["stops"], h
    assert h["carted_in_day"] == h["carted"], h
    if profile in CART_PROFILES:
        assert h["carted"] > 0, h
    # comparison of the profile with "each order separately" on the same history day (docs/behaviour.md 3.5)
    one = h["one"]
    assert one["orders"] == h["orders"] and one["lines"] == h["lines"] and one["runs"] == one["orders"], h
    # profile rules are not worse than "each order separately"; book batching saves more than half the metres
    assert h["runs"] <= one["runs"] and h["meters"] <= one["meters"] and h["work_s"] <= one["work_s"], h
    if profile == "books":
        assert h["meters"] * 2 < one["meters"] and h["runs"] * 2 < one["runs"], h
    assert cur | {"warehouse_id": 0} == ms["then"]["cur"] | {"warehouse_id": 0}
    for r in (pg, ms):
        _check_core(profile, r)
