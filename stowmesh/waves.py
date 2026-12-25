"""Waves, runs and picking rules (docs/behaviour.md 3.5): warehouse settings, rules, wave templates, wave release,
building runs and assigning them to pickers.

Flow: orders in state allocated wait in the pool. A wave releases them at once (manually, at template times, at a count,
by the carrier's departure, or continuously when a picker asks for work). At release a rule is chosen for every order
(pickrules), the orders are merged into shipments (key pick_group_key, merge level), packed into runs
by limits (slots, lines, volume, weight, time), a run is split by the rule into zones or areas
of the space model and its tasks are sorted by the route (route). A task stays an order line with a fixed ID.

Locks: orders -> lines -> tasks -> runs -> wave (by id).
"""
import json
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import pickrules, route, shipments
from .core import (BATCH_MOVE, DBNOW, DEFAULTS, LABEL_SHEETS, MEASURE_MAX, NOW, PROFILES, S, D, Ctx, DomainError, Msg,
                   Retry, _FOREIGN_CODE, _history, default_of, in_list, insert, lock, lock_ids, new_status, normalize_code, one, quantity, sets, set_status, setting,
                   simple_pattern, update, works_in)
from .db import Row
from .parts import part_of
from .pickrules import GROUPING, chunks, db_now
from .runs import LIVE, new_run

COMMANDS = ("set_setting", "reset_setting", "set_pick_rules", "upsert_wave_template", "set_carrier_departures", "set_work_scope",
            "upsert_cart_type", "create_wave", "release_wave", "unrelease_wave", "cancel_wave", "wave_tick",
            "take_next_run", "assign_run", "unassign_run", "leave_run", "start_run")
INTERNAL = ("tick_abandoned", "tick_template")     # parts of the scheduler (wave_tick), not in the API

log = logging.getLogger("stowmesh.waves")

_LIVE_SQL = "('open', 'assigned', 'in_progress')"


# ------------------------------------------------------------------ warehouse settings

def _int_range(lo, hi=None):
    def check(v):
        x = int(v)
        if x < lo or (hi is not None and x > hi):
            raise ValueError
        return str(x)
    return check


def _dec_pos(v):
    x = D(v)
    if not x.is_finite() or x <= 0:
        raise ValueError
    return format(x.normalize(), "f")


def _choice(*opts):
    def check(v):
        if v not in opts:
            raise ValueError
        return v
    return check


def _short_release(v):
    if v in ("now", "wait"):
        return v
    return _int_range(1, 720)(v)


def _sscc_prefix(v):
    """Z88: extension digit + GS1 company prefix; the rest of 17 digits is the serial number (at least 5 digits)."""
    if not (v.isascii() and v.isdigit() and 1 <= len(v) <= 12):
        raise ValueError
    return v


def _abc_split(v):
    """B1 variant 3: "A,B" — the share of pick lines (%) up to which an item is in class A, then B; 1 ≤ A < B ≤ 100."""
    a, b = (int(x) for x in v.split(","))
    if not 1 <= a < b <= 100:
        raise ValueError
    return f"{a},{b}"


def _group_key(v):
    fields = [x.strip() for x in v.split(",") if x.strip()]
    if not fields or any(f not in pickrules.GROUP_FIELDS and not (f.startswith("attrs.") and len(f) > 6)
                         for f in fields):
        raise ValueError
    return ",".join(fields)


def _pattern(v):
    """Z93 (review v19 H2): a regular expression of a whole code; it must compile, must not match an empty code and may
    have at most 200 characters; only a simple shape (core.simple_pattern)."""
    if not v:
        return ""
    if len(v) > 200 or not simple_pattern(v) or re.compile(v).fullmatch(""):
        raise ValueError
    return v


EMAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")


def _emails(v):
    """B3.9: e-mail addresses separated by commas (or semicolons), lowercase, no repeats; empty = off."""
    out = []
    for x in re.split(r"[,;\s]+", v.lower()):
        if x and x not in out:
            if not EMAIL.fullmatch(x):
                raise ValueError
            out.append(x)
    v = ",".join(out)
    if len(v) > 200:
        raise ValueError
    return v


def _events(v):
    from .alerts import EVENTS
    got = {x.strip() for x in v.split(",") if x.strip()}
    if got - set(EVENTS):
        raise ValueError
    return ",".join(e for e in EVENTS if e in got)


SETTINGS = {
    "pick_count_pct": _int_range(0, 100), "pick_count_cooldown_days": _int_range(0),
    "surplus_pct": _int_range(0), "surplus_qty": _int_range(0), "low_qty_confirm": _int_range(0),
    "tags_enabled": _choice("0", "1"), "signal_half_life_days": _int_range(1), "recount_daily": _int_range(0),
    "recount_min_score": _dec_pos, "later_limit": _int_range(1), "returns_unannounced": _choice("0", "1"),
    "return_damaged_hold": lambda v: v, "receipt_damaged_hold": lambda v: v, "issue_unannounced": _choice("0", "1"),
    "loan_days": _int_range(0, 3650), "count_check": _choice("0", "1"),
    "pick_help_places": _int_range(0, 100000), "parcel_check_block": _choice("0", "1"),
    "short_release": _short_release,
    "sscc_prefix": _sscc_prefix,
    "release_labels": lambda v: v if v == "auto" else _int_range(0, 20)(v),
    "label_printer": lambda v: normalize_code(v) if v else "",
    "receipt_location": lambda v: normalize_code(v) if v else "",
    "label_sheet": _choice(*LABEL_SHEETS),
    "hold_erp_codes": lambda v: ",".join(sorted({normalize_code(x) for x in v.split(",") if x.strip()})),
    "pick_grouping": _choice(*GROUPING), "pick_group_key": _group_key,
    "pick_release": _choice("manual", "continuous"), "pick_assign": _choice("pull", "push"),
    "pick_abandon_min": _int_range(1), "route_start": lambda v: v, "route_end": lambda v: v,
    "pick_alloc": _choice("fifo", "distance"), "pick_alloc_days": _int_range(0), "pick_min_life_days": _int_range(0),
    "pick_stop_s": _dec_pos, "pick_speed_mps": _dec_pos,
    "foreign_tag_pattern": _pattern, "live": _choice("0", "1"), "putaway_reserve_min": _int_range(0, 1440),
    "putaway_new_item": _choice("none", "nearest"), "abc_days": _int_range(1, 3650), "abc_split": _abc_split,
    "offline_max_steps": _int_range(0, 100000), "offline_max_hours": _int_range(1, 72),
    "notify_emails": _emails, "notify_events": _events, "notify_new_goods_hours": _int_range(1, 24 * 30),
    "notify_erp_wait_hours": _int_range(1, 24 * 30), "receipt_part_min": _int_range(0, 1440),
    "loans_enabled": _choice("0", "1"), "batch_move": _choice(*BATCH_MOVE),
    "receipt_location_shelf": _choice("0", "1"),
    "profile": _choice("", *PROFILES),
}
INTERNAL_SETTINGS = ("route_version",)       # written by the system itself (space model), not by set_setting


def _put_setting(c, wh, name, value):
    p = {"w": wh, "n": name, "v": value}
    if not c.execute(f"UPDATE {S}.setting SET value = %(v)s WHERE warehouse_id = %(w)s AND name = %(n)s", p):
        c.execute(f"INSERT INTO {S}.setting (warehouse_id, name, value) VALUES (%(w)s, %(n)s, %(v)s)", p)


def _grouping_fits(c, wh, v):
    for r in pickrules.active(c, wh):
        g = r["params"].get("grouping")
        if g and GROUPING.index(g) > GROUPING.index(v):
            raise DomainError("bad_setting", "Rule {rule} merges at level {g} — change it first", rule=r["name"], g=g)


def _log_setting(c, ctx, wh, name, old, new, **extra):
    """Review v19 #287: who changed what, when and from what (web Settings)."""
    insert(c, "event_log", dict(event_type="setting", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id,
                                payload=json.dumps({"warehouse_id": wh, "name": name, "from": old, "to": new, **extra})),
           returning=False)


RECEIPT_PLACE = ("receipt_location", "receipt_location_shelf", "profile")


def _receipt_place_fits(c, wh):
    """B4: with receipt_location_shelf = 0 the receipt location must be a place of the kind receiving (checked after the
    change is written, the command rolls back with it)."""
    code = setting(c, wh, "receipt_location")
    if code and setting(c, wh, "receipt_location_shelf") != "1" and c.scalar(
            f"SELECT COUNT(*) FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(v)s AND kind <> 'receiving'",
            {"w": wh, "v": code}):
        raise DomainError("bad_setting", "The receipt location {code} is not a receiving place — only such a place is "
                          "allowed (setting receipt_location_shelf)", code=code)


