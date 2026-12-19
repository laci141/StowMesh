"""Spatial model and route (docs/behaviour.md 3.5, stage 2): model import and export, refining a single unit,
a route between buildings with a transfer, model checks, aisle block template, location order from the model and
splitting a cart run by units of any level. Both dialects, same result."""
import heapq
import json
import random
from datetime import timedelta

import pytest

from stowmesh import route, route_cells, space, space_csv, waves
from stowmesh.domain import Ctx, DomainError, _insert

S = "stowmesh"


def _zone(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = 'A'", {"w": w.wh})


def _locs(w, *codes, walk=None):
    z = _zone(w)
    out = {}
    with w.db.begin() as c:
        for i, code in enumerate(codes):
            out[code] = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind="storage",
                                                   walk_seq=(walk[i] if walk else None)))
    return out


SITE = {
    "travel_modes": [{"code": "walk", "name": "pešo", "speed_mps": 1}, {"code": "car", "name": "auto", "speed_mps": 5}],
    "spaces": [
        {"code": "AREAL", "name": "Areál", "level": "areál"},
        {"code": "B1", "name": "Budova 1", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
        {"code": "B2", "name": "Budova 2", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
    ],
    "nodes": [
        {"code": "B1-DOOR", "space": "B1", "kind": "door", "entry": True, "x": 30, "y": 0},
        {"code": "B2-DOOR", "space": "B2", "kind": "door", "entry": True, "x": 0, "y": 0},
        {"code": "PARK1", "space": "AREAL", "kind": "parking", "transfer_s": 60},
        {"code": "PARK2", "space": "AREAL", "kind": "parking", "transfer_s": 60},
    ],
    "edges": [
        {"from": "B1-DOOR", "to": "PARK1", "meters": 20, "modes": ["walk"]},
        {"from": "PARK1", "to": "PARK2", "meters": 1000, "modes": ["car"]},
        {"from": "PARK2", "to": "B2-DOOR", "meters": 20, "modes": ["walk"]},
    ],
    "locations": [
        {"code": "S-DOCK", "space": "B1", "x": 0, "y": 0},
        {"code": "S1A", "space": "B1", "x": 10, "y": 0},
        {"code": "S1B", "space": "B1", "x": 20, "y": 0},
        {"code": "S2A", "space": "B2", "x": 5, "y": 0},
    ],
}


@pytest.fixture(scope="module")
def sw(world):
    w = world
    # walk_seq deliberately against the model: S2A "first" — with a model, distance decides
    w.L = _locs(w, "S-DOCK", "S1A", "S1B", "S2A", walk=[1, 30, 40, 10])
    return w


def test_without_model_route_follows_walk_seq(sw):
    w = sw
    with w.db.connect() as c:
        assert route.model(c, w.wh) is None
        order, sec, meters = route.sequence(c, w.wh, [w.L["S1B"], w.L["S1A"], w.L["S2A"]])
        assert space.check_model(c, w.wh) == []
    assert order == [w.L["S2A"], w.L["S1A"], w.L["S1B"]] and sec is None and meters is None
    with pytest.raises(DomainError) as e:
        w.do("derive_walk_seq", w.boss_ctx, warehouse_id=w.wh)
    assert e.value.code == "bad_space"


def test_bad_model_reports_all_errors(sw):
    w = sw
    bad = {"spaces": [{"code": "x y", "level": "hala"}, {"code": "H", "level": "", "inner_rule": "magic"}],
           "nodes": [{"code": "N1"}], "edges": [{"from": "N1", "to": "N1"}, {"from": "A", "to": "B", "modes": "teleport"}],
           "extra": 1}
    with pytest.raises(DomainError) as e:
        w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=bad)
    errs = e.value.data["errors"]
    assert e.value.code == "bad_space" and len(errs) >= 6
    assert any("teleport" in x for x in errs) and any("extra" in x for x in errs)
    cyc = {"spaces": [{"code": "P", "level": "a", "parent": "Q"}, {"code": "Q", "level": "a", "parent": "P"}]}
    with pytest.raises(DomainError) as e:
        w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=cyc)
    assert "cycle" in " ".join(e.value.data["errors"])
    with w.db.connect() as c:                                    # nothing was written
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.space") == 0


