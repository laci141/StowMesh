"""Picking simulation over the history (stowmesh/picksim.py, docs/behaviour.md 3.5): a day of the synthetic warehouse is
replayed by the wave planner with current or given rules and settings, deterministically, the same on PG and MSSQL."""
import io
import json
from datetime import timedelta

import pytest

from stowmesh import calibrate, picksim, space
from stowmesh.core import DomainError, setting
from stowmesh.db import MS, MY, PG
from tests.dbs import immutable
from tools import pick_sim, synth


def _sim(db):
    with db.connect() as c:
        wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'SYN'")
        days = picksim.history_days(c, wh)
        busy = max(days, key=lambda d: (picksim.day_tasks(c, wh, d)[0].__len__(), d))
        base = picksim.simulate_day(c, wh, busy)
        again = picksim.simulate_day(c, wh, busy.isoformat())
        one_by_one = picksim.simulate_day(c, wh, busy, rules=[{"name": "One by one", "pick": "discrete"}])
        crew = picksim.simulate_day(c, wh, busy, pickers=4)
        slow = picksim.simulate_day(c, wh, busy, settings={"pick_stop_s": "90"})
        stop_after = setting(c, wh, "pick_stop_s")          # the injected setting does not stay after the simulation
        with pytest.raises(DomainError):
            picksim.simulate_day(c, wh, busy, settings={"pick_stop_s": "-1"})
        week = picksim.simulate(c, wh, days[-3:])
    return {"base": base, "again": again, "one": one_by_one, "crew": crew, "slow": slow, "stop": stop_after,
            "week": week, "days": len(days)}


def test_simulate_tiny_day(tmp_path):
    sc = synth.generate(1, "tiny")
    res = synth.bulk(sc, "sm_test_picksim", (PG, MS), quiet=True, rows=str(tmp_path), then=_sim)
    pg, ms = res["then"][PG], res["then"][MS]
    assert {k: v for k, v in pg.items() if k != "week"} == {k: v for k, v in ms.items() if k != "week"}
    assert pg["week"]["days"] == ms["week"]["days"] and pg["week"]["total"] == ms["week"]["total"]
    b = pg["base"]
    assert b == pg["again"]                                            # deterministic
    assert b["orders"] > 0 and b["runs"] > 0 and b["lines"] >= b["orders"] and b["meters"] > 0 and b["work_s"] > 0
    assert b["on_time"] + b["late"] + b["no_due"] == b["orders"]
    # other rules = other runs (every order on its own), the same lines
    one = pg["one"]
    assert one["runs"] == one["orders"] == b["orders"] and one["lines"] == b["lines"]
    assert set(one["by_rule"]) == {"One by one"}
    # more pickers finish sooner and manage at least as many orders; the work is the same
    crew = pg["crew"]
    assert crew["work_s"] == b["work_s"] and crew["end"] <= b["end"] and crew["on_time"] >= b["on_time"]
    # a longer stop (setting as input) makes the work longer, nothing was written
    assert pg["slow"]["work_s"] > b["work_s"] and pg["stop"] != "90"
    assert len(pg["week"]["days"]) >= 1 and pg["week"]["total"]["orders"] >= 1


DELAY_S = 240


def slow_down(c, hits, delay_s=DELAY_S):
    """Every hop from hits slower by delay_s: its target pick and all later movements of the picker are shifted
    (the other hops stay as long as they were). From the latest one, so the shifts add up. Movements are immutable —
    the guard is turned off for a moment on the test database."""
    immutable(c, "stock_movement", False)
    at = {p["to_movement"]: c.scalar("SELECT occurred_at FROM stowmesh.stock_movement WHERE id = %(i)s",
                                     {"i": p["to_movement"]}) for p in hits}
    for p in sorted(hits, key=lambda p: (at[p["to_movement"]], p["to_movement"]), reverse=True):
        for r in c.all("SELECT id, occurred_at FROM stowmesh.stock_movement "
                       "WHERE user_id = %(u)s AND occurred_at >= %(t)s", {"u": p["user_id"], "t": at[p["to_movement"]]}):
            c.execute("UPDATE stowmesh.stock_movement SET occurred_at = %(n)s WHERE id = %(i)s AND occurred_at = %(t)s",
                      {"n": r.occurred_at + timedelta(seconds=delay_s), "i": r.id, "t": r.occurred_at})
    immutable(c, "stock_movement", True)
    c.commit()


