"""Picking rules (docs/behaviour.md 3.5): conditions on an order and an action — the picking method and its parameters.

A warehouse has one valid set of rules. An order gets the first rule whose conditions it meets; a rule without
conditions is the default (it must be the last). Without rules DEFAULT applies: by order, without splitting.

Conditions (all optional, "and at the same time"):
  channel, carrier, customer, kind     a text or a list of texts (a field of the order from the ERP; carrier = carrier_code)
  attrs                                {field: value or list} — any fields the adapter put into attrs
  lines_min/max, qty_min/max           number of live lines, pieces
  volume_min/max, weight_min/max       volume (l) and weight (kg) from the item master data
  priority_min/max                     priority of the order
  due_within_min                       the dispatch due date is within N minutes (without a due date it does not match)
  zones_any, zones_only                the order's allocations lie in at least one / only in these zones (codes)
  zones_min/max                        number of zones the order touches
  spaces_any, spaces_only              the same for areas of the space model (area codes)
Akcia: pick (discrete | cluster | batch) a parametre z PARAMS.
"""
import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from .core import NOW, S, D, DomainError, in_list, setting

METHODS = ("discrete", "cluster", "batch")
GROUPING = ("none", "pick", "handling_unit", "parcel")
SPLIT_MODES = ("pass", "merge")

TEXT_COND = {"channel": "channel", "carrier": "carrier", "customer": "customer", "kind": "kind"}
NUM_COND = ("lines", "qty", "volume", "weight", "priority", "zones", "spaces")
SET_COND = ("zones_any", "zones_only", "spaces_any", "spaces_only")
CONDITIONS = (set(TEXT_COND) | {f"{n}_{e}" for n in NUM_COND for e in ("min", "max")} | set(SET_COND)
              | {"attrs", "due_within_min"})

# parameter: (typ, popis)
PARAMS = {
    "wave": (str, "wave template (code) that releases the order"),
    "slots": (int, "number of slots of the cart (cluster)"),
    "cart": (str, "cart type (code)"),
    "max_orders": (int, "at most orders in a run"),
    "max_lines": (int, "at most lines in a run"),
    "max_volume_l": (Decimal, "at most volume in a run (l)"),
    "max_weight_kg": (Decimal, "at most weight in a run (kg)"),
    "max_minutes": (Decimal, "longest estimated time of a run (min)"),
    "split_by": (object, "splitting a run by areas: 'zone' or {'space_level': level name}"),
    "split_mode": (str, "pass = one after another (one parcel goes from area to area), merge = in parallel + merge"),
    "merge_at": (str, "location where the parts are merged (code)"),
    "sort_at": (str, "sorting location in batch (code)"),
    "grouping": (str, "merge level of shipments (at most the warehouse setting pick_grouping)"),
    "priority": (int, "priorita jaziel (0–100)"),
    "travel_mode": (str, "travel mode of the run (code)"),
    "start": (str, "start location of the run (code)"),
    "end": (str, "end location of the run (code)"),
    "sequence": (list, "obmedzenia poradia: heavy_first, fragile_last, no_return"),
    "last_parts": (list, "areas / zones (codes by split_by) whose part goes last (e.g. frozen): "
                         "with pass at the end of the chain, with merge released only after the other parts are handed over"),
}
SEQUENCE = ("heavy_first", "fragile_last", "no_return")

DEFAULT = {"id": None, "seq": 0, "name": "default", "conditions": {}, "method": "discrete", "params": {}}


def _load(v):
    return v if isinstance(v, dict) else json.loads(v or "{}")


def db_now(c):
    return c.scalar(f"SELECT {NOW[c.dialect]}")


# ------------------------------------------------------------------ check when saving

def _num(v, typ, where, errors):
    try:
        x = None if isinstance(v, bool) else D(v)
    except (TypeError, ValueError, InvalidOperation):
        x = None
    if x is None or not x.is_finite() or x < 0 or (typ is int and x != x.to_integral_value()):
        errors.append(f"{where}: {v!r} is not a non-negative {'whole ' if typ is int else ''}number")
        return None
    return int(x) if typ is int else x