def test_two_buildings_with_car_and_transfer(sw):
    w = sw
    res = w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=SITE)
    assert (res["spaces"], res["nodes"], res["edges_added"], res["locations"]) == (3, 4, 3, 4)
    L = w.L
    with w.db.connect() as c:
        m = route.model(c, w.wh)
        locs = route.locations(c, list(L.values()))
        # S1B → door 10 m, on foot to the parking lot 20 m, transfer 60 s, by car 1000 m (200 s), transfer, 20 m, 5 m
        assert m.cost(locs[L["S1B"]], locs[L["S2A"]], ("walk", "car")) == (375.0, 1055.0)
        assert m.cost(locs[L["S1B"]], locs[L["S2A"]], ("walk",)) is None          # no walking between buildings
        assert m.cost(locs[L["S1A"]], locs[L["S1B"]], ("walk",)) == (10.0, 10.0)   # coordinates inside a building
        order, sec, meters = route.sequence(c, w.wh, [L["S2A"], L["S1B"], L["S1A"]], start=L["S-DOCK"],
                                            travel_mode="walk,car")
        stop = float(route.setting(c, w.wh, "pick_stop_s"))
    assert order == [L["S1A"], L["S1B"], L["S2A"]]
    assert meters == 10 + 10 + 1055 and sec == pytest.approx(10 + 10 + 375 + 3 * stop)


def test_export_roundtrip_and_scope_refinement(sw):
    w = sw
    with w.db.connect() as c:
        before = space.export_model(c, w.wh)
    assert [s["code"] for s in before["spaces"]] == ["AREAL", "B1", "B2"]
    assert {e["from"] for e in before["edges"]} == {"B1-DOOR", "PARK1", "PARK2"}
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=before, scope="*")
    with w.db.connect() as c:
        assert space.export_model(c, w.wh) == before
    # refine building 1: own graph with a node in front of the rack; the rest of the model stays
    refine = {"spaces": [{"code": "B1", "name": "Budova 1", "level": "budova", "parent": "AREAL",
                          "inner_rule": "coords"}],
              "nodes": [{"code": "B1-DOOR", "space": "B1", "kind": "door", "entry": True, "x": 0, "y": 0},
                        {"code": "B1-AISLE", "space": "B1", "kind": "aisle", "x": 15, "y": 0}],
              "edges": [{"from": "B1-DOOR", "to": "B1-AISLE", "meters": 15}],
              "locations": [{"code": "S1A", "node": "B1-AISLE"}]}
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=refine, scope="B1")
    with w.db.connect() as c:
        after = space.export_model(c, w.wh)
    assert {n["code"] for n in after["nodes"]} == {"B1-DOOR", "B1-AISLE", "B2-DOOR", "PARK1", "PARK2"}
    assert {(e["from"], e["to"]) for e in after["edges"]} == {("B1-DOOR", "B1-AISLE"), ("B1-DOOR", "PARK1"),
                                                             ("PARK1", "PARK2"), ("PARK2", "B2-DOOR")}
    s1a = next(x for x in after["locations"] if x["code"] == "S1A")
    assert (s1a["space"], s1a["node"]) == ("B1", "B1-AISLE")
    # a unit that has locations on it cannot be deleted
    with pytest.raises(DomainError) as e:
        w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, scope="AREAL",
             model={"spaces": [{"code": "B1", "level": "budova", "parent": "AREAL", "inner_rule": "coords"}]})
    assert "B2" in str(e.value)


