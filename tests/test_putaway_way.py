"""B1 variant 2 (AI review v19 #2, 22.12.2026): with a space model the empty place for an item whose places are
full is chosen around its places — its own area first — and among them by the way from the source; the suggestion says
its building. A warehouse goes live as a whole: what is not mapped yet falls back to the building/zone and
the code, without an error. At the size of warehouse A (6 buildings, 14 400 places) the list answers within a second."""
import random

import pytest

from stowmesh import putaway as putaway_mod
from stowmesh.ddl import install
from stowmesh.domain import Ctx, DomainError, _insert, run
from stowmesh.putaway import suggest
from tests.conftest import DIALECTS
from tests.dbs import fresh_db
from tests.test_putaway_scale import LIMIT_S, Site, _bulk, _ids, _timed

S = "stowmesh"


def _box(x, y, space):
    return {"space": space, "x": x, "y": y}


MODEL = {
    "travel_modes": [{"code": "walk", "name": "pešo", "speed_mps": 1}],
    "spaces": [
        {"code": "AREAL", "name": "Areál", "level": "areál"},
        {"code": "H1", "name": "Hala 1", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
        {"code": "H1-U1", "name": "Ulička 1", "level": "ulička", "parent": "H1", "inner_rule": "coords"},
        {"code": "H1-U2", "name": "Ulička 2", "level": "ulička", "parent": "H1", "inner_rule": "coords"},
        {"code": "H1-U3", "name": "Ulička 3", "level": "ulička", "parent": "H1", "inner_rule": "coords"},
        {"code": "H2", "name": "Hala 2", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
    ],
    "nodes": [
        {"code": "H1-DOOR", "space": "H1", "kind": "door", "entry": True, "x": 0, "y": 0},
        {"code": "H2-DOOR", "space": "H2", "kind": "door", "entry": True, "x": 0, "y": 0},
    ],
    "edges": [{"from": "H1-DOOR", "to": "H2-DOOR", "meters": 250, "modes": ["walk"]}],
    "locations": [
        {"code": "W-DOCK", **_box(0, 0, "H1")},
        {"code": "W-05-01", **_box(50, 0, "H1-U1")},       # the item's place (full)
        {"code": "W-05-02", **_box(58, 0, "H1-U1")},       # empty, next to it by the code, farther from the dock
        {"code": "W-04-09", **_box(40, 0, "H1-U1")},       # empty, on the way from the dock
        {"code": "W-07-01", **_box(30, 10, "H1-U2")},      # the place of the second item (full)
        {"code": "W-07-05", **_box(45, 10, "H1-U2")},      # empty in its aisle
        {"code": "W-01-01", **_box(3, 0, "H1-U3")},        # empty right by the dock, another aisle
        {"code": "W2-01-01", **_box(5, 0, "H2")},
    ],
}


@pytest.fixture(scope="module")
def mw(world):
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        zx = _insert(c, "zone", dict(warehouse_id=w.wh, code="ZX", name="Nezmapovaná časť"))
        w.L = {}
        for x in MODEL["locations"]:
            kind = "receiving" if x["code"].endswith("DOCK") else "storage"
            w.L[x["code"]] = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=x["code"], kind=kind))
        for code in ("X-01-01", "X-01-02", "X-09-01"):                   # a part not mapped yet
            w.L[code] = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zx, code=code, kind="storage"))
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        w.it = {}
        for sku in ("Q", "R", "T"):
            w.it[sku] = _insert(c, "item", dict(owner_id=owner, sku=f"WAY-{sku}", name=f"Artikel {sku}"))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=f"WAY{sku}",
                                            item_id=w.it[sku]), returning=False)
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=MODEL)
    for sku, code in (("Q", "W-05-01"), ("R", "W-07-01"), ("T", "X-01-01")):
        w.received_stock(f"WAY{sku}", 1, to=w.L[code])
        w.do("mark_full", location_id=w.L[code], item_id=w.it[sku])
    # the other places of the warehouse (the world's own) are not empty for these tests
    return w


def _one(w, item, source=None):
    with w.db.connect() as c:
        return suggest(c, w.wh, [item], sources={item: source} if source else None)[item]


def test_B1_2_the_way_from_the_source_decides_around_the_item(mw):
    """Q lies full at W-05-01 (50 m from the dock). Empty in its aisle are W-05-02 (8 m from it, 58 m from the dock)
    and W-04-09 (10 m from it, 40 m from the dock). From the dock the one on the way — the goods are carried 40 m, not
    58; without a source the one nearest to its place. The code W-05-02 sharing the longer prefix does not decide."""
    w = mw
    got = _one(w, w.it["Q"], w.L["W-DOCK"])
    assert (got["location_code"], got["rule"]) == ("W-04-09", "empty_near")
    assert _one(w, w.it["Q"])["location_code"] == "W-05-02"