def _texts(v, where, errors):
    vals = v if isinstance(v, list) else [v]
    if not vals or not all(isinstance(x, (str, int)) and str(x).strip() for x in vals):
        errors.append(f"{where}: expected a text or a list of texts")
        return None
    out = [str(x).strip() for x in vals]
    return out if isinstance(v, list) else out[0]


def _codes(c, table, wh, codes, col="code"):
    if not codes:
        return set()
    p = {"w": wh}
    return set(c.column(f"SELECT {col} FROM {S}.{table} WHERE warehouse_id = %(w)s "
                        f"AND {col} IN ({in_list('k', sorted(codes), p)})", p))


def _check_conditions(c, wh, cond, where, errors):
    out = {}
    if not isinstance(cond, dict):
        errors.append(f"{where}: conditions must be an object")
        return out
    for k, v in cond.items():
        w = f"{where}.{k}"
        if k not in CONDITIONS:
            errors.append(f"{w}: unknown condition (allowed: {', '.join(sorted(CONDITIONS))})")
        elif k in TEXT_COND:
            x = _texts(v, w, errors)
            if x is not None:
                out[k] = x
        elif k in SET_COND:
            x = _texts(v if isinstance(v, list) else [v], w, errors)
            if x is not None:
                table = "zone" if k.startswith("zones") else "space"
                missing = set(x) - _codes(c, table, wh, set(x))
                if missing:
                    errors.append(f"{w}: unknown {'zones' if table == 'zone' else 'areas'} {', '.join(sorted(missing))}")
                out[k] = x
        elif k == "attrs":
            if not isinstance(v, dict) or not v:
                errors.append(f"{w}: expected an object {{field: value}}")
                continue
            out[k] = {}
            for ak, av in v.items():
                x = _texts(av, f"{w}.{ak}", errors)
                if x is not None:
                    out[k][str(ak)] = x
        else:                                       # *_min, *_max, due_within_min
            x = _num(v, int if k.startswith(("lines", "priority", "zones", "spaces", "due")) else Decimal, w, errors)
            if x is not None:
                out[k] = x
    for n in NUM_COND:
        lo, hi = out.get(f"{n}_min"), out.get(f"{n}_max")
        if lo is not None and hi is not None and lo > hi:
            errors.append(f"{where}: {n}_min is greater than {n}_max")
    return out


def _check_params(c, wh, rule, where, errors):
    out = {}
    for k, v in rule.items():
        if k in ("name", "when", "pick"):
            continue
        w = f"{where}.{k}"
        if k not in PARAMS:
            errors.append(f"{w}: unknown parameter (allowed: {', '.join(sorted(PARAMS))})")
            continue
        typ = PARAMS[k][0]
        if typ in (int, Decimal):
            x = _num(v, typ, w, errors)
            if x is not None:
                if x <= 0 and k != "priority":
                    errors.append(f"{w}: must be positive")
                elif k == "priority" and x > 100:
                    errors.append(f"{w}: the priority is 0–100")
                else:
                    out[k] = int(x) if typ is int else str(x)
        elif typ is str:
            x = _texts(v, w, errors)
            if isinstance(x, list):
                errors.append(f"{w}: expected one text")
            elif x is not None:
                out[k] = x
        elif k == "split_by":
            if v == "zone":
                out[k] = "zone"
            elif isinstance(v, dict) and set(v) == {"space_level"} and isinstance(v["space_level"], str):
                out[k] = {"space_level": v["space_level"].strip()}
            else:
                errors.append(f"{w}: 'zone' or {{space_level: name}}")
        elif k == "sequence":
            vals = v if isinstance(v, list) else [v]
            bad = [x for x in vals if x not in SEQUENCE]
            if bad:
                errors.append(f"{w}: unknown constraint {bad} (allowed: {', '.join(SEQUENCE)})")
            else:
                out[k] = list(vals)
        elif k == "last_parts":
            x = _texts(v if isinstance(v, list) else [v], w, errors)
            if x is not None:
                out[k] = x
    return out