def test_check_model_findings(sw):
    w = sw
    with w.db.connect() as c:
        found = {f["check"]: f for f in space.check_model(c, w.wh)}
    assert set(found) == {"location_without_space"}                      # world locations without a model
    assert "A-01" in found["location_without_space"]["sample"]
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model={
        "spaces": [{"code": "B3", "level": "budova", "parent": "AREAL", "inner_rule": "graph"}],
        "nodes": [{"code": "B3-X", "space": "B3"}],
        "locations": [{"code": "A-01", "space": "B3"}]})
    with w.db.connect() as c:
        found = {f["check"]: f for f in space.check_model(c, w.wh)}
    assert found["space_without_entry"]["sample"] == ["B3"]
    assert found["disconnected_nodes"]["sample"] == ["B3-X"]
    assert found["unreachable_location"]["sample"] == ["A-01"]        # graph without the location node
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, scope="AREAL", model={
        "spaces": [{"code": "B1", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
                   {"code": "B2", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
                   {"code": "B3", "level": "budova", "parent": "AREAL", "inner_rule": "fixed",
                    "inner_params": {"move_m": 5}}],
        "nodes": [{"code": n, "space": s, "entry": e, "x": x, "y": 0, "transfer_s": t} for n, s, e, x, t in (
            ("B1-DOOR", "B1", True, 0, None), ("B1-AISLE", "B1", False, 15, None), ("B2-DOOR", "B2", True, 0, None),
            ("PARK1", "AREAL", False, None, 60), ("PARK2", "AREAL", False, None, 60), ("B3-X", "B3", True, None, None))],
        "edges": [{"from": "B1-DOOR", "to": "B1-AISLE", "meters": 15},
                  {"from": "B1-DOOR", "to": "PARK1", "meters": 20, "modes": ["walk"]},
                  {"from": "PARK1", "to": "PARK2", "meters": 1000, "modes": ["car"]},
                  {"from": "PARK2", "to": "B2-DOOR", "meters": 20, "modes": ["walk"]},
                  {"from": "PARK1", "to": "B3-X", "meters": 30}]})
    with w.db.connect() as c:
        found = {f["check"] for f in space.check_model(c, w.wh)}
    assert found == {"location_without_space"}


def test_generate_layout_and_walk_seq(sw):
    w = sw
    res = w.do("generate_layout", w.boss_ctx, warehouse_id=w.wh, code="BL", parent_code="B1", template={
        "aisles": 3, "bays": 4, "levels": 2, "both_sides": False, "bay_m": 1.5, "aisle_pitch_m": 3,
        "create_locations": True, "zone_code": "A", "pattern": "{block}{aisle}{bay:02d}{level}"})
    assert (res["locations"], res["created"], res["placed"], res["missing"]) == (24, 24, 24, [])
    again = w.do("generate_layout", w.boss_ctx, warehouse_id=w.wh, code="BL", parent_code="B1", template={
        "aisles": 3, "bays": 4, "levels": 2, "both_sides": False, "bay_m": 1.5, "aisle_pitch_m": 3,
        "create_locations": True, "zone_code": "A", "pattern": "{block}{aisle}{bay:02d}{level}"})
    assert again["created"] == 0                                         # a repeat overwrites the block, no duplicates
    with pytest.raises(DomainError) as e:
        w.do("generate_layout", w.boss_ctx, warehouse_id=w.wh, code="BX",
             template={"aisles": 2, "pattern": "{block}{bay.__class__}"})
    assert e.value.code == "bad_space"
    # connect the block to the building's door
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh,
         model={"edges": [{"from": "B1-DOOR", "to": "BL-IN", "meters": 5}]})
    w.do("derive_walk_seq", w.boss_ctx, warehouse_id=w.wh, start_code="S-DOCK")
    with w.db.connect() as c:
        rows = c.all(f"SELECT code, walk_seq FROM {S}.location WHERE code LIKE 'BL%%' ORDER BY walk_seq, code")
        assert space.check_model(c, w.wh) == [] or {f["check"] for f in space.check_model(c, w.wh)} == {
            "location_without_space"}
    seq = [(int(r.code[2]), int(r.code[3:5])) for r in rows]
    bays = [b for i, (a, b) in enumerate(seq) if i % 2 == 0]             # two levels at one spot
    assert [a for a, _ in seq[::2]] == [1] * 4 + [2] * 4 + [3] * 4
    assert bays == [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4]                  # serpentine


def test_split_run_by_building(sw):
    w = sw
    L = w.L
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        items = {}
        for code in ("SP1", "SP2"):
            items[code] = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code,
                                            item_id=items[code]), returning=False)
    w.received_stock("SP1", 10, to=L["S1B"])
    w.received_stock("SP2", 10, to=L["S2A"])
    office = Ctx(user_id=w.clerk)
    w.do("set_pick_rules", office, warehouse_id=w.wh, reason="budovy",
         rules=[{"name": "Po budovách", "split_by": {"space_level": "budova"}, "travel_mode": "walk"}])
    doc = w.next_doc("SP")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "SP2", 1), ("2", "SP1", 1)])
    w.do("allocate", order_id=o["order_id"])
    res = w.do("release", office, order_id=o["order_id"])
    assert len(res["runs"]) == 2
    with w.db.connect() as c:
        runs = c.all(f"SELECT r.id, r.part_no, r.after_run_id, s.code AS space FROM {S}.pick_run r "
                     f"JOIN {S}.space s ON s.id = r.space_id WHERE r.id IN ({res['runs'][0]}, {res['runs'][1]}) "
                     "ORDER BY r.part_no")
    assert [r.space for r in runs] == ["B1", "B2"] and runs[1].after_run_id == runs[0].id