def test_B1_2_the_item_s_own_area_first_then_its_building(mw):
    """R lies full in aisle 2. Its aisle's empty place W-07-05 is suggested, not W-01-01 right by the dock in aisle 1;
    once W-07-05 does not fit, the building (the nearest to the dock of the other aisles)."""
    w = mw
    r = w.it["R"]
    assert _one(w, r, w.L["W-DOCK"])["location_code"] == "W-07-05"
    w.do("mark_full", location_id=w.L["W-07-05"], item_id=r)
    try:
        assert _one(w, r, w.L["W-DOCK"])["location_code"] == "W-01-01"
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full WHERE location_id = %(l)s", {"l": w.L["W-07-05"]})


def test_B1_2_a_part_not_mapped_yet_falls_back_to_its_zone_and_the_code(mw):
    """T lies full in zone ZX, which the space model does not know yet. From the mapped dock it gets the empty place of
    its own zone by the code (X-01-02), not one of the mapped building — the unknown building is not another one."""
    w = mw
    got = _one(w, w.it["T"], w.L["W-DOCK"])
    assert (got["location_code"], got["rule"]) == ("X-01-02", "empty_near")
    assert got["building"] is None


def test_B1_2_own_places_in_a_part_not_mapped_yet_keep_the_order_without_a_model(mw):
    """U lies in the unmapped zone ZX at X-08-01 (1 pc) and X-02-01 (5 pcs) and arrives at the unmapped ramp X-08-00.
    The model of hall 1 does not change it: the place nearest the ramp by the code (X-08-01), as in a warehouse without
    a model — not the one with more stock (capability review 248)."""
    w = mw
    with w.db.begin() as c:
        zx = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.L["X-01-01"]})
        for code, kind in (("X-08-01", "storage"), ("X-02-01", "storage"), ("X-08-00", "receiving")):
            w.L[code] = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zx, code=code, kind=kind))
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        w.it["U"] = _insert(c, "item", dict(owner_id=owner, sku="WAY-U", name="Artikel U"))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code="WAYU", item_id=w.it["U"]),
                returning=False)
    w.received_stock("WAYU", 1, to=w.L["X-08-01"])
    w.received_stock("WAYU", 5, to=w.L["X-02-01"])
    got = _one(w, w.it["U"], w.L["X-08-00"])
    assert (got["location_code"], got["rule"]) == ("X-08-01", "same_item")
    with w.db.connect() as c:
        from stowmesh import route as route_mod
        m = route_mod.model(c, w.wh)
        modes = route_mod.modes_of(m, None)
        locs = route_mod.locations(c, [w.L[k] for k in ("X-08-00", "X-08-01", "X-02-01")])
    src = locs[w.L["X-08-00"]]
    for model in (m, None):
        near, far = (putaway_mod._from_source(model, modes, src, locs[w.L[k]]) for k in ("X-08-01", "X-02-01"))
        assert near < far, (model is None, near, far)


def test_B1_2_the_suggestion_says_its_building(mw):
    w = mw
    got = _one(w, w.it["Q"], w.L["W-DOCK"])
    assert got["building"] == "H1"


def test_B1_3_in_a_mapped_zone_the_way_decides_not_the_first_codes(mw):
    """Zone ZF has 40 empty places Z-01..Z-40 in hall 1, without a walk order. Z-40 is 1 m from the dock, the others
    100 m and more. A new item of the zone's rule gets Z-40 — the way of the model, not the first 30 codes and their
    neighbours in the walk order (capability review 251)."""
    w = mw
    with w.db.begin() as c:
        h1 = c.scalar(f"SELECT id FROM {S}.space WHERE warehouse_id = %(w)s AND code = 'H1'", {"w": w.wh})
        zf = _insert(c, "zone", dict(warehouse_id=w.wh, code="ZF", name="Zmapovaná zóna"))
        z = [_insert(c, "location", dict(warehouse_id=w.wh, zone_id=zf, code=f"Z-{i:02d}", kind="storage", space_id=h1,
                                         x=1 if i == 40 else 100 + i, y=0)) for i in range(1, 41)]
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        n = _insert(c, "item", dict(owner_id=owner, sku="WAY-N", name="Artikel N", category="ZFTEST"))
    rule = w.do("save_putaway_rule", w.boss_ctx, warehouse_id=w.wh, seq=50, zone_code="ZF", category="ZFTEST")
    putaway_mod._EMPTIES.clear()
    try:
        got = _one(w, n, w.L["W-DOCK"])
        assert (got["location_code"], got["rule"]) == ("Z-40", "zone")
    finally:
        w.do("delete_putaway_rule", w.boss_ctx, rule_id=rule["rule_id"])
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.location WHERE id IN ({', '.join(str(x) for x in z)})")
        putaway_mod._EMPTIES.clear()