def _check_refs(c, wh, params, method, where, errors):
    """References of a rule to the warehouse master data and the relations of parameters."""
    if "grouping" in params:
        g = params["grouping"]
        if g not in GROUPING:
            errors.append(f"{where}.grouping: {g} (allowed: {', '.join(GROUPING)})")
        elif GROUPING.index(g) > GROUPING.index(setting(c, wh, "pick_grouping")):
            errors.append(f"{where}.grouping: {g} is more than the warehouse setting pick_grouping allows "
                          f"({setting(c, wh, 'pick_grouping')})")
    if "split_mode" in params and params["split_mode"] not in SPLIT_MODES:
        errors.append(f"{where}.split_mode: {params['split_mode']} (allowed: {', '.join(SPLIT_MODES)})")
    if "split_mode" in params and "split_by" not in params:
        errors.append(f"{where}.split_mode without split_by")
    if params.get("split_mode") == "merge" and "merge_at" not in params:
        errors.append(f"{where}: parallel splitting (merge) needs a merge place merge_at")
    if "merge_at" in params and params.get("split_mode") != "merge":
        errors.append(f"{where}.merge_at: only with split_mode merge")
    if method == "batch" and "sort_at" not in params:
        errors.append(f"{where}: batch potrebuje miesto triedenia sort_at")
    if "sort_at" in params and method != "batch":
        errors.append(f"{where}.sort_at: only with batch")
    if "slots" in params and method != "cluster":
        errors.append(f"{where}.slots: only cluster has slots")
    if method == "batch" and params.get("grouping") == "parcel":
        errors.append(f"{where}: batch sorts into parcels of orders — use a common parcel of a shipment (parcel) with cluster")
    if "last_parts" in params:
        if "split_by" not in params:
            errors.append(f"{where}.last_parts without split_by")
        else:
            table = "zone" if params["split_by"] == "zone" else "space"
            unknown = set(params["last_parts"]) - _codes(c, table, wh, set(params["last_parts"]))
            if unknown:
                errors.append(f"{where}.last_parts: unknown {'zones' if table == 'zone' else 'areas'} "
                              f"{', '.join(sorted(unknown))}")
    locs = {params[k] for k in ("merge_at", "sort_at", "start", "end") if k in params}
    missing = locs - _codes(c, "location", wh, locs)
    if missing:
        errors.append(f"{where}: unknown locations {', '.join(sorted(missing))}")
    if "wave" in params and not _codes(c, "wave_template", wh, {params["wave"]}):
        errors.append(f"{where}.wave: wave template {params['wave']} does not exist")
    if "cart" in params and not c.scalar(f"SELECT COUNT(*) FROM {S}.cart_type WHERE code = %(c)s",
                                         {"c": params["cart"]}):
        errors.append(f"{where}.cart: cart type {params['cart']} does not exist")
    if "travel_mode" in params and not c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(c)s",
                                                {"c": params["travel_mode"]}):
        errors.append(f"{where}.travel_mode: travel mode {params['travel_mode']} does not exist")
    level = params.get("split_by", {}).get("space_level") if isinstance(params.get("split_by"), dict) else None
    if level and not c.scalar(f"SELECT COUNT(*) FROM {S}.space WHERE warehouse_id = %(w)s AND level_name = %(l)s",
                              {"w": wh, "l": level}):
        errors.append(f"{where}.split_by: the level of areas {level} is not in the space model")