def test_preview_meters_and_compare_with_active_rules(sw):
    """G5: the preview gives both time and metres from the same stop order as building the cart run; with given rules
    it compares with the active ones (current, diff). The active rule splits by buildings (from the previous test)."""
    w = sw
    office = Ctx(user_id=w.clerk)
    doc = w.next_doc("PV")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "SP2", 1), ("2", "SP1", 1)])["order_id"]
    w.do("allocate", order_id=o)

    def mine(pv):
        (run,) = [r for r in pv["runs"] if o in r["orders"]]
        return run
    with w.db.connect() as c:
        cur = waves.preview(c, w.wh)
        new = waves.preview(c, w.wh, rules=[{"name": "Celá naraz"}])
    a, b = mine(cur), mine(new)
    assert (a["parts"], b["parts"]) == (2, 1)
    # by buildings = one stop in each, no start and end 0 m; all at once = driving by car between buildings
    assert a["estimated_m"] == 0 and b["estimated_m"] > 1000 and cur["total_m"] is not None
    assert "current" not in cur
    assert new["current"] == {"orders": cur["orders"], "runs": len(cur["runs"]), "total_s": cur["total_s"],
                              "total_m": cur["total_m"]}
    assert new["diff"] == {"runs": len(new["runs"]) - len(cur["runs"]),
                           "s": round(new["total_s"] - cur["total_s"], 1),
                           "m": round(new["total_m"] - cur["total_m"], 1)}

    res = w.do("release", office, order_id=o)
    with w.db.connect() as c:
        planned = c.all(f"SELECT planned_s, planned_m FROM {S}.pick_run WHERE id IN ({res['runs'][0]}, "
                        f"{res['runs'][1]})")
    assert round(sum(float(p.planned_m) for p in planned), 1) == a["estimated_m"]
    assert round(sum(float(p.planned_s) for p in planned), 1) == a["estimated_s"]


def test_later_resequences_rest_of_run(sw):
    # cart run in block BL (template from test_generate_layout_and_walk_seq); after "Later" the rest is recomputed
    # from where the picker stands, and the postponed stop goes to the end
    w = sw
    codes = ["BL1011", "BL1041", "BL3011", "BL3041"]
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        loc = {r.code: r.id for r in c.all(f"SELECT id, code FROM {S}.location WHERE code LIKE 'BL%%'")}
        for i, code in enumerate(codes):
            item = _insert(c, "item", dict(owner_id=owner, sku=f"RS{i}", name=f"RS{i}"))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=f"RS{i}", item_id=item),
                    returning=False)
    for i, code in enumerate(codes):
        w.received_stock(f"RS{i}", 5, to=loc[code])
    office = Ctx(user_id=w.clerk)
    w.do("set_pick_rules", office, warehouse_id=w.wh, reason="pešo", rules=[{"name": "Pešo", "travel_mode": "walk"}])
    doc = w.next_doc("RS")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[(str(i + 1), f"RS{i}", 1) for i in range(4)])
    w.do("allocate", order_id=o["order_id"])
    (rid,) = w.do("release", office, order_id=o["order_id"])["runs"]

    def stops():
        with w.db.connect() as c:
            return [r.code for r in c.all(
                f"SELECT le.effective_code AS code FROM {S}.task t "
                f"JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open' "
                f"JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location_effective le ON le.id = s.location_id "
                "WHERE t.pick_run_id = %(r)s ORDER BY t.stop_seq", {"r": rid})]

    first = stops()
    assert sorted(first) == sorted(codes)
    with w.db.connect() as c:
        tid = c.scalar(f"SELECT id FROM {S}.task WHERE pick_run_id = %(r)s AND stop_seq = 1", {"r": rid})
    w.do("pick_later", task_id=tid, location_id=loc[first[0]])
    after = stops()
    assert after[-1] == first[0] and sorted(after) == sorted(codes)
    # from the other end of the block: the stop where the picker stands is first; the postponed one stays last
    far = "BL3041" if first[0] != "BL3041" else "BL1011"
    with w.db.begin() as c:
        waves.resequence_run(c, rid, loc[far])
    again = stops()
    assert again[0] == far and again[-1] == first[0]


