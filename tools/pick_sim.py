"""Picking simulation over warehouse history and calibration of the space model (docs/behaviour.md 3.5).

Changes nothing in the database. A history day = outbound orders whose goods were picked that day, with the places
they were actually taken from; the cart run planner is the same as for a wave release. Rules, warehouse settings and
a space model change are input (current if omitted); a model change is made in the simulation transaction and undone.

    run        cart runs, lines, metres, work minutes, end of work and outbound orders on time, per day
    compare    variants side by side (JSON {"name": {"rules": [...], "settings": {...}, "model": {...}, "pickers": N}})
    calibrate  scan-to-scan times vs. the model: people's pace, units/edges with large deviation, edge seconds proposal

    .venv\\Scripts\\python tools\\pick_sim.py run --db stowmesh_synth --days 2026-03-02 --pickers 3
    .venv\\Scripts\\python tools\\pick_sim.py run --db stowmesh_synth --rules rules.json --set pick_stop_s=20
    .venv\\Scripts\\python tools\\pick_sim.py compare --db stowmesh_synth --variants variants.json
    .venv\\Scripts\\python tools\\pick_sim.py calibrate --dialect mssql --db stowmesh_synth --threshold 0.3
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stowmesh import calibrate, picksim  # noqa: E402
from stowmesh.db import MS, MY, PG  # noqa: E402
from tests.dbs import SERVERS  # noqa: E402


def _days(c, wh, spec):
    """'2026-03-02,2026-03-04' or '2026-03-02..2026-03-06'; None = all history days."""
    if not spec:
        return None
    if ".." in spec:
        a, b = spec.split("..")
        return [d for d in picksim.history_days(c, wh) if a <= d.isoformat() <= b]
    return [x.strip() for x in spec.split(",") if x.strip()]


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _settings(pairs):
    out = {}
    for p in pairs or ():
        k, _, v = p.partition("=")
        out[k.strip()] = v.strip()
    return out


def _min(s):
    return f"{s / 60:.0f}"


def _print_run(res, out):
    print(f"{'day':10} {'orders':>7} {'lines':>6} {'runs':>5} {'meters':>8} {'min':>6} {'end':>6} "
          f"{'on time':>9} {'late':>7}", file=out)
    for d in res["days"]:
        print(f"{d['day']:10} {d['orders']:7} {d['lines']:6} {d['runs']:5} {d['meters'] or 0:8.0f} "
              f"{_min(d['work_s']):>6} {d['end']:>6} {d['on_time']:9} {d['late']:7}", file=out)
    t = res["total"]
    print(f"{'spolu':10} {t['orders']:7} {t['lines']:6} {t['runs']:5} {t['meters'] or 0:8.0f} {_min(t['work_s']):>6} "
          f"{'':>6} {t['on_time']:9} {t['late']:7}", file=out)


def _print_compare(res, out):
    names = list(res)
    keys = (("orders", "orders"), ("lines", "lines"), ("runs", "runs"), ("meters", "meters"),
            ("work_s", "work minutes"), ("on_time", "on time"), ("late", "late"))
    w = max(12, *(len(n) for n in names))
    print(f"{'':14}" + "".join(f"{n:>{w + 2}}" for n in names), file=out)
    for k, label in keys:
        vals = [res[n]["total"][k] or 0 for n in names]
        cells = [_min(v) if k == "work_s" else f"{v:.0f}" for v in vals]
        print(f"{label:14}" + "".join(f"{x:>{w + 2}}" for x in cells), file=out)


def _print_cal(res, out, limit):
    skipped = ", ".join(f"{k} {v}" for k, v in res["skipped"].items())
    print(f"hops {res['hops']} (skipped: {skipped}), pace of people (median actual/model) {res['factor']}",
          file=out)
    print("celky:", file=out)
    for s in res["spaces"][:limit]:
        print(f"  {'!' if s['flag'] else ' '} {s['code'] or '-':12} {s['level'] or '':10} prechodov {s['hops']:5} "
              f"deviation {s['deviation']:+.0%}  excess/hop {s['excess_per_hop_s']:+.1f} s", file=out)
    print("hrany:", file=out)
    for e in res["edges"][:limit]:
        print(f"  {'!' if e['flag'] else ' '} {e['from']} -> {e['to']}: prechodov {e['hops']:5} "
              f"deviation {e['deviation']:+.0%}  model {e['model_edge_s']} s, suggested {e['suggest_s']} s", file=out)


def main(argv=None, out=None):
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=("run", "compare", "calibrate"))
    ap.add_argument("--dialect", choices=("pg", "mssql", "mariadb"), default="pg")
    ap.add_argument("--db", required=True)
    ap.add_argument("--warehouse", help="warehouse code (first one if omitted)")
    ap.add_argument("--days", help="days: 2026-03-02,2026-03-03 or 2026-03-02..2026-03-06 (all if omitted)")
    ap.add_argument("--rules", help="run: JSON with a rule set (current ones if omitted)")
    ap.add_argument("--set", action="append", metavar="NAME=VALUE", help="run: warehouse setting as input")
    ap.add_argument("--model", help="run: JSON with a space model change {model, scope} (as import; nothing persists)")
    ap.add_argument("--pickers", type=int, default=1)
    ap.add_argument("--shift", default="06:00", help="shift start")
    ap.add_argument("--release-every", type=int, default=60, help="release every N minutes (0 = all in the morning)")
    ap.add_argument("--variants", help="compare: JSON with variants")
    ap.add_argument("--max-gap", type=float, default=600, help="calibrate: longest hop in seconds")
    ap.add_argument("--min-hops", type=int, default=3)
    ap.add_argument("--threshold", type=float, default=0.25, help="calibrate: deviation to flag")
    ap.add_argument("--limit", type=int, default=15, help="calibrate: rows of units and edges in the output")
    ap.add_argument("--json", action="store_true", help="result as JSON")
    a = ap.parse_args(argv)
    db = SERVERS[{"pg": PG, "mssql": MS, "mariadb": MY}[a.dialect]].with_db(a.db)
    with db.connect() as c:
        sql = "SELECT MIN(id) FROM stowmesh.warehouse" + (" WHERE code = %(c)s" if a.warehouse else "")
        wh = c.scalar(sql, {"c": a.warehouse} if a.warehouse else None)
        if wh is None:
            sys.exit(f"warehouse {a.warehouse} does not exist")
        days = _days(c, wh, a.days)
        common = {"pickers": a.pickers, "shift_start": a.shift, "release_every_min": a.release_every}
        if a.command == "run":
            res = picksim.simulate(c, wh, days, rules=_load(a.rules) if a.rules else None,
                                   settings=_settings(a.set), model=_load(a.model) if a.model else None, **common)
        elif a.command == "compare":
            if not a.variants:
                sys.exit("compare potrebuje --variants")
            res = {}
            for name, v in _load(a.variants).items():
                kw = {**common, **{k: v[k] for k in ("pickers", "shift_start", "release_every_min") if k in v}}
                res[name] = picksim.simulate(c, wh, days, rules=v.get("rules"), settings=v.get("settings"),
                                             model=v.get("model"), **kw)
        else:
            res = calibrate.calibrate(c, wh, days, max_gap_s=a.max_gap, min_hops=a.min_hops,
                                      threshold=a.threshold)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1, default=str), file=out)
    elif a.command == "run":
        _print_run(res, out)
    elif a.command == "compare":
        _print_compare(res, out)
    else:
        _print_cal(res, out, a.limit)
    return res


if __name__ == "__main__":
    main()