def normalize(c, wh, rules):
    """Checks a set of rules; returns [(name, conditions, method, params)] or a DomainError with all errors."""
    errors = []
    if not isinstance(rules, list):
        raise DomainError("bad_rules", "Rules must be a list", data={"errors": ["not a list"]})
    out = []
    for i, r in enumerate(rules, 1):
        where = f"pravidlo {i}"
        if not isinstance(r, dict):
            errors.append(f"{where}: must be an object")
            continue
        name = str(r.get("name") or "").strip()
        if not name:
            errors.append(f"{where}: name is missing")
        elif len(name) > 100:
            errors.append(f"{where}: name has at most 100 characters")
        where = f"pravidlo {i} ({name})" if name else where
        method = r.get("pick", "discrete")
        if method not in METHODS:
            errors.append(f"{where}.pick: {method} (allowed: {', '.join(METHODS)})")
        cond = _check_conditions(c, wh, r.get("when") or {}, f"{where}.when", errors)
        params = _check_params(c, wh, r, where, errors)
        _check_refs(c, wh, params, method, where, errors)
        out.append((name, cond, method, params))
    defaults = [i for i, (_, cond, _, _) in enumerate(out, 1) if not cond]
    if defaults and defaults[0] != len(out):
        errors.append(f"rule {defaults[0]} has no conditions (default) — the rules after it would never be used")
    if errors:
        raise DomainError("bad_rules", "The rules have errors ({n})", n=len(errors), data={"errors": errors})
    return out


# ------------------------------------------------------------------ valid rules and choice

def active(c, wh, at=None):
    """The valid set of rules of the warehouse at time at (None = now), sorted by seq."""
    at = at or db_now(c)
    rows = c.all(f"SELECT id, seq, name, conditions, method, params FROM {S}.pick_rule "
                 "WHERE warehouse_id = %(w)s AND valid_from <= %(t)s AND (valid_to IS NULL OR valid_to > %(t)s) "
                 "ORDER BY rule_set DESC, seq", {"w": wh, "t": at})
    if not rows:
        return []
    return [{**r, "conditions": _load(r.conditions), "params": _load(r.params)} for r in rows
            if r.id is not None]


def uses_runs(c):
    """Does some warehouse build runs from more than one order or split them by zones (cluster, batch, split_by),
    release work continuously or have it assigned by the supervisor? Otherwise a run is just another view of an order."""
    for wh in c.column(f"SELECT id FROM {S}.warehouse"):
        if setting(c, wh, "pick_release") != "manual" or setting(c, wh, "pick_assign") != "pull":
            return True
        if any(r["method"] != "discrete" or r["params"].get("split_by") for r in active(c, wh)):
            return True
    return False


def rule_by_id(c, rule_id):
    if rule_id is None:
        return dict(DEFAULT)
    r = c.one(f"SELECT id, seq, name, conditions, method, params FROM {S}.pick_rule WHERE id = %(i)s", {"i": rule_id})
    return {**r, "conditions": _load(r.conditions), "params": _load(r.params)}


def _in(v, want):
    return v in want if isinstance(want, list) else v == want


def matches(cond, f, now):
    for k, want in cond.items():
        if k in TEXT_COND:
            if f.get(TEXT_COND[k]) is None or not _in(str(f[TEXT_COND[k]]), want):
                return False
        elif k == "attrs":
            attrs = f.get("attrs") or {}
            for ak, av in want.items():
                if ak not in attrs or attrs[ak] is None or not _in(str(attrs[ak]), av):
                    return False
        elif k == "due_within_min":
            if f.get("due_at") is None or f["due_at"] > now + timedelta(minutes=int(want)):
                return False
        elif k in SET_COND:
            have = f["zones"] if k.startswith("zones") else f["spaces"]
            if k.endswith("_any") and not have & set(want):
                return False
            if k.endswith("_only") and (not have or not have <= set(want)):
                return False
        else:
            name, end = k.rsplit("_", 1)
            v = len(f[name]) if name in ("zones", "spaces") else f[name]
            if (end == "min" and v < D(want)) or (end == "max" and v > D(want)):
                return False
    return True


def choose(rules, f, now):
    for r in rules:
        if matches(r["conditions"], f, now):
            return r
    return dict(DEFAULT)


# ------------------------------------------------------------------ facts about an order