def test_B1_3_a_rule_sends_new_items_to_an_area_of_the_model(mw):
    """All mapped places share one zone, so only an area tells the aisles apart (capability review 284): a rule to aisle
    H1-U2 gives a new item its empty place W-07-05, not W-01-01 right by the dock; a rule to the building H1 counts its
    aisles too — the nearest to the dock. An area not of the warehouse, or a zone and an area at once, is refused; the
    web form saves a rule to an area and shows it."""
    w = mw
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        n = _insert(c, "item", dict(owner_id=owner, sku="WAY-AREA", name="Artikel do oblasti", category="AREATEST"))
    putaway_mod._EMPTIES.clear()
    rule = w.do("save_putaway_rule", w.boss_ctx, warehouse_id=w.wh, seq=60, space_code="H1-U2", category="AREATEST")
    try:
        got = _one(w, n, w.L["W-DOCK"])
        assert (got["location_code"], got["rule"], got["building"]) == ("W-07-05", "zone", "H1")
        w.do("save_putaway_rule", w.boss_ctx, warehouse_id=w.wh, seq=60, space_code="H1", category="AREATEST",
             rule_id=rule["rule_id"])
        got = _one(w, n, w.L["W-DOCK"])
        assert (got["location_code"], got["rule"]) == ("W-01-01", "zone")
        for bad in (dict(space_code="NOPE"), dict(space_code="H1", zone_code="ZX"), {}):
            with pytest.raises(DomainError):
                w.do("save_putaway_rule", w.boss_ctx, warehouse_id=w.wh, seq=61, **bad)
        from tests.test_web import Web
        from tests.test_putaway_zone import _step
        web = Web(w)
        client = web.client()
        assert web.login(client, "web_kancel", "246810").status_code == 303
        page = client.get(f"/web/putaway-rules?warehouse={w.wh}").text
        assert 'value="space:H1-U2"' in page and 'value="zone:ZX"' in page
        r = client.post("/web/putaway-rules", data={
            "csrf": client.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "what": "save",
            "seq": "62", "category": "AREAWEB", "target": "space:H1-U3", "is_active": "1"})
        assert r.status_code == 303, r.text
        with w.db.connect() as c:
            saved = c.one(f"SELECT r.zone_id, a.code FROM {S}.putaway_zone_rule r JOIN {S}.space a ON a.id = r.space_id"
                          f" WHERE r.seq = 62 AND r.warehouse_id = %(w)s", {"w": w.wh})
        assert (saved.zone_id, saved.code) == (None, "H1-U3")
        assert "H1-U3" in client.get(f"/web/putaway-rules?warehouse={w.wh}").text
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_zone_rule WHERE warehouse_id = %(w)s", {"w": w.wh})
        putaway_mod._EMPTIES.clear()


# ---- the size of warehouse A ----

@pytest.fixture(scope="module", params=DIALECTS)
def db(request):
    d = fresh_db(request.param, db="sm_putaway_way")
    install(d)
    yield d
    d.close()


BUILDINGS, AISLES, ROWS, LEVELS = 6, 30, 16, 5


def _a_model():
    spaces = [{"code": "AREAL", "name": "Areál", "level": "areál"}]
    nodes, edges = [], []
    for h in range(1, BUILDINGS + 1):
        spaces.append({"code": f"H{h}", "name": f"Hala {h}", "level": "budova", "parent": "AREAL",
                       "inner_rule": "coords"})
        spaces += [{"code": f"H{h}-{a:02d}", "name": f"Ulička {a}", "level": "ulička", "parent": f"H{h}",
                    "inner_rule": "coords"} for a in range(1, AISLES + 1)]
        nodes.append({"code": f"H{h}-DOOR", "space": f"H{h}", "kind": "door", "entry": True, "x": 0, "y": 0})
        if h > 1:
            edges.append({"from": f"H{h - 1}-DOOR", "to": f"H{h}-DOOR", "meters": 120, "modes": ["walk"]})
    return {"travel_modes": [{"code": "walk", "name": "pešo", "speed_mps": 1}], "spaces": spaces, "nodes": nodes,
            "edges": edges}