def _cal(db):
    """Calibration, then hops in one space (less than half of all) slower, and calibration again."""
    with db.connect() as c:
        wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'SYN'")
        base = calibrate.calibrate(c, wh, pairs=True)
        again = calibrate.calibrate(c, wh, pairs=True)
        cands = [s for s in base["spaces"] if 3 <= s["hops"] <= base["hops"] // 2]
        target = min(cands, key=lambda s: (-s["hops"], s["code"]))["space_id"]
        hits = [p for p in base["pairs"] if p["space"] == target]
        slow_down(c, hits)
        after = calibrate.calibrate(c, wh, pairs=True)
    return {"base": base, "again": again, "target": target, "hits": len(hits), "after": after}


def test_calibrate_finds_slow_space(tmp_path):
    sc = synth.generate(1, "tiny")
    res = synth.bulk(sc, "sm_test_pickcal", (PG, MS), quiet=True, rows=str(tmp_path), then=_cal)
    pg, ms = res["then"][PG], res["then"][MS]
    assert pg == ms                                                    # rovnako na PG aj MSSQL
    b = pg["base"]
    assert b == pg["again"] and b["hops"] > 0 and b["factor"] > 0 and b["spaces"] and b["edges"]
    for p in b["pairs"]:
        assert p["actual_s"] > 0 and p["model_s"] > 0 and p["from"] != p["to"]
    assert sum(s["hops"] for s in b["spaces"]) == b["hops"]
    assert any(p["edges"] for p in b["pairs"]) and any(not p["edges"] for p in b["pairs"])
    # the slowed space comes out on top, marked, with an excess ≈ the slowdown
    a = pg["after"]
    assert a["hops"] == b["hops"] and a["factor"] < b["factor"] * 2
    top = a["spaces"][0]
    assert top["space_id"] == pg["target"] and top["hops"] == pg["hits"]
    assert top["flag"] and top["deviation"] > 0.25 and top["excess_per_hop_s"] > DELAY_S * 0.7


VARIANTS = {"current": {}, "one by one": {"rules": [{"name": "One", "pick": "discrete"}]}, "crew": {"pickers": 3}}


def _campus(db, tmp):
    """Two buildings (profile campus): CLI run/compare/calibrate, then hops by car slower and calibration again."""
    name = db.params["dbname"]
    dialect = {PG: "pg", MS: "mssql", MY: "mariadb"}[db.dialect]
    vf = tmp / f"variants_{dialect}.json"
    vf.write_text(json.dumps(VARIANTS), encoding="utf-8")
    base_args = ["--dialect", dialect, "--db", name, "--json"]
    cli = {cmd: pick_sim.main([cmd, *base_args, *extra], out=io.StringIO())
           for cmd, extra in (("run", ["--pickers", "2"]), ("compare", ["--variants", str(vf)]), ("calibrate", []))}
    text = io.StringIO()
    pick_sim.main(["calibrate", "--dialect", dialect, "--db", name], out=text)
    with db.connect() as c:
        wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'SYN'")
        direct = picksim.simulate(c, wh, pickers=2)
        # space model as input: a longer stop in all spaces; after the simulation the model stays as it was
        before = (setting(c, wh, "route_version"), space.export_model(c, wh))
        changed = space.export_model(c, wh)
        for s in changed["spaces"]:
            s["stop_s"] = 120
        slow = picksim.simulate(c, wh, pickers=2, model={"model": changed})
        kept = before == (setting(c, wh, "route_version"), space.export_model(c, wh))
        direct_again = picksim.simulate(c, wh, pickers=2)
        base = calibrate.calibrate(c, wh, pairs=True)
        car = next(e["id"] for e in base["edges"] if {e["from"], e["to"]} == {"HALL-PARK", "BLD2-PARK"})
        hits = [p for p in base["pairs"] if car in p["edges"]]
        slow_down(c, hits)
        after = calibrate.calibrate(c, wh, pairs=True)
    return {"cli": cli, "text": text.getvalue(), "direct": direct, "base": base, "car": car,
            "slow": slow["total"], "kept": kept, "direct_again": direct_again,
            "hits": sorted(p["to_movement"] for p in hits), "after": after}


def test_two_buildings_cli_and_slow_car_edge(tmp_path):
    sc = synth.generate(1, "tiny", profile="campus")
    res = synth.bulk(sc, "sm_test_pickcampus", (PG, MS), quiet=True, rows=str(tmp_path),
                     then=lambda db: _campus(db, tmp_path))
    pg, ms = res["then"][PG], res["then"][MS]
    assert pg == ms                                                    # rovnako na PG aj MSSQL
    cli, b = pg["cli"], pg["base"]
    assert cli["run"] == pg["direct"] and cli["calibrate"] == {k: v for k, v in b.items() if k != "pairs"}
    assert set(cli["compare"]) == set(VARIANTS)
    one, cur = cli["compare"]["one by one"]["total"], cli["compare"]["current"]["total"]
    assert one["runs"] == one["orders"] == cur["orders"] and one["lines"] == cur["lines"]
    assert "hops" in pg["text"] and "HALL-PARK" in pg["text"]
    # a changed model as input makes the work longer with the same runs and metres; nothing stays in the database
    slow, cur_t = pg["slow"], pg["direct"]["total"]
    assert slow["work_s"] > cur_t["work_s"]
    assert {k: slow[k] for k in ("orders", "lines", "runs", "meters")} == {k: cur_t[k] for k in ("orders", "lines", "runs", "meters")}
    assert pg["kept"] and pg["direct_again"] == pg["direct"]
    # the times of the synthetic warehouse come from the same space layout as the model: pace ≈ 1, nothing marked
    assert 0.8 < b["factor"] < 1.25 and not any(x["flag"] for x in b["spaces"] + b["edges"])
    site = next(s for s in b["spaces"] if s["code"] == "SITE")          # hops between the buildings go by car
    assert site["hops"] == len(pg["hits"]) > 0
    # slower driving by car: a car edge on top (before it only edges with the same hops), suggested seconds higher
    a = pg["after"]
    hops_of = {e["id"]: sorted(p["to_movement"] for p in a["pairs"] if e["id"] in p["edges"]) for e in a["edges"]}
    assert hops_of[pg["car"]] == pg["hits"]
    assert a["edges"][0]["id"] == pg["car"] or hops_of[a["edges"][0]["id"]] == pg["hits"]
    e = next(x for x in a["edges"] if x["id"] == pg["car"])
    # hops by car are ~40 % of all, the median pace shifts a little because of them — so the excess is less than DELAY_S
    assert e["flag"] and e["excess_per_hop_s"] > DELAY_S * 0.5 and e["suggest_s"] > e["model_edge_s"] + DELAY_S * 0.5
    assert a["spaces"][0]["code"] == "SITE" and a["spaces"][0]["flag"]