def chunks(ids, n=900):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def order_facts(c, order_ids):
    """Facts for the conditions of rules and the shipment key: the header from the ERP, sums of live lines, zones and areas of allocations."""
    out, trees = {}, {}
    for part in chunks(sorted(set(order_ids))):
        p = {}
        ids = in_list("o", part, p)
        for r in c.all(f"""
SELECT o.id, o.warehouse_id, o.kind, o.customer_ref, o.ship_to, o.carrier_code, o.channel, o.attrs, o.priority,
       o.due_at, o.created_at, o.erp_doc_no
  FROM {S}.outbound_order o WHERE o.id IN ({ids})""", p):
            out[r.id] = {"id": r.id, "warehouse_id": r.warehouse_id, "kind": r.kind, "customer": r.customer_ref,
                         "ship_to": _load(r.ship_to) if r.ship_to is not None else None, "carrier": r.carrier_code,
                         "channel": r.channel, "attrs": _load(r.attrs) if r.attrs is not None else {},
                         "priority": r.priority, "due_at": r.due_at, "created_at": r.created_at,
                         "erp_doc_no": r.erp_doc_no, "lines": 0, "qty": Decimal(0), "volume": Decimal(0),
                         "weight": Decimal(0), "zones": set(), "spaces": set()}
        for r in c.all(f"""
SELECT l.order_id, COUNT(*) AS n, SUM(l.qty_ordered - l.qty_short) AS q,
       SUM((l.qty_ordered - l.qty_short) * COALESCE(i.volume_l, 0)) AS vol,
       SUM((l.qty_ordered - l.qty_short) * COALESCE(i.weight_kg, 0)) AS kg
  FROM {S}.outbound_line l JOIN {S}.item i ON i.id = l.item_id
 WHERE l.order_id IN ({ids}) AND l.status NOT IN ('cancelled', 'error')
 GROUP BY l.order_id""", p):
            f = out[r.order_id]
            f.update(lines=r.n, qty=D(r.q), volume=D(r.vol), weight=D(r.kg))
        for r in c.all(f"""
SELECT DISTINCT a.order_id, a.warehouse_id, z.code AS zone, le.space_id
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  LEFT JOIN {S}.zone z ON z.id = le.zone_id
 WHERE a.order_id IN ({ids}) AND a.status = 'open'""", p):
            if r.zone is not None:
                out[r.order_id]["zones"].add(r.zone)
            if r.space_id is not None:
                tree = trees.get(r.warehouse_id) or trees.setdefault(r.warehouse_id, space_tree(c, r.warehouse_id))
                out[r.order_id]["spaces"] |= {tree[s]["code"] for s in ancestors(tree, r.space_id)}
    return out


def space_tree(c, wh):
    """Areas of the warehouse {id: {code, parent_id, level_name}}."""
    return {r.id: dict(r) for r in c.all(f"SELECT id, code, parent_id, level_name FROM {S}.space "
                                         "WHERE warehouse_id = %(w)s", {"w": wh})}


def ancestors(tree, space_id):
    """An area and all its parents (from the smallest)."""
    out, seen = [], set()
    while space_id is not None and space_id not in seen:
        seen.add(space_id)
        out.append(space_id)
        space_id = tree[space_id]["parent_id"]
    return out


def group_key(f, fields, tz):
    """Shipment key from the fields of an order (pick_group_key). A missing field = the order is not merged (its own key)."""
    key = []
    for name in fields:
        if name == "ship_date":
            t = f["due_at"] or f["created_at"]
            v = t.astimezone(tz).date().isoformat() if t is not None else None
        elif name == "ship_to":
            v = json.dumps(f["ship_to"], sort_keys=True, ensure_ascii=False) if f["ship_to"] else None
        elif name.startswith("attrs."):
            v = (f["attrs"] or {}).get(name[6:])
        else:
            v = f.get(name)
        if v is None or v == "":
            return ("order", f["id"])
        key.append(str(v))
    return tuple(key)


GROUP_FIELDS = ("customer", "ship_to", "ship_date", "carrier", "channel", "kind")


def group_fields(c, wh):
    fields = [x.strip() for x in setting(c, wh, "pick_group_key").split(",") if x.strip()]
    return fields