class _Tree:
    """Unit tree for _solve_tree without a database: AREAL → B1, B2 → B1-A, B1-B."""
    spaces = {1: {"parent_id": None}, 2: {"parent_id": 1}, 3: {"parent_id": 1}, 4: {"parent_id": 2},
              5: {"parent_id": 2}}

    def ancestors(self, sid):
        out = []
        while sid is not None:
            out.append(sid)
            sid = self.spaces[sid]["parent_id"]
        return out


def test_route_over_exact_limit_keeps_spaces_together():
    # 24 stops on a line, buildings alternate: the heuristic alone would walk B1, B2, B1, …
    # in B1 (12 stops, above the exact limit) there are two more halls, also shuffled
    n = 24
    space_of = {i: (3 if i % 2 else (4 if i % 4 == 0 else 5)) for i in range(n)}
    locs = {i: {"space_id": s} for i, s in space_of.items()}
    d = {a: {b: float(abs(a - b)) for b in range(n)} for a in range(n)}
    flat = route._heuristic(list(range(n)), d, None, None, float("inf"))
    assert [space_of[i] == 3 for i in flat] != sorted(space_of[i] == 3 for i in flat)   # shuffled
    order = route._solve_tree(_Tree(), locs, list(range(n)), d, None, None, route.time.monotonic() + 1)
    assert sorted(order) == list(range(n))
    building = [3 if space_of[i] == 3 else 2 for i in order]
    assert building == sorted(building, key=building.index)                  # each building at once
    halls = [space_of[i] for i in order if space_of[i] in (4, 5)]
    assert halls == sorted(halls, key=halls.index)                            # halls in B1 at once too


def _site_graph(seed, change=None):
    """Site 1 → 3 buildings → 3 halls × 5 nodes; a corridor links halls, parking links buildings (car, transfer)."""
    rnd = random.Random(seed)
    parent, node_space, transfer, edges = {1: None}, {}, {}, []
    nid = iter(range(1, 10_000))

    def node(space, tr=None):
        n = next(nid)
        node_space[n], transfer[n] = space, tr
        return n

    def edge(a, b, meters=None, seconds=None, modes=None, one_way=False):
        edges.append((a, b, meters, seconds, modes, one_way))

    parks = []
    for b in range(3):
        bid = 10 + b
        parent[bid] = 1
        corridor = node(bid)
        park = node(1, tr=30.0)
        parks.append(park)
        edge(corridor, park, meters=rnd.randint(5, 40), modes=frozenset({"walk"}))
        for h in range(3):
            hid = 100 + 10 * b + h
            parent[hid] = bid
            ns = [node(hid) for _ in range(5)]
            for x, y in zip(ns, ns[1:]):
                edge(x, y, meters=rnd.randint(1, 30))
            edge(ns[0], ns[3], seconds=rnd.randint(1, 20), one_way=True)
            edge(ns[4], ns[1], meters=rnd.randint(1, 50), one_way=True)
            edge(corridor, ns[0], meters=rnd.randint(1, 30))
            edge(ns[4], corridor, meters=rnd.randint(1, 30), one_way=h == 1)
    for x, y in zip(parks, parks[1:]):
        edge(x, y, meters=rnd.randint(200, 900), modes=frozenset({"car"}))
    if change:
        i = next(i for i, e in enumerate(edges) if node_space[e[0]] == change and node_space[e[1]] == change)
        a, b, m, s, md, ow = edges[i]
        edges[i] = (a, b, (m or 0) + 7, s, md, ow)
    arcs = []
    for a, b, m, s, md, ow in edges:
        arcs.append((a, b, m, s, md))
        if not ow:
            arcs.append((b, a, m, s, md))
    return parent, node_space, transfer, arcs


def _plain_dijkstra(node_space, transfer, arcs, speed, start, modes):
    out = {n: [] for n in node_space}
    for a, b, m, s, md in arcs:
        out[a].append((b, m, s, md))
    dist, heap = {(start, 0): 0.0}, [(0.0, start, 0)]
    while heap:
        d, n, mi = heapq.heappop(heap)
        if dist[(n, mi)] < d:
            continue
        steps = [(n, mj, transfer[n]) for mj in range(len(modes)) if mj != mi and transfer[n] is not None]
        steps += [(b, mi, s if s is not None else (m or 0) / speed(modes[mi])) for b, m, s, md in out[n]
                  if md is None or modes[mi] in md]
        for b, mj, c in steps:
            if d + c < dist.get((b, mj), float("inf")):
                dist[(b, mj)] = d + c
                heapq.heappush(heap, (d + c, b, mj))
    return dist