def _own_settings(c, wh):
    return {r.name: r.value for r in c.all(f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s", {"w": wh})}


def set_setting(c, ctx, *, warehouse_id, name, value, keep=False):
    """A warehouse setting (docs/behaviour.md 6, core.DEFAULTS). The value is checked by the kind of the setting;
    narrowing pick_grouping below the level used by valid rules is refused. B4: the setting profile changes the defaults
    of the others (core.PROFILES); keep=True writes the values a setting has now by hand wherever the new profile would
    change them, so nothing behaves differently (an existing warehouse taking a profile)."""
    if name not in SETTINGS:
        raise DomainError("bad_setting", "Setting {name} does not exist or is not changed by this command", name=name)
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    raw = "" if value is None else str(value).strip()
    try:
        v = SETTINGS[name](raw)
    except (ValueError, ArithmeticError, re.error):
        raise DomainError("bad_setting", "Setting {name}: invalid value {raw}", name=name, raw=repr(raw)) from None
    if name in ("route_start", "route_end", "return_damaged_hold", "receipt_damaged_hold") and v:
        table, col = ("hold_code", "code") if name.endswith("_damaged_hold") else ("location", "code")
        extra = "" if table == "hold_code" else " AND warehouse_id = %(w)s"
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.{table} WHERE {col} = %(v)s{extra}", {"v": v, "w": warehouse_id}):
            raise DomainError("bad_setting", "Setting {name}: {v} does not exist", name=name, v=v)
    if name == "receipt_location" and v and not c.scalar(
            f"SELECT COUNT(*) FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(v)s AND kind NOT IN "
            f"('tag', 'cart', 'loan') AND is_active = %(t)s", {"w": warehouse_id, "v": v, "t": True}):    # review v19 T11
        raise DomainError("bad_setting", "Setting {name}: {v} does not exist", name=name, v=v)
    if name == "label_printer" and v and not c.scalar(
            f"SELECT COUNT(*) FROM {S}.printer WHERE warehouse_id = %(w)s AND code = %(v)s", {"w": warehouse_id, "v": v}):
        raise DomainError("bad_setting", "Setting {name}: {v} does not exist", name=name, v=v)
    if name == "hold_erp_codes":
        for code in filter(None, v.split(",")):
            if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(v)s", {"v": code}):
                raise DomainError("bad_setting", "Setting {name}: hold code {code} does not exist", name=name,
                                  code=code)
    if name == "pick_grouping":
        _grouping_fits(c, warehouse_id, v)
    old = setting(c, warehouse_id, name)
    if name == "live" and old == "1" and v == "0":      # the opening stock is written only before
        raise DomainError("bad_setting", "Setting {name}: a warehouse in operation does not go back", name=name)
    kept = []
    if name == "profile" and keep and old != v:
        own = _own_settings(c, warehouse_id)
        for n in sorted(SETTINGS):
            if n != "profile" and n not in own and default_of(old, n) != default_of(v, n):
                _put_setting(c, warehouse_id, n, default_of(old, n))
                _log_setting(c, ctx, warehouse_id, n, default_of(old, n), default_of(old, n), kept=True)
                kept.append(n)
    _put_setting(c, warehouse_id, name, v)
    if name in RECEIPT_PLACE:
        _receipt_place_fits(c, warehouse_id)
    if old != v:
        _log_setting(c, ctx, warehouse_id, name, old, v)
    out = {"warehouse_id": warehouse_id, "name": name, "value": v}
    if name == "profile":
        out["kept"] = kept
    if name == "foreign_tag_pattern" and v:
        out["matches"] = _pattern_matches(c, warehouse_id, re.compile(v))
    return out


def reset_setting(c, ctx, *, warehouse_id, name):
    """B4: a setting set by hand goes back to the default of the profile of the warehouse (core.DEFAULTS without one)."""
    if name not in SETTINGS:
        raise DomainError("bad_setting", "Setting {name} does not exist or is not changed by this command", name=name)
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    old = setting(c, warehouse_id, name)
    if name == "live" and old == "1":
        raise DomainError("bad_setting", "Setting {name}: a warehouse in operation does not go back", name=name)
    new = DEFAULTS[name] if name == "profile" else default_of(setting(c, warehouse_id, "profile"), name)
    if name == "pick_grouping":
        _grouping_fits(c, warehouse_id, new)
    c.execute(f"DELETE FROM {S}.setting WHERE warehouse_id = %(w)s AND name = %(n)s", {"w": warehouse_id, "n": name})
    if name in RECEIPT_PLACE:
        _receipt_place_fits(c, warehouse_id)
    if old != new:
        _log_setting(c, ctx, warehouse_id, name, old, new, reset=True)
    return {"warehouse_id": warehouse_id, "name": name, "value": new}


def _pattern_matches(c, wh, rx):
    """Review v19 H2: what an existing code of the warehouse the pattern of foreign labels would take — adopted codes
    (expected) and codes of places, SKUs and barcodes (these stay what they are, but the office should see the overlap)."""
    def n(sql, p=None):
        return sum(1 for x in c.column(sql, p or {}) if x and _FOREIGN_CODE.fullmatch(str(x)) and rx.fullmatch(str(x)))
    return {"adopted": n(f"SELECT code FROM {S}.tag_import"),
            "locations": n(f"SELECT code FROM {S}.location WHERE warehouse_id = %(w)s AND kind <> 'tag'", {"w": wh}),
            "skus": n(f"SELECT sku FROM {S}.item"),
            "barcodes": n(f"SELECT barcode FROM {S}.item_barcode")}


# ------------------------------------------------------------------ rules, templates, scope of work

def set_pick_rules(c, ctx, *, warehouse_id, rules, reason, valid_from=None):
    """A new set of picking rules (docs/behaviour.md 3.5) — all at once. Valid from valid_from (by default now);
    the previous set is valid until valid_from. Runs that already exist finish by their rules."""
    if not reason or not str(reason).strip():
        raise DomainError("reason_required", "A change of the rules needs a reason")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    norm = pickrules.normalize(c, warehouse_id, rules)
    now = db_now(c)
    vf = valid_from or now
    if vf < now - timedelta(minutes=5):
        raise DomainError("bad_rules", "Rules cannot be valid in the past", data={"errors": ["valid_from is in the past"]})
    p = {"w": warehouse_id, "t": vf}
    rs = c.scalar(f"SELECT COALESCE(MAX(rule_set), 0) + 1 FROM {S}.pick_rule WHERE warehouse_id = %(w)s", p)
    c.execute(f"UPDATE {S}.pick_rule SET valid_to = CASE WHEN valid_from > %(t)s THEN valid_from ELSE %(t)s END "
              "WHERE warehouse_id = %(w)s AND (valid_to IS NULL OR valid_to > %(t)s)", p)
    for seq, (name, cond, method, params) in enumerate(norm, 1):
        insert(c, "pick_rule", dict(warehouse_id=warehouse_id, rule_set=rs, seq=seq, name=name,
                                    conditions=json.dumps(cond, sort_keys=True, ensure_ascii=False),
                                    method=method, params=json.dumps(params, sort_keys=True, ensure_ascii=False),
                                    valid_from=vf, reason=str(reason).strip()[:500], created_by=ctx.user_id))
    return {"warehouse_id": warehouse_id, "rule_set": rs, "rules": len(norm), "valid_from": vf}


def _times(v):
    out = []
    for t in str(v).split(","):
        t = t.strip()
        if len(t) != 5 or t[2] != ":" or not (t[:2] + t[3:]).isdigit() or int(t[:2]) > 23 or int(t[3:]) > 59:
            raise DomainError("bad_template", "Time {t} is not HH:MM", t=repr(t))
        out.append(t)
    return sorted(set(out))


def _days(v):
    if v is None or str(v).strip() == "":
        return None
    d = "".join(sorted(set(str(v).strip())))
    if not d or any(ch not in "1234567" for ch in d):
        raise DomainError("bad_template", "Days are the digits 1 (Monday) to 7 (Sunday)")
    return d


def upsert_wave_template(c, ctx, *, warehouse_id, code, name, release_mode, times=None, days=None, min_orders=None,
                         max_wait_min=None, lead_min=None, carrier_code=None, is_active=True):
    """A wave template (docs/behaviour.md 3.5): manual, scheduled (times "HH:MM,…"), count (min_orders and/or
    max_wait_min), continuous (a run at "Next work"), carrier (the dispatch time from the document, otherwise the
    departures of carrier carrier_code — minus lead_min)."""
    code = str(code).strip()
    if not code or len(code) > 20:
        raise DomainError("bad_template", "A template code has 1–20 characters")
    if release_mode not in ("manual", "scheduled", "count", "continuous", "carrier"):
        raise DomainError("bad_template", "Unknown release mode {mode}", mode=release_mode)
    tm = ",".join(_times(times)) if times else None
    if release_mode == "scheduled" and not tm:
        raise DomainError("bad_template", "Release at times needs times")
    if release_mode == "count" and not (min_orders or max_wait_min):
        raise DomainError("bad_template", "Release at a count needs min_orders or max_wait_min")
    if release_mode == "carrier" and not carrier_code:
        raise DomainError("bad_template", "Release by departure needs carrier_code")
    vals = dict(name=str(name).strip(), release_mode=release_mode, times=tm, days=_days(days),
                min_orders=min_orders, max_wait_min=max_wait_min, lead_min=lead_min, carrier_code=carrier_code,
                is_active=bool(is_active))
    tid = c.scalar(f"SELECT id FROM {S}.wave_template WHERE warehouse_id = %(w)s AND code = %(c)s",
                   {"w": warehouse_id, "c": code})
    if tid is None:
        tid = insert(c, "wave_template", dict(warehouse_id=warehouse_id, code=code, **vals))
    else:
        update(c, "wave_template", tid, vals)
    return {"template_id": tid, "code": code}


def set_carrier_departures(c, ctx, *, warehouse_id, carrier_code, times, days=None, lead_min=60):
    """A carrier's departure plan (docs/behaviour.md 3.5): replaces its previous times. Used for orders without
    a dispatch time from the ERP (due_at) and for wave templates by departure."""
    carrier_code = str(carrier_code).strip()
    if not carrier_code:
        raise DomainError("bad_template", "The carrier is missing")
    c.execute(f"DELETE FROM {S}.carrier_departure WHERE warehouse_id = %(w)s AND carrier_code = %(c)s",
              {"w": warehouse_id, "c": carrier_code})
    tm = _times(times) if times else []
    for t in tm:
        insert(c, "carrier_departure", dict(warehouse_id=warehouse_id, carrier_code=carrier_code, days=_days(days),
                                            depart_time=t, lead_min=int(lead_min)), returning=False)
    return {"carrier_code": carrier_code, "departures": tm}


def set_work_scope(c, ctx, *, user_id, warehouse_id, zone_codes=None, space_codes=None):
    """Where a picker may take runs (zones, areas of the space model); empty = everywhere."""
    one(c, f"SELECT id FROM {S}.app_user WHERE id = %(u)s", {"u": user_id}, Msg("User {id}", id=user_id))
    if zone_codes or space_codes:               # an old scope may always be taken away
        works_in(c, user_id, warehouse_id)
    c.execute(f"DELETE FROM {S}.work_scope WHERE user_id = %(u)s AND warehouse_id = %(w)s",
              {"u": user_id, "w": warehouse_id})
    for col, table, codes in (("zone_id", "zone", zone_codes or []), ("space_id", "space", space_codes or [])):
        for code in codes:
            rid = c.scalar(f"SELECT id FROM {S}.{table} WHERE warehouse_id = %(w)s AND code = %(c)s",
                           {"w": warehouse_id, "c": code})
            if rid is None:
                raise DomainError("not_found", "Zone {code} does not exist" if table == "zone"
                                  else "Area {code} does not exist", code=code)
            insert(c, "work_scope", {"user_id": user_id, "warehouse_id": warehouse_id, col: rid})
    return {"user_id": user_id, "zones": list(zone_codes or []), "spaces": list(space_codes or [])}


def upsert_cart_type(c, ctx, *, code, name, slots, max_volume_l=None, max_weight_kg=None, travel_mode=None):
    """A cart type (docs/behaviour.md 3.5): number of slots, volume and weight limits, travel mode."""
    code = str(code).strip()
    if not code:
        raise DomainError("bad_cart", "The cart type code is missing")
    if travel_mode and not c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(m)s", {"m": travel_mode}):
        raise DomainError("not_found", "Travel mode {mode} does not exist", mode=travel_mode)
    vals = dict(name=str(name).strip(), slots=int(slots), travel_mode=travel_mode,
                **{k: None if v is None else quantity(v, maximum=MEASURE_MAX, what=k)
                   for k, v in (("max_volume_l", max_volume_l), ("max_weight_kg", max_weight_kg))})
    if c.scalar(f"SELECT COUNT(*) FROM {S}.cart_type WHERE code = %(c)s", {"c": code}):
        p = {"c": code}
        c.execute(f"UPDATE {S}.cart_type SET {sets(c, vals, p)} WHERE code = %(c)s", p)
    else:
        insert(c, "cart_type", dict(code=code, **vals), returning=False)
    return {"code": code}


# ------------------------------------------------------------------ stavba jaziel

def _tasks(c, order_ids):
    """Live pick tasks of orders with the places of their open allocations."""
    out = {}
    for part in chunks(order_ids):
        p = {}
        for r in c.all(f"""
SELECT t.id AS task_id, t.outbound_order_id AS order_id, t.item_id, le.effective_id AS place_id,
       le.walk_seq, le.effective_code AS place_code, le.zone_id, le.space_id,
       a.qty - a.picked_qty - a.short_qty AS qty, i.weight_kg, i.volume_l, i.fragile
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  JOIN {S}.item i ON i.id = t.item_id
 WHERE t.outbound_order_id IN ({in_list('o', part, p)}) AND t.kind = 'pick' AND t.status IN {_LIVE_SQL}
 ORDER BY t.id, CASE WHEN le.walk_seq IS NULL THEN 1 ELSE 0 END, le.walk_seq, le.effective_code, a.id""", p):
            t = out.get(r.task_id)
            if t is None:
                t = out[r.task_id] = {"task_id": r.task_id, "order_id": r.order_id, "item_id": r.item_id,
                                      "places": [], "zone_id": r.zone_id, "space_id": r.space_id,
                                      "walk_seq": r.walk_seq, "qty": Decimal(0), "weight": Decimal(0),
                                      "volume": Decimal(0), "item_kg": D(r.weight_kg or 0),
                                      "fragile": bool(r.fragile)}
            if r.place_id not in t["places"]:
                t["places"].append(r.place_id)
            t["qty"] += r.qty
            t["weight"] += r.qty * D(r.weight_kg or 0)
            t["volume"] += r.qty * D(r.volume_l or 0)
    return out


def _part_key(c, wh, task, split_by, m):
    """The area a task belongs to when a run is split (a zone or an area of the given level)."""
    if split_by == "zone":
        return ("zone", task["zone_id"])
    level = split_by["space_level"]
    sid = m.at_level(task["space_id"], level) if (m is not None and task["space_id"] in m.spaces) else None
    return ("space", sid)


def _last_parts(c, wh, split_by, codes):
    """Ids of areas / zones from last_parts of the rule (parts that go last)."""
    if not split_by or not codes:
        return set()
    p = {"w": wh}
    table = "zone" if split_by == "zone" else "space"
    return set(c.column(f"SELECT id FROM {S}.{table} WHERE warehouse_id = %(w)s "
                        f"AND code IN ({in_list('k', sorted(codes), p)})", p))


def _limits(c, rule, method):
    p = rule["params"]
    cart = c.one(f"SELECT * FROM {S}.cart_type WHERE code = %(c)s", {"c": p["cart"]}) if p.get("cart") else None
    slots = p.get("slots") or (cart.slots if cart else None)
    lim = {"slots": slots,
           "orders": p.get("max_orders") or (slots if method == "cluster" else None),
           "lines": p.get("max_lines"),
           "volume": D(p["max_volume_l"]) if p.get("max_volume_l") else (D(cart.max_volume_l) if cart and
                                                                         cart.max_volume_l else None),
           "weight": D(p["max_weight_kg"]) if p.get("max_weight_kg") else (D(cart.max_weight_kg) if cart and
                                                                           cart.max_weight_kg else None),
           "seconds": float(D(p["max_minutes"]) * 60) if p.get("max_minutes") else None,
           "cart": cart}
    if method == "cluster" and not lim["orders"]:
        lim["orders"] = 1
    if method == "batch" and not lim["orders"]:
        lim["orders"] = 20
    return lim


def _units(c, wh, orders, facts, rule):
    """Shipments (orders with the same key) when merging at pick and higher, otherwise each order on its own."""
    grouping = rule["params"].get("grouping", "none")
    if GROUPING.index(grouping) > GROUPING.index(setting(c, wh, "pick_grouping")):
        grouping = setting(c, wh, "pick_grouping")          # the warehouse setting was narrowed meanwhile
    if grouping == "none":
        return [[o] for o in orders], grouping
    fields = pickrules.group_fields(c, wh)
    tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
    units = {}
    for o in orders:
        units.setdefault(pickrules.group_key(facts[o], fields, tz), []).append(o)
    return list(units.values()), grouping


def _shipments(c, ctx, wh, units, grouping, facts):
    """Shipments of released orders (docs/behaviour.md 3.5); with none an order has no shipment."""
    if grouping == "none":
        rows = [(None, u, None) for u in units]
    else:
        fields = pickrules.group_fields(c, wh)
        tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
        rows = [(pickrules.group_key(facts[u[0]], fields, tz), u, facts[u[0]].get("carrier")) for u in units]
    shipments.assign(c, ctx, wh, grouping, rows)


def _pack(c, wh, units, tasks_by_order, facts, rule, method, lim):
    """Orders (shipments) into runs by limits. Order: priority, due date, position on the route; with cluster and batch
    the shipment that lengthens a run in progress the least is added to it (estimate route.estimate)."""
    def info(unit):
        ts = [t for o in unit for t in tasks_by_order.get(o, [])]
        places = [pl for t in ts for pl in t["places"]]
        pr = max(facts[o]["priority"] for o in unit)
        due = min((facts[o]["due_at"] for o in unit if facts[o]["due_at"] is not None), default=None)
        ws = min((t["walk_seq"] for t in ts if t["walk_seq"] is not None), default=None)
        return {"orders": unit, "tasks": ts, "places": places, "priority": pr, "due": due,
                "walk": ws, "lines": len(ts), "volume": sum((t["volume"] for t in ts), Decimal(0)),
                "weight": sum((t["weight"] for t in ts), Decimal(0)),
                "slots": 1 if rule["_grouping"] == "parcel" else len(unit)}
    items = [info(u) for u in units]
    items.sort(key=lambda u: (-u["priority"], u["due"] is None, u["due"].timestamp() if u["due"] else 0,
                              u["walk"] is None, u["walk"] or 0, min(u["orders"])))
    if method == "discrete":
        return [[u] for u in items]
    packs, cur = [], None

    def fits(pack, u):
        n = sum(x["slots"] for x in pack) + u["slots"]
        if lim["orders"] and n > lim["orders"]:
            return False
        for k in ("lines", "volume", "weight"):
            if lim[k] is not None and sum(x[k] for x in pack) + u[k] > lim[k]:
                return False
        if lim["seconds"] is not None:
            places = [pl for x in pack for pl in x["places"]] + u["places"]
            if route.estimate(c, wh, places, rule["params"].get("travel_mode")) > lim["seconds"]:
                return False
        return True

    rest = list(items)
    while rest:
        cur = [rest.pop(0)]
        while rest:
            cands = [u for u in rest if fits(cur, u)]
            if not cands:
                break
            if len(cands) > 1 and route.model(c, wh) is not None:
                base = [pl for x in cur for pl in x["places"]]
                top = cands[:20]                        # the most important shipments; of them the one with the smallest detour
                best = min(top, key=lambda u: (route.estimate(c, wh, base + u["places"],
                                                              rule["params"].get("travel_mode")), top.index(u)))
            else:
                best = cands[0]
            cur.append(best)
            rest.remove(best)
        packs.append(cur)
    return packs


def _location_id(c, wh, code):
    if not code:
        return None
    return c.scalar(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                    {"w": wh, "c": code})


def _order_tasks(c, wh, tasks, params, start_id=None):
    """Tasks of a run in route order; returns (tasks, seconds, metres). start_id = the place where the picker stands now."""
    places = [pl for t in tasks for pl in t["places"]]
    classes = {}
    seqc = params.get("sequence") or []
    heavy_kg = D(params.get("heavy_kg", 15))
    for t in tasks:
        k = 1
        if "heavy_first" in seqc and t["item_kg"] >= heavy_kg:
            k = 0
        if "fragile_last" in seqc and t["fragile"]:
            k = 2
        for pl in t["places"]:
            classes[pl] = min(classes.get(pl, k), k)
    start = start_id or _location_id(c, wh, params.get("start") or setting(c, wh, "route_start"))
    end = _location_id(c, wh, params.get("end") or setting(c, wh, "route_end"))
    order, sec, meters = route.sequence(c, wh, places, start=start, end=end,
                                        travel_mode=params.get("travel_mode"),
                                        classes=classes if seqc else None, no_return="no_return" in seqc)
    pos = {pl: i for i, pl in enumerate(order)}
    ordered = sorted(tasks, key=lambda t: (min(pos[pl] for pl in t["places"]), t["task_id"]))
    if sec is None:
        sec = float(len(set(places))) * float(setting(c, wh, "pick_stop_s"))
    return ordered, sec, meters


def resequence_run(c, run_id, from_location_id=None):
    """A new order of the remaining stops of a run from the place where the picker stands (after "Later" and after a replan,
    docs/behaviour.md 3.5). The route is computed again for live tasks without later_at; postponed ones go to the end in the
    order they were postponed. Returns [task_id] in the new order."""
    run = c.one(f"SELECT id, warehouse_id, rule_id, travel_mode FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
    if run is None:
        return []
    rows = c.all(f"SELECT id, outbound_order_id, later_at, stop_seq FROM {S}.task "
                 f"WHERE pick_run_id = %(r)s AND status IN {_LIVE_SQL} ORDER BY id", {"r": run_id})
    live = _tasks(c, sorted({r.outbound_order_id for r in rows})) if rows else {}
    now = [live[r.id] for r in rows if r.later_at is None and r.id in live]
    rest = sorted((r for r in rows if r.later_at is not None or r.id not in live),
                  key=lambda r: (r.later_at is None, r.later_at or 0, r.stop_seq or 0, r.id))
    params = dict(pickrules.rule_by_id(c, run.rule_id)["params"])
    if run.travel_mode:
        params["travel_mode"] = run.travel_mode
    ordered = _order_tasks(c, run.warehouse_id, now, params, start_id=from_location_id)[0] if now else []
    order = [t["task_id"] for t in ordered] + [r.id for r in rest]
    old = {r.id: r.stop_seq for r in rows}
    for i, tid in enumerate(order, 1):
        if old[tid] != i:
            c.execute(f"UPDATE {S}.task SET stop_seq = %(s)s WHERE id = %(t)s", {"s": i, "t": tid})
    return order


def build_runs(c, ctx, wave, orders):
    """Runs for the released orders of a wave (orders and lines locked). Returns [run_id]."""
    wh = wave.warehouse_id
    ids = [o.id for o in orders]
    facts = pickrules.order_facts(c, ids)
    rules = pickrules.active(c, wh)
    now = db_now(c)
    tasks = _tasks(c, ids)
    by_order = {}
    for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
        by_order.setdefault(t["order_id"], []).append(t)
    groups = {}
    for oid in sorted(ids):
        r = pickrules.choose(rules, facts[oid], now)
        groups.setdefault(r["id"], (r, []))[1].append(oid)
    m = route.model(c, wh)
    created = []
    for rid in sorted(groups, key=lambda x: (x is None, x or 0)):
        rule, oids = groups[rid]
        method = rule["method"]
        params = rule["params"]
        units, grouping = _units(c, wh, oids, facts, rule)
        _shipments(c, ctx, wh, units, grouping, facts)
        rule = {**rule, "_grouping": grouping}
        lim = _limits(c, rule, method)
        for pack in _pack(c, wh, units, by_order, facts, rule, method, lim):
            created += _make_runs(c, ctx, wave, rule, method, params, pack, lim, m)
    return created


def _make_runs(c, ctx, wave, rule, method, params, pack, lim, m):
    wh = wave.warehouse_id
    slot_of, slot = {}, 0
    for u in pack:
        if rule["_grouping"] == "parcel":
            slot += 1
            for o in u["orders"]:
                slot_of[o] = slot
        else:
            for o in sorted(u["orders"]):
                slot += 1
                slot_of[o] = slot
    tasks = [t for u in pack for t in u["tasks"]]
    split_by = params.get("split_by")
    parts = {}
    for t in tasks:
        key = _part_key(c, wh, t, split_by, m) if split_by else ("all", None)
        parts.setdefault(key, []).append(t)
    pr = params.get("priority")
    priority = pr if pr is not None else max(u["priority"] for u in pack)
    due = min((u["due"] for u in pack if u["due"] is not None), default=None)
    merge = _location_id(c, wh, params.get("merge_at"))
    sort_at = _location_id(c, wh, params.get("sort_at"))
    ordered_parts = []
    for key, ts in parts.items():
        ts2, sec, meters = _order_tasks(c, wh, ts, params)
        ordered_parts.append((key, ts2, sec, meters))
    last = _last_parts(c, wh, split_by, params.get("last_parts"))
    # order of parts: by the route (first stop), parts without an area at the end; last_parts (e.g. frozen) at the very end
    ordered_parts.sort(key=lambda p: (p[0][1] in last, p[0][1] is None, min((t["walk_seq"] or 0) for t in p[1]),
                                      p[0][1] or 0))
    merge_mode = params.get("split_mode", "pass") == "merge"
    out, prev = [], None
    for no, (key, ts, sec, meters) in enumerate(ordered_parts, 1):
        vals = dict(warehouse_id=wh, wave_id=wave.id, rule_id=rule["id"], method=method,
                    slots=max(slot_of.values()), priority=priority, due_at=due, planned_s=round(sec, 1),
                    planned_m=meters, travel_mode=params.get("travel_mode"),
                    cart_type_code=lim["cart"].code if lim["cart"] else None,
                    sort_location_id=sort_at, merge_location_id=merge)
        if split_by:
            vals["part_no"] = no
            if key[0] == "zone":
                vals["zone_id"] = key[1]
            elif key[0] == "space":
                vals["space_id"] = key[1]
            if prev is not None and (not merge_mode or key[1] in last):
                vals["after_run_id"] = prev       # with merge the last part waits for the others to be handed over (take_next_run)
        rid = new_run(c, ctx, **vals)
        for i, t in enumerate(ts, 1):
            c.execute(f"UPDATE {S}.task SET pick_run_id = %(r)s, stop_seq = %(s)s, slot_no = %(n)s WHERE id = %(t)s",
                      {"r": rid, "s": i, "n": slot_of[t["order_id"]], "t": t["task_id"]})
        out.append(rid)
        prev = rid
    return out


def preview(c, wh, *, template_code=None, rules=None):
    """Preview without writing (docs/behaviour.md 3.5): how the valid or given rules would split the pool into runs —
    number of runs, orders, lines, time and metres of the route (the same order of stops as when building a run).
    template_code limits the pool to the orders of that template. With given rules a comparison with the valid ones is
    added: current (summary of the valid ones) and diff (given − valid)."""
    now = db_now(c)
    cond, p = releasable(c, wh, pool=True, now=now)
    ids = c.column(f"SELECT o.id FROM {S}.outbound_order o WHERE o.warehouse_id = %(w)s AND {cond} "
                   "AND o.wave_id IS NULL ORDER BY o.id", {"w": wh, **p})
    facts = pickrules.order_facts(c, ids) if ids else {}
    m = route.model(c, wh)
    active = pickrules.active(c, wh)
    if rules is None:
        return {"warehouse_id": wh, **_preview_plan(c, wh, active, ids, facts, now, template_code, m)}
    rule_list = [{"id": -i, "seq": i, "name": n, "conditions": cond, "method": meth, "params": prm}
                 for i, (n, cond, meth, prm) in enumerate(pickrules.normalize(c, wh, rules), 1)]
    new = _preview_plan(c, wh, rule_list, ids, facts, now, template_code, m)
    cur = _preview_plan(c, wh, active, ids, facts, now, template_code, m)
    cur = {k: cur[k] for k in ("orders", "total_s", "total_m")} | {"runs": len(cur["runs"])}
    diff = {"runs": len(new["runs"]) - cur["runs"], "s": round(new["total_s"] - cur["total_s"], 1),
            "m": None if new["total_m"] is None or cur["total_m"] is None else round(new["total_m"] - cur["total_m"], 1)}
    return {"warehouse_id": wh, **new, "current": cur, "diff": diff}


def _preview_plan(c, wh, rule_list, ids, facts, now, template_code, m):
    if template_code:
        ids = [o for o in ids if pickrules.choose(rule_list, facts[o], now)["params"].get("wave") == template_code]
    tasks = _tasks(c, ids) if ids else {}
    by_order = {}
    for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
        by_order.setdefault(t["order_id"], []).append(t)
    out = [{k: v for k, v in r.items() if k not in ("priority", "due_at")}
           for r in plan(c, wh, rule_list, ids, facts, now, by_order, m)]
    total_m = None if any(x["estimated_m"] is None for x in out) else round(sum(x["estimated_m"] for x in out), 1)
    return {"orders": len(ids), "runs": out, "total_s": round(sum(x["estimated_s"] for x in out), 1),
            "total_m": total_m if out else (None if m is None else 0.0)}


def plan(c, wh, rule_list, ids, facts, now, by_order, m):
    """Runs without writing (preview, picksim simulation): rules → shipments → runs by limits → parts and route
    order, the same as build_runs. by_order = {order: [tasks in the form of _tasks]}. Returns a list of runs."""
    groups = {}
    for oid in ids:
        r = pickrules.choose(rule_list, facts[oid], now)
        groups.setdefault(r["id"], (r, []))[1].append(oid)
    out = []
    for rid in sorted(groups, key=lambda x: (x is None, x or 0)):
        rule, oids = groups[rid]
        units, grouping = _units(c, wh, oids, facts, rule)
        rr = {**rule, "_grouping": grouping}
        lim = _limits(c, rr, rule["method"])
        split_by = rule["params"].get("split_by")
        for pack in _pack(c, wh, units, by_order, facts, rr, rule["method"], lim):
            ts = [t for u in pack for t in u["tasks"]]
            parts = {}
            for t in ts:
                parts.setdefault(_part_key(c, wh, t, split_by, m) if split_by else None, []).append(t)
            sec = meters = 0.0
            for pts in parts.values():
                _, s, mm = _order_tasks(c, wh, pts, rule["params"])
                sec += s
                meters = None if mm is None or meters is None else meters + mm
            pr = rule["params"].get("priority")
            out.append({"rule": rule["name"], "method": rule["method"], "wave": rule["params"].get("wave"),
                        "orders": sorted(o for u in pack for o in u["orders"]), "lines": len(ts),
                        "parts": len(parts), "estimated_s": round(sec, 1),
                        "estimated_m": None if meters is None else round(meters, 1),
                        "priority": pr if pr is not None else max(u["priority"] for u in pack),
                        "due_at": min((u["due"] for u in pack if u["due"] is not None), default=None)})
    return out


# ------------------------------------------------------------------ vlny

def short_ok(c, wh):
    """Z87 (setting short_release): may an order lacking goods (short) be released shortened? None = no (wait),
    0 = at once, N = the automatic pool takes it N hours after it became short (a manual release at once)."""
    v = setting(c, wh, "short_release")
    return None if v == "wait" else 0 if v == "now" else int(v)


def releasable(c, wh, *, pool, now=None):
    """SQL condition (on outbound_order o) and parameters: orders that may be released. pool=True: the automatic
    pool (continuous, templates) — a short order only after short_release hours."""
    rule = short_ok(c, wh)
    if rule is None:
        return "o.status = 'allocated'", {}
    if rule == 0 or not pool:
        return "o.status IN ('allocated', 'short')", {}
    return (f"(o.status = 'allocated' OR (o.status = 'short' AND NOT EXISTS (SELECT 1 FROM {S}.status_history h "
            "WHERE h.entity = 'outbound_order' AND h.entity_id = o.id AND h.to_status = 'short' "
            "AND h.changed_at > %(short_since)s)))", {"short_since": (now or db_now(c)) - timedelta(hours=rule)})


def _pool(c, wh, template=None, rules=None, now=None):
    """Orders in the pool (allocated, or short by Z87, without a wave) that the rules send to the template (None = without a template)."""
    now = now or db_now(c)
    cond, p = releasable(c, wh, pool=True, now=now)
    ids = c.column(f"SELECT o.id FROM {S}.outbound_order o WHERE o.warehouse_id = %(w)s AND {cond} "
                   "AND o.wave_id IS NULL ORDER BY o.id", {"w": wh, **p})
    if not ids:
        return [], {}
    facts = pickrules.order_facts(c, ids)
    rules = pickrules.active(c, wh) if rules is None else rules
    code = template.code if template is not None else None
    out = [o for o in ids if pickrules.choose(rules, facts[o], now)["params"].get("wave") == code]
    return out, facts


def _new_wave(c, ctx, wh, order_ids, *, template=None, mode="manual", cutoff=None, pool=False):
    """pool=True: the orders were chosen from the pool without a lock — when one of them changed meanwhile (another
    picker took it, it was cancelled), the transaction is repeated with a new pool (M10), not an error."""
    orders = lock_ids(c, "outbound_order", order_ids)
    ok = ("allocated", "short") if short_ok(c, wh) is not None else ("allocated",)     # Z87
    bad = [o.erp_doc_no for o in orders.values() if o.warehouse_id != wh or o.status not in ok
           or o.wave_id is not None]
    if pool and (bad or len(orders) != len(set(order_ids))):
        raise Retry()
    if bad or len(orders) != len(set(order_ids)):
        raise DomainError("bad_state", "Only allocated orders of the warehouse without another wave belong in a wave: "
                          "{docs}" if bad else "Some order does not exist", docs=", ".join(sorted(bad)))
    wid = insert(c, "wave", dict(warehouse_id=wh, template_id=template.id if template is not None else None,
                                 release_mode=mode, created_by=ctx.user_id, cutoff_at=cutoff))
    new_status(c, ctx, "wave", wid, "open")
    for part in chunks(sorted(orders)):
        p = {"w": wid}
        c.execute(f"UPDATE {S}.outbound_order SET wave_id = %(w)s WHERE id IN ({in_list('o', part, p)})", p)
    return wid, orders


def _release(c, ctx, wave_id, orders):
    """Releases an open wave (orders locked by the caller): orders released, runs, wave released.
    Z87: a short order (setting short_release not wait) is released shortened — the missing rest of its lines is written
    as undelivered at once (Z36); an order with nothing allocated is done at once (pick.confirmed, all undelivered)."""
    states = ("allocated", "short") if orders and short_ok(c, next(iter(orders.values())).warehouse_id) is not None \
        else ("allocated",)
    ok = [o for o in sorted(orders.values(), key=lambda o: o.id) if o.status in states]
    for o in orders.values():
        if o.status not in states:
            c.execute(f"UPDATE {S}.outbound_order SET wave_id = NULL WHERE id = %(o)s", {"o": o.id})
    if not ok:
        raise DomainError("empty_wave", "There is no allocated order in the wave")
    lines = []
    for part in chunks([o.id for o in ok]):
        p = {}
        lines += c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id IN ({in_list('o', part, p)})", p)
    lock_ids(c, "outbound_line", lines)
    w = lock(c, "wave", wave_id, Msg("Wave"))
    if w.status != "open":
        raise DomainError("bad_state", "Wave {no} is {status}", no=w.wave_no, status=w.status)
    for o in ok:
        set_status(c, ctx, "outbound_order", o.id, o.status, "released")
    shortened, done = _shorten(c, ctx, [o for o in ok if o.status == "short"])
    created = build_runs(c, ctx, w, [o for o in ok if o.id not in done]) if len(done) < len(ok) else []
    for o in ok:
        if o.id in done:
            _order_done(c, ctx, o.id)
    set_status(c, ctx, "wave", w.id, "open", "released", extra={"released_at": DBNOW, "released_by": ctx.user_id})
    from .printing import on_release
    labels = on_release(c, ctx, [o for o in ok if o.id not in done])            # Z88: parcel labels at release
    return {"wave_id": w.id, "wave_no": w.wave_no, "status": "released", "orders": [o.id for o in ok],
            "skipped": sorted(o.id for o in orders.values() if o.status not in states), "runs": created,
            "shortened": shortened, "labels": labels}


def _shorten(c, ctx, orders):
    """Z87: released short orders — the uncovered rest of every line is undelivered (outbound._settle_line, Z36).
    Returns ({order_id: [{erp_line_id, erp_item_code, short}]}, {order_id with nothing left to pick})."""
    from .outbound import _settle_line
    shortened, done = {}, set()
    for o in orders:
        rel = Row({**o, "status": "released"})
        for ln in c.all(f"SELECT id, erp_line_id, erp_item_code, qty_short FROM {S}.outbound_line "
                        "WHERE order_id = %(o)s AND status IN ('open', 'short', 'allocated') ORDER BY line_no", {"o": o.id}):
            _settle_line(c, ctx, rel, ln.id)
            now = c.scalar(f"SELECT qty_short FROM {S}.outbound_line WHERE id = %(id)s", {"id": ln.id})
            if now > ln.qty_short:
                shortened.setdefault(o.id, []).append({"erp_line_id": ln.erp_line_id,
                                                       "erp_item_code": ln.erp_item_code, "short": now - ln.qty_short})
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_line WHERE order_id = %(o)s AND qty_allocated > 0",
                        {"o": o.id}):
            done.add(o.id)
    return shortened, done


def _order_done(c, ctx, order_id):
    """Z87: a released order with nothing allocated is done at once (pick.confirmed with every line undelivered)."""
    from .outbound import _order_progress
    _order_progress(c, ctx, c.one(f"SELECT * FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id}))


def release_orders(c, ctx, wh, order_ids, *, template=None, mode="manual", cutoff=None, pool=False):
    wid, orders = _new_wave(c, ctx, wh, order_ids, template=template, mode=mode, cutoff=cutoff, pool=pool)
    return _release(c, ctx, wid, orders)


def _template(c, wh, code):
    t = c.one(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s AND code = %(c)s", {"w": wh, "c": code})
    if t is None:
        raise DomainError("not_found", "Wave template {code} does not exist", code=code)
    return t


def create_wave(c, ctx, *, warehouse_id, order_ids=None, template_code=None, release=False):
    """A wave from the chosen orders, or from all orders of the pool that the rules send to the template.
    release=True releases it at once."""
    tpl = _template(c, warehouse_id, template_code) if template_code else None
    from_pool = order_ids is None
    if from_pool:
        if tpl is None:
            raise DomainError("bad_wave", "Give orders or a wave template")
        order_ids, _ = _pool(c, warehouse_id, tpl)
    if not order_ids:
        raise DomainError("empty_wave", "No order for the wave")
    wid, orders = _new_wave(c, ctx, warehouse_id, order_ids, template=tpl, mode="manual", pool=from_pool)
    if release:
        return _release(c, ctx, wid, orders)
    return {"wave_id": wid, "status": "open", "orders": sorted(orders)}


def _wave_orders(c, wave_id):
    one(c, f"SELECT id FROM {S}.wave WHERE id = %(w)s", {"w": wave_id}, Msg("Wave {id}", id=wave_id))
    return lock_ids(c, "outbound_order", c.column(f"SELECT id FROM {S}.outbound_order WHERE wave_id = %(w)s",
                                                  {"w": wave_id}))


def release_wave(c, ctx, *, wave_id):
    """Releases an open wave: allocated orders go to work, the others drop out of the wave (skipped)."""
    return _release(c, ctx, wave_id, _wave_orders(c, wave_id))


def unrelease_wave(c, ctx, *, wave_id):
    """Returns a released wave while nobody has picked anything from it: runs are cancelled, orders are allocated again."""
    orders = _wave_orders(c, wave_id)
    lines = []
    for part in chunks(sorted(orders)):
        p = {}
        lines += c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id IN ({in_list('o', part, p)})", p)
    lock_ids(c, "outbound_line", lines)
    w = lock(c, "wave", wave_id, Msg("Wave"))
    if w.status != "released":
        raise DomainError("bad_state", "Only a released wave can be returned (it is {status})", status=w.status)
    p = {"w": wave_id}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s AND status NOT IN ('open', 'cancelled')", p) \
            or any(o.status != "released" for o in orders.values()):
        raise DomainError("wave_started", "Picking from the wave has started — it cannot be returned")
    run_ids = c.column(f"SELECT id FROM {S}.pick_run WHERE wave_id = %(w)s AND status = 'open' ORDER BY id", p)
    c.execute(f"UPDATE {S}.task SET pick_run_id = NULL, stop_seq = NULL, slot_no = NULL "
              f"WHERE pick_run_id IN (SELECT id FROM {S}.pick_run WHERE wave_id = %(w)s)", p)
    for rid in run_ids:
        set_status(c, ctx, "pick_run", rid, "open", "cancelled", "wave returned", extra={"done_at": DBNOW})
    for o in sorted(orders.values(), key=lambda o: o.id):
        set_status(c, ctx, "outbound_order", o.id, "released", "allocated", extra={"shipment_id": None})
    for sid in sorted({o.shipment_id for o in orders.values() if o.shipment_id is not None}):
        shipments.settle(c, ctx, sid)       # M23: a returned order no longer holds the shipment (ship_shipment of the others)
    set_status(c, ctx, "wave", wave_id, "released", "open", extra={"released_at": None, "released_by": None})
    return {"wave_id": wave_id, "status": "open", "runs_cancelled": len(run_ids)}


def cancel_wave(c, ctx, *, wave_id, reason):
    """Cancels an open (unreleased) wave; the orders return to the pool."""
    orders = _wave_orders(c, wave_id)
    w = lock(c, "wave", wave_id, Msg("Wave"))
    if w.status != "open":
        raise DomainError("bad_state", "Only an open wave can be cancelled (it is {status}) — return a released one first",
                          status=w.status)
    for part in chunks(sorted(orders)):
        p = {}
        c.execute(f"UPDATE {S}.outbound_order SET wave_id = NULL WHERE id IN ({in_list('o', part, p)})", p)
    set_status(c, ctx, "wave", wave_id, "open", "cancelled", reason)
    return {"wave_id": wave_id, "status": "cancelled"}


# ------------------------------------------------------------------ scheduler (times, count, departures, abandoned runs)

def _local(c, wh, now):
    tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
    return now.astimezone(tz), tz


def _slot_times(day, times, tz):
    out = []
    for t in times:
        hh, mm = int(t[:2]), int(t[3:])
        out.append(datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz))
    return out


def _departures(c, wh, carrier, local_now, tz, lead_override=None):
    """Departures of a carrier today and tomorrow: [(release time, departure time)]."""
    out = []
    rows = c.all(f"SELECT days, depart_time, lead_min FROM {S}.carrier_departure WHERE warehouse_id = %(w)s "
                 "AND carrier_code = %(c)s ORDER BY depart_time", {"w": wh, "c": carrier})
    for delta in (0, 1):
        day = (local_now + timedelta(days=delta)).date()
        for r in rows:
            if r.days and str(day.isoweekday()) not in r.days:
                continue
            dep = _slot_times(day, [r.depart_time], tz)[0]
            lead = lead_override if lead_override is not None else r.lead_min
            out.append((dep - timedelta(minutes=lead), dep))
    return out


def _carrier_due(c, wh, t, rules, now, local, tz):
    """A template by departure (docs/behaviour.md 3.5): the dispatch time from the document (due_at) wins — the order goes to
    work a reserve (lead_min of the template, otherwise 60 min) before it; orders without a time go with the nearest departure
    from the carrier's plan (carrier_departure), each departure once. Returns [(wave time, orders)]."""
    pool, facts = _pool(c, wh, t, rules, now)
    pool = [o for o in pool if facts[o]["carrier"] == t.carrier_code]
    lead = timedelta(minutes=t.lead_min if t.lead_min is not None else 60)
    by_due, planned = {}, []
    for o in pool:
        due = facts[o]["due_at"]
        if due is None:
            planned.append(o)
        elif due - lead <= now:
            by_due.setdefault(due, []).append(o)
    out = sorted(by_due.items())
    slot = [(rel, dep) for rel, dep in _departures(c, wh, t.carrier_code, local, tz, t.lead_min)
            if rel <= local < dep]
    if slot and (t.last_fired_at is None or t.last_fired_at < slot[0][0]):
        update(c, "wave_template", t.id, {"last_fired_at": slot[0][0]})
        if planned:
            out.append((slot[0][1], planned))
    return out


REPLAN_SWEEP_MIN = 2         # the scheduler takes a replan request that nobody processed within 2 min (M1)


def refill_ready_items(c, wh):
    """U1: items that unreleased short orders lack and that have allocatable stock (without a lock)."""
    from .outbound import _candidates
    items = c.column(f"SELECT DISTINCT l.item_id FROM {S}.outbound_line l JOIN {S}.outbound_order o "
                     f"ON o.id = l.order_id WHERE o.warehouse_id = %(w)s AND o.status = 'short' "
                     f"AND l.status IN ('open', 'short') ORDER BY l.item_id", {"w": wh})
    ready = set()
    for k in range(0, len(items), 1000):              # SQL Server: at most 2,100 parameters in a statement
        ready |= set(_candidates(c, wh, items[k:k + 1000]))
    return sorted(ready)


def wave_tick(db, ctx, *, warehouse_id, now=None):
    """The scheduler (stowmesh/scheduler.py calls it every minute in the API process), in this order: abandoned runs back
    to the pool, unprocessed replan requests, re-allocation, release of template waves at times, at a count
    and by carriers' departures, parts of open receipts to the ERP (receipt_part_min). Each part is its own transaction — an error of one does not stop the others and is in
    the result (errors).
    U1: short orders for whose items there is allocatable stock are re-allocated (re-allocation after a step may have been
    lost by a crash between transactions, or stock was released by the cancellation of another order).
    now = the time for a test (otherwise the database time)."""
    from .domain import refill_items, run
    wh = warehouse_id
    side = Ctx(user_id=ctx.user_id)
    out = {"abandoned": [], "released": [], "replans": [], "refilled": [], "receipt_parts": [], "errors": []}

    def part(name, **kw):
        try:
            return run(db, side, name, **kw)
        except Exception as e:  # noqa: BLE001 — U4: even a database or code error stops only this part
            if not isinstance(e, DomainError):
                log.exception("scheduler: warehouse %s, %s %s", wh, name, kw)
            out["errors"].append({"step": name, "id": kw.get("template_id") or kw.get("request_id") or kw.get("order_id"),
                                  "code": getattr(e, "code", "internal"), "message": str(e)})
            return None

    res = part("tick_abandoned", warehouse_id=wh, now=now)
    if res:
        out["abandoned"] = res["abandoned"]
        if "stale" in res:
            out["stale"] = res["stale"]
    with db.connect() as c:
        templates = c.column(f"SELECT id FROM {S}.wave_template WHERE warehouse_id = %(w)s AND is_active = %(a)s "
                             "AND release_mode IN ('scheduled', 'count', 'carrier') ORDER BY id", {"w": wh, "a": True})
        since = {"postgresql": "now() - make_interval(mins => %(m)s)",
                 "mariadb": "NOW(6) - INTERVAL %(m)s MINUTE"}.get(c.dialect, "DATEADD(minute, -%(m)s, SYSDATETIMEOFFSET())")
        replans = c.column(f"SELECT id FROM {S}.replan_request WHERE warehouse_id = %(w)s AND status = 'open' "
                           f"AND created_at < {since} ORDER BY id", {"w": wh, "m": REPLAN_SWEEP_MIN})
    # Y4: replanning first — a released order lacking an allocation goes before re-allocating
    # unreleased orders (otherwise free goods would go to an order with a lower priority and the released one would end short)
    for rid in replans:
        if part("process_replan", request_id=rid) is not None:
            out["replans"].append(rid)
    try:                                  # Y3: re-allocation is just a part too — an error does not stop the templates
        with db.connect() as c:
            ready = refill_ready_items(c, wh)
        out["refilled"] = refill_items(db, side, wh, ready, out["errors"])
    except Exception as e:  # noqa: BLE001
        log.exception("scheduler: warehouse %s, re-allocation", wh)
        out["errors"].append({"step": "refill", "id": wh, "code": getattr(e, "code", "internal"), "message": str(e)})
    from .receipt import due_parts
    with db.connect() as c:
        receipts = due_parts(c, wh, now or db_now(c))
    for oid in receipts:                  # Z35: the received goods can be allocated once the ERP confirms their part
        res = part("close_receipt_part", order_id=oid)
        if res and res["part_id"]:
            out["receipt_parts"].append(res["part_id"])
    for tid in templates:
        res = part("tick_template", warehouse_id=wh, template_id=tid, now=now)
        if res:
            out["released"] += res["released"]
    return out


wave_tick.outer = True       # run() calls it without its own transaction


def tick_abandoned(c, ctx, *, warehouse_id, now=None):
    """Abandoned runs back to the pool. Not a run with a handed-over cart (M9): its rest waits for the merge,
    another picker would not finish it."""
    wh = warehouse_id
    now = now or db_now(c)
    out = {"abandoned": []}
    if setting(c, wh, "pick_assign") == "push":     # the supervisor assigned it by name, he hands it over (assign_run)
        out["stale"] = []
    limit = now - timedelta(minutes=int(setting(c, wh, "pick_abandon_min")))
    for r in c.all(f"SELECT id, status FROM {S}.pick_run WHERE warehouse_id = %(w)s "
                   "AND status IN ('assigned', 'in_progress') AND cart_dropped_at IS NULL "
                   "AND COALESCE(last_seen_at, created_at) < %(t)s ORDER BY id", {"w": wh, "t": limit}):
        run = lock(c, "pick_run", r.id, Msg("Run"))
        seen = run.last_seen_at or run.created_at
        if run.status not in ("assigned", "in_progress") or run.cart_dropped_at is not None or seen >= limit:   # U12
            continue
        if "stale" in out:
            out["stale"].append(run.id)
        else:
            set_status(c, ctx, "pick_run", run.id, run.status, "open", extra={"assigned_to": None},
                       sub_id=run.assigned_to)          # outbound.cart_run gives it back to this picker
            out["abandoned"].append(run.id)
    return out


def tick_template(c, ctx, *, warehouse_id, template_id, now=None):
    """One scheduler template: release of a wave at a time, at a count or by the carrier's departure."""
    wh = warehouse_id
    now = now or db_now(c)
    out = {"released": []}
    t = lock(c, "wave_template", template_id, Msg("Wave template"))
    if not t.is_active or t.warehouse_id != wh or t.release_mode not in ("scheduled", "count", "carrier"):
        return out
    local, tz = _local(c, wh, now)
    if t.days and str(local.isoweekday()) not in t.days:
        return out
    rules = pickrules.active(c, wh, now)
    fire, cutoff = None, None
    if t.release_mode == "scheduled":
        slots = [s for s in _slot_times(local.date(), t.times.split(","), tz) if s <= local]
        if slots and (t.last_fired_at is None or t.last_fired_at < slots[-1]):
            fire = slots[-1]
    elif t.release_mode == "carrier":
        for cut, ids in _carrier_due(c, wh, t, rules, now, local, tz):
            res = release_orders(c, ctx, wh, ids, template=t, mode="carrier", cutoff=cut, pool=True)
            if res:
                out["released"].append({"template": t.code, "wave_id": res["wave_id"],
                                        "orders": len(res["orders"]), "runs": len(res["runs"])})
        return out
    pool, facts = _pool(c, wh, t, rules, now)
    if t.release_mode == "count" and pool:
        oldest = min(facts[o]["created_at"] for o in pool)
        if (t.min_orders and len(pool) >= t.min_orders) or \
                (t.max_wait_min and oldest <= now - timedelta(minutes=t.max_wait_min)):
            fire = now
    if fire is None:
        return out
    update(c, "wave_template", t.id, {"last_fired_at": fire})
    if pool:
        res = release_orders(c, ctx, wh, pool, template=t, mode=t.release_mode, cutoff=cutoff, pool=True)
        if res:
            out["released"].append({"template": t.code, "wave_id": res["wave_id"], "orders": len(res["orders"]),
                                    "runs": len(res["runs"])})
    return out


# ------------------------------------------------------------------ pridelenie jaziel

def _scope(c, user_id, wh):
    rows = c.all(f"SELECT zone_id, space_id FROM {S}.work_scope WHERE user_id = %(u)s AND warehouse_id = %(w)s",
                 {"u": user_id, "w": wh})
    return {r.zone_id for r in rows if r.zone_id is not None}, {r.space_id for r in rows if r.space_id is not None}


def _run_allowed(c, run, zones, spaces, travel_mode, m):
    if travel_mode and run.travel_mode and travel_mode not in [x.strip() for x in run.travel_mode.split(",")]:
        return False
    if not zones and not spaces:
        return True
    places = c.all(f"""
SELECT DISTINCT le.zone_id, le.space_id
  FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE t.pick_run_id = %(r)s""", {"r": run.id})
    for pl in places:
        ok = pl.zone_id in zones
        if not ok and spaces and m is not None and pl.space_id in m.spaces:
            ok = bool(set(m.ancestors(pl.space_id)) & spaces)
        if not ok:
            return False
    return True


def _claim(c, ctx, run_id, user_id):
    """open -> assigned for a user; False if somebody else took it meanwhile."""
    n = c.execute(f"UPDATE {S}.pick_run SET status = 'assigned', assigned_to = %(u)s, last_seen_at = {NOW[c.dialect]} "
                  "WHERE id = %(r)s AND status = 'open'", {"u": user_id, "r": run_id})
    if n != 1:
        return False
    _history(c, ctx, "pick_run", run_id, "open", "assigned")
    _hand_over(c, run_id, user_id)              # a run back in the pool after its picker left it
    return True


def _holds(c, order_id, user_id, run_id):
    """The picker has another live run with tasks of the order — the order stays theirs."""
    return c.scalar(f"""
SELECT COUNT(*) FROM {S}.task t JOIN {S}.pick_run r ON r.id = t.pick_run_id
 WHERE t.outbound_order_id = %(o)s AND t.status IN {_LIVE_SQL} AND r.id <> %(r)s AND r.assigned_to = %(u)s
   AND r.status IN ('assigned', 'in_progress')""", {"o": order_id, "u": user_id, "r": run_id})


def _hand_over(c, run_id, user_id):
    """A run started by another picker goes to user_id (assign_run, or taken from the pool): the orders started in it and
    their parts in the areas of the run go with it (the parcels of a part follow it), otherwise the scanner of the new picker
    would not list them — the list goes by the picker of the order or part."""
    areas = {}
    for r in c.all(f"""
SELECT DISTINCT o.id, o.picker_id, z.pick_area FROM {S}.task t
  JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status <> 'cancelled'
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  LEFT JOIN {S}.zone z ON z.id = COALESCE(l.zone_id, pl.zone_id)
 WHERE t.pick_run_id = %(r)s AND t.status IN {_LIVE_SQL} AND o.status = 'picking'""", {"r": run_id}):
        areas.setdefault((r.id, r.picker_id), set()).add(r.pick_area)
    for (oid, picker), run_areas in areas.items():
        if picker not in (None, user_id) and not _holds(c, oid, picker, run_id):
            update(c, "outbound_order", oid, {"picker_id": user_id})
        for p in c.all(f"SELECT id, pick_area, picker_id FROM {S}.order_part WHERE outbound_order_id = %(o)s "
                       "ORDER BY id", {"o": oid}):
            if (p.pick_area in run_areas and p.picker_id != user_id and not _holds(c, oid, p.picker_id, run_id)
                    and part_of(c, oid, p.pick_area, user_id) is None):
                update(c, "order_part", p.id, {"picker_id": user_id})
    c.execute(f"UPDATE {S}.task SET assigned_to = %(u)s WHERE pick_run_id = %(r)s AND status = 'in_progress'",
              {"u": user_id, "r": run_id})


def _view(c, run_id):
    r = c.one(f"SELECT id, wave_id, method, status, slots, part_no, zone_id, space_id, planned_s, planned_m "
              f"FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
    left = c.scalar(f"SELECT COUNT(*) FROM {S}.task WHERE pick_run_id = %(r)s AND status IN {_LIVE_SQL}",
                    {"r": run_id})
    return {"run_id": r.id, "wave_id": r.wave_id, "method": r.method, "status": r.status, "slots": r.slots,
            "part_no": r.part_no, "tasks_left": left, "planned_s": r.planned_s, "planned_m": r.planned_m}


def _continuous(c, ctx, wh, user_id, travel_mode):
    """Continuous release: builds one run from the orders of the pool without a template (or with a continuous template)."""
    conts = c.all(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s AND release_mode = 'continuous' "
                  "AND is_active = %(a)s ORDER BY id", {"w": wh, "a": True})
    pools = []
    if setting(c, wh, "pick_release") == "continuous":
        pools.append((None, _pool(c, wh)))
    for t in conts:
        pools.append((t, _pool(c, wh, t)))
    now = db_now(c)
    rules = pickrules.active(c, wh)
    for tpl, (pool, facts) in pools:
        if not pool:
            continue
        # one run: the rule of the most important order, orders of the same rule up to the limits of the run
        pool.sort(key=lambda o: (-facts[o]["priority"], facts[o]["due_at"] is None,
                                 facts[o]["due_at"] or now, o))
        rule = pickrules.choose(rules, facts[pool[0]], now)
        same = [o for o in pool if pickrules.choose(rules, facts[o], now)["id"] == rule["id"]]
        units, grouping = _units(c, wh, same, facts, rule)
        rr = {**rule, "_grouping": grouping}
        lim = _limits(c, rr, rule["method"])
        tasks = _tasks(c, same)
        by_order = {}
        for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
            by_order.setdefault(t["order_id"], []).append(t)
        packs = _pack(c, wh, units, by_order, facts, rr, rule["method"], lim)
        chosen = sorted(o for u in packs[0] for o in u["orders"])
        res = release_orders(c, ctx, wh, chosen, template=tpl, mode="continuous", pool=True)
        return res["runs"]
    return []


def _my_warehouse(c, user_id):
    """The warehouse of a scanner that did not send it: the only warehouse of the scope of work, otherwise the only warehouse
    the person works in. A scope left over from a warehouse they no longer work in does not count."""
    mine = c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": user_id}) \
        or c.column(f"SELECT id FROM {S}.warehouse", {})
    whs = [w for w in c.column(f"SELECT DISTINCT warehouse_id FROM {S}.work_scope WHERE user_id = %(u)s", {"u": user_id})
           if w in mine]
    if len(whs) != 1:
        whs = mine
    if len(whs) != 1:
        raise DomainError("warehouse_required", "Give the warehouse (warehouse_id) or set the picker's scope of work")
    return whs[0]


def take_next_run(c, ctx, *, warehouse_id=None, travel_mode=None):
    """"Next work" (pull): my run in progress, otherwise the most important free run I may take (zones/areas,
    travel mode, previous part done). With continuous release the run is built from the pool.
    Without a warehouse the picker's warehouse is taken (_my_warehouse)."""
    wh = warehouse_id if warehouse_id is not None else _my_warehouse(c, ctx.user_id)
    mine = c.all(f"SELECT id FROM {S}.pick_run WHERE warehouse_id = %(w)s AND assigned_to = %(u)s "
                 "AND status IN ('assigned', 'in_progress') AND cart_dropped_at IS NULL "
                 "ORDER BY CASE WHEN status = 'in_progress' THEN 0 "
                 "ELSE 1 END, id", {"w": wh, "u": ctx.user_id})
    if mine:
        return {**_view(c, mine[0].id), "taken": False}
    if setting(c, wh, "pick_assign") == "push":
        return {"run_id": None, "reason": "push"}
    zones, spaces = _scope(c, ctx.user_id, wh)
    m = route.model(c, wh)
    for attempt in range(2):
        cands = c.all(f"""
SELECT r.* FROM {S}.pick_run r
  JOIN {S}.wave w ON w.id = r.wave_id
  LEFT JOIN {S}.pick_run pr ON pr.id = r.after_run_id
 WHERE r.warehouse_id = %(w)s AND r.status = 'open' AND r.cart_dropped_at IS NULL
   AND (pr.id IS NULL OR pr.status IN ('done', 'cancelled')
        OR (r.merge_location_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM {S}.task t
              JOIN {S}.task t2 ON t2.outbound_order_id = t.outbound_order_id AND t2.pick_run_id <> t.pick_run_id
              JOIN {S}.pick_run p2 ON p2.id = t2.pick_run_id
             WHERE t.pick_run_id = r.id AND p2.part_no < r.part_no AND p2.status IN {_LIVE_SQL}
               AND p2.cart_dropped_at IS NULL)))
 ORDER BY r.priority DESC, CASE WHEN r.due_at IS NULL THEN 1 ELSE 0 END, r.due_at, w.released_at, r.id""",
                      {"w": wh})
        for r in cands[:200]:
            if _run_allowed(c, r, zones, spaces, travel_mode, m) and _claim(c, ctx, r.id, ctx.user_id):
                return {**_view(c, r.id), "taken": True}
        if attempt == 0 and not _continuous(c, ctx, wh, ctx.user_id, travel_mode):
            break
    return {"run_id": None, "reason": "empty"}


def assign_run(c, ctx, *, run_id, user_id):
    """The supervisor assigns a run by name (push); a run in progress is taken over by another picker."""
    r = lock(c, "pick_run", run_id, Msg("Run"))
    if r.status not in LIVE:
        raise DomainError("bad_state", "Run {id} is {status}", id=run_id, status=r.status)
    if r.cart_dropped_at is not None:           # M9: the rest waits for the merge, a new picker would not finish it
        raise DomainError("bad_state", "Run {id} already handed over its cart — it waits for the merge", id=run_id)
    one(c, f"SELECT id FROM {S}.app_user WHERE id = %(u)s AND is_active = %(a)s", {"u": user_id, "a": True},
        Msg("User {id}", id=user_id))
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role IN ('picker', 'supervisor')",
                    {"u": user_id}):            # a run goes to somebody who picks
        raise DomainError("not_picker", "User {id} does not pick (role picker or supervisor)", id=user_id)
    works_in(c, user_id, r.warehouse_id)
    if r.status == "open":
        set_status(c, ctx, "pick_run", r.id, "open", "assigned", extra={"assigned_to": user_id,
                                                                         "last_seen_at": DBNOW})
    else:
        update(c, "pick_run", r.id, {"assigned_to": user_id, "last_seen_at": DBNOW})
    _hand_over(c, r.id, user_id)        # also an open run someone started and let go (leave, unassign, abandon)
    return {"run_id": r.id, "assigned_to": user_id}


def unassign_run(c, ctx, *, run_id):
    """The supervisor takes a run from its picker (review v19 #287, web Runs): it returns to the pool, done tasks stay
    done; with pull anybody takes it, with push the supervisor gives it to someone (assign_run)."""
    r = lock(c, "pick_run", run_id, Msg("Run"))
    if r.status not in ("assigned", "in_progress"):
        raise DomainError("bad_state", "Run {id} is {status}", id=run_id, status=r.status)
    if r.cart_dropped_at is not None:           # M9
        raise DomainError("bad_state", "Run {id} already handed over its cart — it waits for the merge", id=run_id)
    set_status(c, ctx, "pick_run", r.id, r.status, "open", extra={"assigned_to": None})
    return {"run_id": r.id, "status": "open"}


def leave_run(c, ctx, *, run_id):
    """The picker lets a run go (done tasks stay done), it returns to the pool."""
    r = lock(c, "pick_run", run_id, Msg("Run"))
    if r.status not in ("assigned", "in_progress") or r.assigned_to != ctx.user_id:
        raise DomainError("bad_state", "Run {id} is not your run in progress", id=run_id)
    if r.cart_dropped_at is not None:           # M9
        raise DomainError("bad_state", "Run {id} already handed over its cart — it waits for the merge", id=run_id)
    set_status(c, ctx, "pick_run", r.id, r.status, "open", extra={"assigned_to": None})
    return {"run_id": r.id, "status": "open"}


def start_run(c, ctx, *, run_id, cart_code=None):
    """Start of a run: the picker scans the cart (a location of kind cart). When collecting onto a cart (batch, merge) the cart
    is required; a cart with a type must match the type of the run."""
    r = lock(c, "pick_run", run_id, Msg("Run"))
    if r.status not in ("assigned", "in_progress") or r.assigned_to != ctx.user_id:
        raise DomainError("bad_state", "Run {id} is not yours", id=run_id)
    vals = {"last_seen_at": DBNOW}
    if cart_code:
        cart = c.one(f"SELECT id, kind, cart_type_code FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                     {"w": r.warehouse_id, "c": str(cart_code).strip().upper()})
        if cart is None or cart.kind != "cart":
            raise DomainError("bad_cart", "{code} is not a cart", code=cart_code)
        if r.cart_type_code and cart.cart_type_code and cart.cart_type_code != r.cart_type_code:
            raise DomainError("bad_cart", "The run needs a cart of type {type}", type=r.cart_type_code)
        lock(c, "location", cart.id, Msg("Cart"))      # two runs at once for the same cart: the second waits and sees the first
        busy = c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE cart_location_id = %(l)s AND id <> %(r)s "
                        f"AND status IN {_LIVE_SQL}", {"l": cart.id, "r": r.id})
        if busy:
            raise DomainError("cart_busy", "Cart {code} has another run in progress", code=cart_code)
        if r.cart_location_id is not None and r.cart_location_id != cart.id:
            loaded = c.scalar(f"""
SELECT COUNT(*) FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE t.pick_run_id = %(r)s AND le.effective_id = %(cart)s""", {"r": r.id, "cart": r.cart_location_id})
            if loaded:
                raise DomainError("cart_has_goods", "The run has goods on its cart — continue with it",
                                  data={"cart_location_id": r.cart_location_id})
        if cart.id != r.cart_location_id:
            left = c.all(f"SELECT s.item_id, SUM(s.qty) AS qty FROM {S}.stock s "
                         f"JOIN {S}.location_effective le ON le.id = s.location_id "
                         "WHERE le.effective_id = %(l)s AND s.qty > 0 GROUP BY s.item_id ORDER BY s.item_id",
                         {"l": cart.id})
            if left:
                raise DomainError("cart_not_empty", "There are goods on cart {code} — return them to the shelf", code=cart_code,
                                  data={"items": [{"item_id": x.item_id, "qty": str(x.qty)} for x in left]})
        vals["cart_location_id"] = cart.id
    elif r.method == "batch" or r.merge_location_id is not None:
        raise DomainError("cart_required", "Collecting onto a cart: scan the cart")
    update(c, "pick_run", r.id, vals)
    return _view(c, r.id)