def test_B1_2_warehouse_A_with_a_model_within_a_second(db):
    """6 buildings × 30 aisles, 14 400 places in aisle areas with coordinates, 3 600 empty; the ramp of H1 holds 2 000
    rows, 1 000 of items whose places are full. The page of 200 suggests a different empty place to each, in the
    building of the ramp where the item lies there, within a second on every database."""
    site = Site(db, 7)
    rnd = random.Random(7)
    with db.begin() as c:
        boss = _insert(c, "app_user", dict(login="boss7", display_name="Boss"))
        _insert(c, "user_role", dict(user_id=boss, role="admin"), returning=False)
    run(db, Ctx(user_id=boss), "import_space_model", warehouse_id=site.wh, model=_a_model())
    with db.begin() as c:
        sp = _ids(c, f"SELECT id, code FROM {S}.space WHERE warehouse_id = %(w)s", {"w": site.wh})
        rows, codes = [], []
        for h in range(1, BUILDINGS + 1):
            for a in range(1, AISLES + 1):
                for r in range(1, ROWS + 1):
                    for lv in range(1, LEVELS + 1):
                        code = f"H{h}-{a:02d}-{r:02d}-{lv}"
                        codes.append(code)
                        rows.append((site.wh, site.zone, code, "storage", len(rows), sp[f"H{h}-{a:02d}"], r * 2, a * 3))
        rows.append((site.wh, site.zone, "RAMPA-H1", "receiving", None, sp["H1"], 0, 0))
        _bulk(c, "location", ("warehouse_id", "zone_id", "code", "kind", "walk_seq", "space_id", "x", "y"), rows)
        loc = _ids(c, f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s", {"w": site.wh})
        items, lots = site.items(c, 13000)
        shelf = list(codes)
        rnd.shuffle(shelf)
        home = {items[i]: loc[shelf[i]] for i in range(10800)}            # 3 600 places stay empty
        site.stock(c, lots, list(home.items()))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[items[i]], items[i], site.wh, 5, site.uid) for i in range(1000)])
        on_ramp = [items[i] for i in list(range(1000)) + list(range(1000, 1500)) + list(range(10800, 11300))]
        site.stock(c, lots, [(it, loc["RAMPA-H1"]) for it in on_ramp])
    body, took = _timed(site, limit=200)
    rows = body["rows"]
    assert body["total"] == 2000 and len(rows) == 200
    empty = [r for r in rows if r["suggestion"]["rule"] == "empty_near"]
    assert len(empty) == 200 and len({r["suggestion"]["location_id"] for r in empty}) == 200
    by_code = {v: k for k, v in loc.items()}
    for r in empty:
        place = by_code[home[r["item_id"]]]
        if place.startswith("H1-"):                  # the item lies in the building of the ramp: its place there
            assert r["suggestion"]["building"] == "H1", (place, r["suggestion"])
    assert took < LIMIT_S, f"GET /work/putaway with the model took {took:.2f} s"

    # B1 variant 3: hall 1 is a putaway zone of every item (a catch-all rule) — the new items on the ramp and those
    # with full places get a different empty place of the zone, still within a second
    with db.begin() as c:
        zone = _insert(c, "zone", dict(warehouse_id=site.wh, code="H1Z", name="Hala 1"))
        c.execute(f"UPDATE {S}.location SET zone_id = %(z)s WHERE warehouse_id = %(w)s AND code LIKE %(p)s",
                  {"z": zone, "w": site.wh, "p": "H1-%"})
    run(db, Ctx(user_id=boss), "save_putaway_rule", warehouse_id=site.wh, seq=1, zone_code="H1Z")
    putaway_mod._EMPTIES.clear()                     # the zone of the places changed outside the domain
    body, took = _timed(site, limit=200)
    assert {r["suggestion"]["rule"] for r in body["rows"]} <= {"same_item", "zone"}
    zoned = [r["suggestion"] for r in body["rows"] if r["suggestion"]["rule"] == "zone"]
    assert zoned and len({s["location_id"] for s in zoned}) == len(zoned)
    assert all(s["location_code"].startswith("H1-") for s in zoned)
    # the zone's places nearest to the ramp by the way (door at 0,0: x + y = 2·row + 3·aisle), none farther skipped
    way = lambda code: 2 * int(code.split("-")[2]) + 3 * int(code.split("-")[1])     # noqa: E731
    chosen = {s["location_code"] for s in zoned}
    full = {by_code[x] for x in home.values()}
    left = [way(x) for x in codes if x.startswith("H1-") and x not in full and x not in chosen]
    assert max(way(x) for x in chosen) <= min(left), (sorted(chosen, key=way)[-3:], min(left))
    assert took < LIMIT_S, f"GET /work/putaway with zones took {took:.2f} s"