def test_paths_precomputed_per_space_and_only_changed_space_recomputed():
    speed = {"walk": 1.0, "car": 5.0}.get
    modes = ("walk", "car")

    def check(graph):
        parent, node_space, transfer, arcs = graph
        cells = route_cells.Cells(parent, node_space, transfer, arcs, speed)
        for a in sorted(node_space):
            ref = _plain_dijkstra(node_space, transfer, arcs, speed, a, modes)
            for b in sorted(node_space):
                got = cells.path(a, b, modes)
                want = ref.get((b, 0))
                assert (got is None) == (want is None), (a, b)
                if got is not None:
                    assert got[0] == pytest.approx(want), (a, b)

    route_cells.computed.clear()
    check(_site_graph(7))
    assert {10, 11, 12} <= set(route_cells.computed)                # buildings and halls through tables
    assert 1 not in route_cells.computed                             # the top-level unit is never closed
    route_cells.computed.clear()
    check(_site_graph(7))                                            # new model version, same content
    assert not route_cells.computed
    check(_site_graph(7, change=111))                                # change in hall 111 (building 11)
    assert set(route_cells.computed) == {111, 11}


def test_check_model_mode_cannot_reach_and_negative_cost(sw):
    # rule "walk only": B2 cannot be reached on foot (car between buildings); negative stop time written outside import
    w = sw
    w.do("set_pick_rules", Ctx(user_id=w.clerk), warehouse_id=w.wh, reason="pešo",
         rules=[{"name": "Pešo", "travel_mode": "walk"}])
    with w.db.connect() as c:
        assert "negative_cost" not in {f["check"] for f in space.check_model(c, w.wh)}   # zero template edges OK
    sel = f"SELECT inner_params FROM {S}.space WHERE warehouse_id = %(w)s AND code = 'B2'"
    upd = f"UPDATE {S}.space SET inner_params = %(s)s WHERE warehouse_id = %(w)s AND code = 'B2'"
    with w.db.begin() as c:
        old = c.scalar(sel, {"w": w.wh})
        old = old if old is None or isinstance(old, str) else json.dumps(old)
        c.execute(upd, {"s": '{"lift_s_per_m": -2}', "w": w.wh})
    try:
        with w.db.connect() as c:
            found = {f["check"]: f for f in space.check_model(c, w.wh)}
    finally:
        with w.db.begin() as c:
            c.execute(upd, {"s": old, "w": w.wh})
    assert found["negative_cost"]["sample"] == ["B2"]
    cannot = found["mode_cannot_reach"]["sample"]
    assert "S2A (walk)" in cannot and "S1A (walk)" not in cannot
    assert not any(x.endswith("(walk,car)") for x in cannot)                  # default walk + car: everywhere


def test_csv_export_import_roundtrip(sw):
    # the whole model (buildings, transfer, aisle block with template) via CSV there and back; both separators
    w = sw
    with w.db.connect() as c:
        before = space.export_model(c, w.wh)
    assert any(s.get("inner_params") for s in before["spaces"]) and any(e.get("modes") for e in before["edges"])
    for delim in (";", ","):
        parts = space_csv.to_csv(before, delimiter=delim)
        assert parts["edges"].splitlines()[0] == delim.join(space_csv.COLUMNS["edges"])
        w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, csv=parts, scope="*")
        with w.db.connect() as c:
            assert space.export_model(c, w.wh) == before
    # hand-written CSV from a spreadsheet editor: BOM, ";", decimal comma, Slovak yes/no, empty lines
    m = space_csv.from_csv({"nodes": "\ufeffcode;space;entry;x\nN1;B1;áno;1,5\n;;;\nN2;B1;;\n",
                            "spaces": "code;level;inner_rule;lift_s_per_m\nB9;hala;coords;0,4\n"})
    assert m["nodes"] == [{"code": "N1", "space": "B1", "entry": True, "x": "1.5"},
                          {"code": "N2", "space": "B1", "entry": False}]
    assert m["spaces"] == [{"code": "B9", "level": "hala", "inner_rule": "coords",
                            "inner_params": {"lift_s_per_m": "0.4"}}]
    with pytest.raises(DomainError) as e:
        space_csv.from_csv({"edges": "from,to,dlzka\nA,B,3\n", "regaly": "x\n",
                            "nodes": "code,entry\nN1,mozno\nN2,0,7\n"})
    errs = " | ".join(e.value.data["errors"])
    assert e.value.code == "bad_space" and len(e.value.data["errors"]) == 4
    assert "dlzka" in errs and "regaly" in errs and "mozno" in errs and "row 3" in errs
    with pytest.raises(DomainError):                                           # model and csv at once
        w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=before, csv=parts)


@pytest.mark.parametrize("created", [("A", "B"), ("B", "A")], ids=["a_first", "b_first"])
def test_allocation_by_distance_within_days(sw, created):
    # docs/behaviour.md 3.5: item A is only at S-DOCK; B is in S2A (second building, older lot) and in S1A (next to
    # S-DOCK, one day newer). FIFO takes S2A; distance with tolerance 0 days too, with tolerance 1 day S1A.
    # The result must not depend on the order items were created (id): stop A without a choice holds for B too.
    w, L = sw, sw.L
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        items = {}
        sku = {k: f"NEAR-{k}-{created[0]}" for k in created}     # own SKU for each order (the world is shared)
        for k in created:
            items[sku[k]] = _insert(c, "item", dict(owner_id=owner, sku=sku[k], name=sku[k]))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=sku[k],
                                            item_id=items[sku[k]]), returning=False)
    for code, loc, age in ((sku["A"], "S-DOCK", 0), (sku["B"], "S2A", 1), (sku["B"], "S1A", 0)):
        w.received_stock(code, 10, to=L[loc])
        with w.db.begin() as c:
            lot = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                           {"l": L[loc], "i": items[code]})
            c.execute(f"UPDATE {S}.lot SET fifo_date = %(d)s WHERE id = %(id)s",
                      {"d": c.scalar(f"SELECT fifo_date FROM {S}.lot WHERE id = %(id)s", {"id": lot})
                       - timedelta(days=age), "id": lot})
    with w.db.connect() as c:
        m = route.model(c, w.wh)
        locs = route.locations(c, [L["S-DOCK"], L["S1A"], L["S2A"]])
        modes = route.modes_of(m, None)
        assert m.cost(locs[L["S-DOCK"]], locs[L["S1A"]], modes)[0] < m.cost(locs[L["S-DOCK"]], locs[L["S2A"]], modes)[0]

    def where_b(alloc, days):
        w.set("pick_alloc", alloc)
        w.set("pick_alloc_days", days)
        o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
                 erp_doc_no="OBJ", lines=[("1", sku["A"], 1), ("2", sku["B"], 1)])
        assert w.do("allocate", order_id=o["order_id"])["status"] == "allocated"
        with w.db.connect() as c:
            return c.scalar(f"SELECT s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                            "WHERE a.order_id = %(o)s AND a.item_id = %(i)s", {"o": o["order_id"], "i": items[sku["B"]]})
    try:
        assert where_b("fifo", 0) == L["S2A"]
        assert where_b("distance", 0) == L["S2A"]
        assert where_b("distance", 1) == L["S1A"]
        # P1: expiry date takes precedence over metres — the farther S2A expires sooner, day tolerance does not help
        with w.db.begin() as c:
            today = c.scalar("SELECT CAST(SYSDATETIME() AS DATE)" if w.dialect == "mssql" else "SELECT CURRENT_DATE")
            for loc, days in (("S2A", 10), ("S1A", 20)):
                c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id IN (SELECT lot_id FROM {S}.stock "
                          "WHERE location_id = %(l)s AND item_id = %(i)s)",
                          {"d": today + timedelta(days=days), "l": L[loc], "i": items[sku["B"]]})
        assert where_b("distance", 1) == L["S2A"]
    finally:
        w.set("pick_alloc", "fifo")
        w.set("pick_alloc_days", 0)


def test_distance_ignores_stops_being_released(sw):
    # H5 (v12): an allocation the new order version is just releasing (leaving) is not a stop — the order holds A at
    # S-DOCK; with that stop B would go to S1A (next door), without it FIFO to the older S2A
    from stowmesh.outbound import plan_candidates
    w, L = sw, sw.L
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        items = {}
        for k in ("A", "B"):
            items[k] = _insert(c, "item", dict(owner_id=owner, sku=f"LEAVE-{k}", name=k))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=f"LEAVE-{k}",
                                            item_id=items[k]), returning=False)
    for k, loc, age in (("A", "S-DOCK", 0), ("B", "S2A", 1), ("B", "S1A", 0)):
        w.received_stock(f"LEAVE-{k}", 10, to=L[loc])
        with w.db.begin() as c:
            lot = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                           {"l": L[loc], "i": items[k]})
            c.execute(f"UPDATE {S}.lot SET fifo_date = %(d)s WHERE id = %(id)s",
                      {"d": c.scalar(f"SELECT fifo_date FROM {S}.lot WHERE id = %(id)s", {"id": lot})
                       - timedelta(days=age), "id": lot})
    w.set("pick_alloc", "distance")
    w.set("pick_alloc_days", 1)
    try:
        o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("LEAVE"),
                 erp_doc_no="LEAVE", lines=[("1", "LEAVE-A", 2)])["order_id"]
        assert w.do("allocate", order_id=o)["status"] == "allocated"
        with w.db.connect() as c:
            dock = c.scalar(f"SELECT stock_id FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": o})
            where = {}
            for name, leaving in (("held", None), ("part", {dock: 1}), ("all", {dock: 2})):
                sid = plan_candidates(c, w.wh, {items["B"]: 1}, order_id=o, leaving=leaving)[0][items["B"]][0]
                where[name] = c.scalar(f"SELECT location_id FROM {S}.stock WHERE id = %(s)s", {"s": sid})
        assert where == {"held": L["S1A"], "part": L["S1A"], "all": L["S2A"]}
        w.do("cancel_order", order_id=o, reason="koniec testu")
    finally:
        w.set("pick_alloc", "fifo")
        w.set("pick_alloc_days", 0)


def test_distance_replan_follows_order_stops(sw):
    # J3 (v13): re-planning an allocation ("Not found" at S1A) seeks a replacement near the order stops (A at S-DOCK)
    # — S1B next door, not the oldest S2A in the second building (previously plan_candidates without order_id = FIFO)
    from stowmesh.core import Replan, add_replan
    from stowmesh.domain import _allowed
    w, L = sw, sw.L
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        items = {}
        for k in ("A", "B"):
            items[k] = _insert(c, "item", dict(owner_id=owner, sku=f"RPL-{k}", name=k))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=f"RPL-{k}",
                                            item_id=items[k]), returning=False)
    for k, loc, age in (("A", "S-DOCK", 0), ("B", "S2A", 1), ("B", "S1A", 0), ("B", "S1B", 0)):
        w.received_stock(f"RPL-{k}", 10, to=L[loc])
        with w.db.begin() as c:
            lot = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                           {"l": L[loc], "i": items[k]})
            c.execute(f"UPDATE {S}.lot SET fifo_date = %(d)s WHERE id = %(id)s",
                      {"d": c.scalar(f"SELECT fifo_date FROM {S}.lot WHERE id = %(id)s", {"id": lot})
                       - timedelta(days=age), "id": lot})
    w.set("pick_alloc", "distance")
    w.set("pick_alloc_days", 1)
    try:
        o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("RPL"),
                 erp_doc_no="RPL", lines=[("1", "RPL-A", 1), ("2", "RPL-B", 1)])["order_id"]
        assert w.do("allocate", order_id=o)["status"] == "allocated"

        def where_b():
            with w.db.connect() as c:
                return c.all(f"SELECT a.id, s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                             "WHERE a.order_id = %(o)s AND a.item_id = %(i)s AND a.status = 'open'",
                             {"o": o, "i": items["B"]})
        (b,) = where_b()
        assert b.location_id == L["S1A"]
        with w.db.begin() as c:
            c.allowed = _allowed(w.db, c)
            rid = add_replan(c, w.boss_ctx, Replan(w.wh, L["S1A"], items["B"], b.id, "not_found"))
        w.do("process_replan", request_id=rid)
        assert [x.location_id for x in where_b()] == [L["S1B"]]
        w.do("cancel_order", order_id=o, reason="koniec testu")
    finally:
        w.set("pick_alloc", "fifo")
        w.set("pick_alloc_days", 0)
