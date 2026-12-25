"""Suggested places for a move (Z91, Z92): where goods from the ramp, a cart or a place should go.

A cart is an ordinary location of a move (Z92): goods go onto it and off it by the move (putaway / tag_move) like
between any two places; only the cart of a live picking run takes goods by collection alone. The place of an item is
chosen only when it is read (places change meanwhile): where the item already lies — the place nearest to the source
first (the same building, then the way; review v19 M1), then the most of it, a tie by the route; a place the worker
marked full for the item (mark_full) is skipped until goods of the item leave it. When all its places are full, an
empty place in the building of the source first, then in the buildings of its places (review v19 #2 A7); among them the
way of the space model from the source decides among the empty places around the item's places (B1 variant 2), without
a model the location code (the longest common prefix — warehouse, block, aisle,
section are the code's own prefix in most warehouses; a tie by the route), each empty place to one item. Putaway zones
(B1 variant 3): the first active putaway rule fitting an item without a free place of its own (category, ABC class,
volume, weight) gives it an empty place of the rule's zone — a new item the one nearest to the ramp; a zone without a free
place or no rule = as without zones (an item lying nowhere: setting putaway_new_item). Capacity of a place (B1
variant 4, Z100): a place with max_qty / max_volume_l / max_weight_kg is not suggested when the goods of the item on the source
do not fit to what lies there (the sum of the quantities, the volume and the weight by the item master data); a limit
the place or the item has no data for does not limit. A suggestion
says its building when the warehouse has more ("H1 · A-12-03"). Reading a list writes nothing
(review v19 V5); when the worker takes a row, hold() keeps its empty place for the item a while (putaway_reserve,
review v19 M3), so another worker does not get it for another item.
An item lying nowhere has no suggestion and the worker scans a place (also a place with other items: mixed places are
common). The rows of a source are in the walk order of their suggested places (walk_seq, then the code — review v19
M2: the list is read at every opening, a tour through 200 places would cost a second).
"""
import bisect
import threading
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from . import route as route_mod
from .core import S, DomainError, effective, in_list, insert, one, receipt_location_id, require_role, setting, Msg
from .db import DatabaseError, is_retryable
from .pickrules import db_now
from .route import INF

COMMANDS = ("mark_full", "clear_full", "save_putaway_rule", "delete_putaway_rule")

ALTERNATIVES = 3            # other places where the item lies, shown with the suggestion
RULE_RANGES = (("min_volume_l", "max_volume_l", "volume_l"), ("min_weight_kg", "max_weight_kg", "weight_kg"))
MEASURE_MAX = Decimal("9999999.999")                         # NUMERIC(10, 3)


def mark_full(c, ctx, *, location_id, item_id):
    """The place takes no more of the item — not suggested until goods of the item leave it."""
    loc = one(c, f"SELECT id, warehouse_id FROM {S}.location WHERE id = %(l)s", {"l": location_id}, Msg("Location"))
    eff = effective(c, loc.id)
    here = c.scalar(f"""
SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE le.effective_id = %(l)s AND s.item_id = %(i)s""", {"l": eff.effective_id, "i": item_id})
    c.execute(f"DELETE FROM {S}.putaway_full WHERE location_id = %(l)s AND item_id = %(i)s",
              {"l": eff.effective_id, "i": item_id})
    insert(c, "putaway_full", dict(location_id=eff.effective_id, item_id=item_id, warehouse_id=loc.warehouse_id,
                                   qty_at_mark=here, marked_by=ctx.user_id), returning=False)
    return {"location_id": eff.effective_id, "item_id": item_id, "qty_at_mark": here}


def clear_full(c, ctx, *, location_id, item_id):
    """B3.7: the office takes back a mark "full for the item" (a wrong one, or the place was tidied): the place is
    suggested for the item again."""
    require_role(c, ctx, "office", "supervisor")
    eff = effective(c, location_id)
    if not c.execute(f"DELETE FROM {S}.putaway_full WHERE location_id = %(l)s AND item_id = %(i)s",
                     {"l": eff.effective_id, "i": item_id}):
        raise DomainError("not_found", "The place is not marked full for the item")
    return {"location_id": eff.effective_id, "item_id": item_id, "cleared": True}


def full_marks(c, wh, limit):
    """B3.7: the marks "full for the item" still in force (the goods of the item have not left the place since), the
    newest first — with the place, the item, who marked it and how much lies there now."""
    rows = c.all(f"""
SELECT f.location_id, l.code AS location_code, f.item_id, i.sku, i.name AS item_name, i.uom, f.qty_at_mark,
       f.marked_at, u.display_name AS marked_name,
       (SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.location_effective le ON le.id = s.location_id
         WHERE le.effective_id = f.location_id AND s.item_id = f.item_id) AS qty_now
  FROM {S}.putaway_full f JOIN {S}.location l ON l.id = f.location_id JOIN {S}.item i ON i.id = f.item_id
  LEFT JOIN {S}.app_user u ON u.id = f.marked_by
 WHERE f.warehouse_id = %(w)s
 ORDER BY f.marked_at DESC, l.code""", {"w": wh})
    return [r for r in rows if r.qty_now >= r.qty_at_mark][:limit]


def _measure(v, what):
    if v is None or str(v).strip() == "":
        return None
    try:
        x = Decimal(str(v).strip().replace(",", "."))
    except InvalidOperation:
        x = None
    if x is None or not x.is_finite() or x < 0 or x > MEASURE_MAX:
        raise DomainError("bad_payload", "{what}: a number from 0 to 9 999 999.999", what=what)
    return x.quantize(Decimal("0.001"))


def save_putaway_rule(c, ctx, *, warehouse_id, seq, zone_code=None, space_code=None, category=None, abc=None,
                      min_volume_l=None, max_volume_l=None, min_weight_kg=None, max_weight_kg=None, is_active=True,
                      rule_id=None):
    """A putaway rule of the warehouse (B1 variant 3): the items fitting every given criterion go to an empty place of
    the zone (zone_code) or of the area of the space model (space_code) — one of them; the first active rule by seq
    decides. No criterion = every item (a default zone). rule_id = change."""
    require_role(c, ctx, "office", "supervisor", "admin")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    zone_code, space_code = str(zone_code or "").strip().upper(), str(space_code or "").strip()
    if bool(zone_code) == bool(space_code):
        raise DomainError("bad_payload", "A rule sends the items to a zone or to an area — one of them")
    zone = space = None
    if zone_code:
        zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(c)s",
                        {"w": warehouse_id, "c": zone_code})
        if zone is None:
            raise DomainError("not_found", "Zone {code} is not a zone of this warehouse", code=zone_code)
    else:
        space = c.scalar(f"SELECT id FROM {S}.space WHERE warehouse_id = %(w)s AND code = %(c)s",
                         {"w": warehouse_id, "c": space_code})
        if space is None:
            raise DomainError("not_found", "Area {code} is not an area of this warehouse", code=space_code)
    try:
        seq = int(seq)
    except (TypeError, ValueError):
        seq = 0
    if not 1 <= seq <= 9999:
        raise DomainError("bad_payload", "Order of a rule: a whole number from 1 to 9999")
    category = str(category or "").strip() or None
    if category is not None and len(category) > 40:
        raise DomainError("bad_payload", "Category: at most 40 characters")
    abc = str(abc or "").strip().upper() or None
    if abc not in (None, "A", "B", "C"):
        raise DomainError("bad_payload", "ABC class: A, B or C")
    vals = dict(seq=seq, zone_id=zone, space_id=space, category=category, abc=abc, is_active=bool(is_active),
                min_volume_l=_measure(min_volume_l, Msg("Volume from (l)")),
                max_volume_l=_measure(max_volume_l, Msg("Volume to (l)")),
                min_weight_kg=_measure(min_weight_kg, Msg("Weight from (kg)")),
                max_weight_kg=_measure(max_weight_kg, Msg("Weight to (kg)")))
    for lo, hi, _ in RULE_RANGES:
        if vals[lo] is not None and vals[hi] is not None and vals[lo] > vals[hi]:
            raise DomainError("bad_payload", "A range of a rule goes from the smaller number to the larger one")
    p = {"w": warehouse_id, "s": seq, "r": rule_id}
    other = c.scalar(f"SELECT id FROM {S}.putaway_zone_rule WHERE warehouse_id = %(w)s AND seq = %(s)s", p)
    if other is not None and other != rule_id:
        raise DomainError("duplicate", "Another rule of the warehouse has the order {seq}", seq=seq)
    if rule_id is None:
        rule_id = insert(c, "putaway_zone_rule", dict(warehouse_id=warehouse_id, **vals))
    else:
        one(c, f"SELECT id FROM {S}.putaway_zone_rule WHERE id = %(r)s AND warehouse_id = %(w)s", p,
            Msg("Putaway rule {id}", id=rule_id))
        c.execute(f"UPDATE {S}.putaway_zone_rule SET {', '.join(f'{k} = %({k})s' for k in vals)} WHERE id = %(id)s",
                  {**vals, "id": rule_id})
    return {"rule_id": rule_id, "seq": seq}


def delete_putaway_rule(c, ctx, *, rule_id):
    require_role(c, ctx, "office", "supervisor", "admin")
    one(c, f"SELECT id FROM {S}.putaway_zone_rule WHERE id = %(r)s", {"r": rule_id}, Msg("Putaway rule {id}", id=rule_id))
    c.execute(f"DELETE FROM {S}.putaway_zone_rule WHERE id = %(r)s", {"r": rule_id})
    return {"rule_id": rule_id}


# ---- putaway zones (B1 variant 3) ----

ABC_TTL_S = 3600            # the ABC classes of a warehouse are counted again after an hour
_ABC, _ABC_LOCK = {}, threading.Lock()


def rules(c, wh):
    """The active putaway rules of the warehouse in their order."""
    return c.all(f"SELECT * FROM {S}.putaway_zone_rule WHERE warehouse_id = %(w)s AND is_active = %(t)s ORDER BY seq",
                 {"w": wh, "t": True})


def abc_classes(c, wh):
    """{item: 'A' | 'B'} by the pick and issue lines of abc_days (setting abc_split); an item not in it is C. Counted
    once an hour per warehouse (the picks of an hour do not change the class of an item)."""
    db = c.scalar({"postgresql": "SELECT current_database()", "mariadb": "SELECT DATABASE()"}.get(c.dialect,
                                                                                                 "SELECT DB_NAME()"))
    days, split = int(setting(c, wh, "abc_days")), setting(c, wh, "abc_split")
    key = (c.dialect, db, wh, days, split)
    with _ABC_LOCK:
        got = _ABC.get(key)
        if got and time.monotonic() - got[0] < ABC_TTL_S:
            return got[1]
    a_pct, b_pct = (int(x) for x in split.split(","))
    rows = c.all(f"""
SELECT item_id, COUNT(*) AS n FROM {S}.stock_movement
 WHERE warehouse_id = %(w)s AND kind IN ('pick', 'issue') AND occurred_at >= %(t)s
 GROUP BY item_id""", {"w": wh, "t": db_now(c) - timedelta(days=days)})
    rows.sort(key=lambda r: (-r.n, r.item_id))
    total, run, out = sum(r.n for r in rows), 0, {}
    for r in rows:
        share = 100 * run / total                            # the share of the lines before the item
        if share >= b_pct:
            break
        out[r.item_id] = "A" if share < a_pct else "B"
        run += r.n
    with _ABC_LOCK:
        if len(_ABC) > 64:
            _ABC.clear()
        _ABC[key] = (time.monotonic(), out)
    return out


def _fits(rule, item, abc):
    if rule.category is not None and (item.category or "").strip().casefold() != rule.category.casefold():
        return False
    if rule.abc is not None and abc.get(item.id, "C") != rule.abc:
        return False
    for lo, hi, col in RULE_RANGES:
        lo, hi, v = getattr(rule, lo), getattr(rule, hi), getattr(item, col)
        if (lo is not None or hi is not None) and (v is None or (lo is not None and v < lo) or
                                                   (hi is not None and v > hi)):
            return False
    return True


def zones_of(c, wh, item_ids):
    """{item: ("zone", id) | ("space", id)} — the target of the first active rule fitting each item; {} without rules
    (the suggestion as without zones)."""
    got = rules(c, wh)
    if not got or not item_ids:
        return {}
    p = {}
    items = c.all(f"SELECT id, category, volume_l, weight_kg FROM {S}.item WHERE id IN ({in_list('i', item_ids, p)})",
                  p)
    abc = abc_classes(c, wh) if any(r.abc for r in got) else {}
    out = {}
    for it in items:
        rule = next((r for r in got if _fits(r, it, abc)), None)
        if rule is not None:
            out[it.id] = ("zone", rule.zone_id) if rule.zone_id is not None else ("space", rule.space_id)
    return out


# ---- reads ----

def places_of(c, wh, item_ids, exclude=()):
    """({item: [places]} where the item lies on a shelf, best first — a place marked full (and not emptied since) and
    the source and the receipt location (exclude) are left out; {item: [all its places]} incl. the full ones, for finding
    an empty place near them; {(place, item): qty at the mark} of the marks)."""
    if not item_ids:
        return {}, {}, {}
    p = {"w": wh}
    lst = in_list("i", item_ids, p)
    rows = c.all(f"""
SELECT s.item_id, le.effective_id AS location_id, le.effective_code AS location_code, le.walk_seq,
       MAX(le.is_active) AS is_active, SUM(s.qty) AS qty,
       MAX(l.max_qty) AS max_qty, MAX(l.max_volume_l) AS max_volume_l, MAX(l.max_weight_kg) AS max_weight_kg
  FROM {S}.stock s
  JOIN {S}.location_effective le ON le.id = s.location_id
  JOIN {S}.location l ON l.id = le.effective_id
 WHERE s.qty > 0 AND s.warehouse_id = %(w)s AND le.effective_kind IN ('storage', 'pick') AND s.item_id IN ({lst})
 GROUP BY s.item_id, le.effective_id, le.effective_code, le.walk_seq""", p)
    q = {}
    full = {(r.location_id, r.item_id): r.qty_at_mark for r in c.all(
        f"SELECT location_id, item_id, qty_at_mark FROM {S}.putaway_full WHERE item_id IN ({in_list('i', item_ids, q)})",
        q)}
    out, near = {}, {}
    for r in rows:
        near.setdefault(r.item_id, []).append(r)
        mark = full.get((r.location_id, r.item_id))
        if not r.is_active or r.location_id in exclude or (mark is not None and r.qty >= mark):
            continue
        out.setdefault(r.item_id, []).append(r)
    for v in out.values():
        v.sort(key=lambda r: (-r.qty, r.walk_seq is None, r.walk_seq or 0, r.location_code))
    return out, near, full


_EMPTY_COLS = ("walk_seq", "zone_id", "space_id", "node_id", "x", "y", "z", "max_qty", "max_volume_l", "max_weight_kg")


def empty_places(c, wh):
    """Active shelf places of the warehouse with no goods (neither loose nor on a tag). Only the empty places are read.
    One grouping of the places and the used places, no join or NOT IN between them: with statistics older than the data
    SQL Server read the whole stock again for every place (120 s at 14 000 places), MariaDB did so for NOT EXISTS over
    the view (90 s, review v19 T3) and PostgreSQL chose a nested loop for a join (8 s)."""
    return c.all(f"""
SELECT p.id AS location_id, MAX(p.code) AS location_code, {', '.join(f'MAX(p.{k}) AS {k}' for k in _EMPTY_COLS)}
  FROM (SELECT l.id, l.code, {', '.join(f'l.{k}' for k in _EMPTY_COLS)}, 0 AS used
          FROM {S}.location l
         WHERE l.warehouse_id = %(w)s AND l.kind IN ('storage', 'pick') AND l.is_active = %(t)s
        UNION ALL
        SELECT COALESCE(t.parent_id, t.id), NULL, {', '.join('NULL' for _ in _EMPTY_COLS)}, 1
          FROM {S}.stock s JOIN {S}.location t ON t.id = s.location_id
         WHERE s.warehouse_id = %(w)s AND s.qty > 0) p
 GROUP BY p.id HAVING MAX(p.used) = 0""", {"w": wh, "t": True})


# ---- capacity of a place (B1 variant 4) ----

CAPACITY = ("max_qty", "max_volume_l", "max_weight_kg")
NOTHING = (Decimal(0), Decimal(0), Decimal(0))


def _capped(r):
    return any(getattr(r, k) is not None for k in CAPACITY)


def _room_for(cap, have, item, qty):
    """Whether qty of the item fits to a place with the limits cap holding have (quantity, litres, kg). A limit is checked
    only when the item has the measure (an item without a volume is not stopped by the volume of the place)."""
    if cap.max_qty is not None and have[0] + qty > cap.max_qty:
        return False
    for i, (lim, measure) in enumerate((("max_volume_l", "volume_l"), ("max_weight_kg", "weight_kg")), 1):
        top, per = getattr(cap, lim), getattr(item, measure) if item is not None else None
        if top is not None and per is not None and have[i] + qty * per > top:
            return False
    return True


class Capacity:
    """What the places with a capacity hold and what each (item, source) carries — read only when a place has a
    capacity, so a warehouse without capacities reads nothing more."""

    def __init__(self, c, keys):
        self.c, self.keys, self._items, self._qty, self._have, self._plan = c, keys, None, None, {}, {}

    def _load(self):
        if self._items is not None:
            return
        c, p = self.c, {}
        items = sorted({it for it, _ in self.keys})
        self._items = {r.id: r for r in c.all(
            f"SELECT id, volume_l, weight_kg FROM {S}.item WHERE id IN ({in_list('i', items, p)})", p)}
        srcs, p = sorted({s for _, s in self.keys if s is not None}), {}
        self._qty = {}
        if srcs:
            self._qty = {(r.item_id, r.source): r.qty for r in c.all(f"""
SELECT le.effective_id AS source, s.item_id, SUM(s.qty) AS qty
  FROM {S}.stock s JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE s.qty > 0 AND le.effective_id IN ({in_list('s', srcs, p)}) AND s.item_id IN ({in_list('i', items, p)})
 GROUP BY le.effective_id, s.item_id""", p)}

    def holding(self, ids):
        """Reads what the places hold (quantity, litres, kg) — once per place."""
        ids = sorted(set(ids) - set(self._have))
        if not ids:
            return
        p = {}
        for r in self.c.all(f"""
SELECT le.effective_id AS location_id, SUM(s.qty) AS qty, SUM(s.qty * COALESCE(i.volume_l, 0)) AS vol,
       SUM(s.qty * COALESCE(i.weight_kg, 0)) AS kg
  FROM {S}.stock s JOIN {S}.location_effective le ON le.id = s.location_id JOIN {S}.item i ON i.id = s.item_id
 WHERE s.qty > 0 AND le.effective_id IN ({in_list('l', ids, p)})
 GROUP BY le.effective_id""", p):
            self._have[r.location_id] = (Decimal(r.qty), Decimal(r.vol or 0), Decimal(r.kg or 0))
        for i in ids:
            self._have.setdefault(i, NOTHING)

    def fits(self, key, place, empty=False):
        """Whether the goods of key (item, source) fit to the place (a row with the capacity columns); the quantity of
        an unknown source is one piece (the place must take at least something)."""
        if not _capped(place):
            return True
        self._load()
        qty = self._qty.get(key) or Decimal(1)
        have = NOTHING if empty else self._have.get(place.location_id, NOTHING)
        plan = self._plan.get(place.location_id)
        if plan:
            have = tuple(a + b for a, b in zip(have, plan))
        return _room_for(place, have, self._items.get(key[0]), qty)

    def plan(self, key, place):
        """The goods of key are suggested to the place: the next rows of the same list see them there (review run 274 —
        two rows of a cart or of two ramps do not get one place together too small for them)."""
        if not _capped(place):
            return
        self._load()
        qty, item = self._qty.get(key) or Decimal(1), self._items.get(key[0])
        vol, kg = (qty * getattr(item, m) if item is not None and getattr(item, m) is not None else Decimal(0)
                   for m in ("volume_l", "weight_kg"))
        q0, v0, k0 = self._plan.get(place.location_id, NOTHING)
        self._plan[place.location_id] = (q0 + qty, v0 + vol, k0 + kg)


class _Unfit:
    """The places not to suggest: the set no and, checked only for the places looked at, the empty places the goods do not
    fit to (B1 variant 4) — a warehouse of 14 000 places with a capacity is not compared place by place for every row."""

    def __init__(self, no, rows, fits):
        self.no, self.rows, self.fits, self._seen = no, rows, fits, {}

    def __contains__(self, lo):
        if lo in self.no:
            return True
        got = self._seen.get(lo)
        if got is None:
            e = self.rows.get(lo)
            got = self._seen[lo] = e is not None and not self.fits(e)
        return got

    def __len__(self):
        return len(self.no)

    def __or__(self, other):
        return _Unfit(self.no | set(other), self.rows, self.fits)


def _common(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _walk(r):
    return (r.walk_seq is None, r.walk_seq or 0, r.location_code)


class EmptyIndex:
    """Empty places by every prefix of their code, each list in the walk order (review v19 M2): the nearest empty place
    costs the length of the code, not all empty places × all places of the item."""

    def __init__(self, empty):
        self.rows = {e.location_id: e for e in empty}
        self.by_prefix, self._keys = {}, None
        for e in sorted(empty, key=_walk):
            for n in range(len(e.location_code) + 1):
                self.by_prefix.setdefault(e.location_code[:n], []).append(e)

    def nearest(self, near_codes, taken):
        """The empty place closest to the item's places by the location code (warehouse → block → aisle → section is the
        code's own prefix): the longest common prefix, a tie by the route (walk_seq) and the code."""
        best, best_n = None, -1
        for code in near_codes:
            for n in range(len(code), max(best_n, 0) - 1, -1):
                e = next((x for x in self.by_prefix.get(code[:n], ()) if x.location_id not in taken), None)
                if e is None:
                    continue
                if n > best_n or _walk(e) < _walk(best):
                    best, best_n = e, n
                break
        return best

    def candidates(self, near_codes, taken, k):
        """Up to k empty places nearest to the codes by the common prefix (the longest first, each in the walk order)."""
        out, seen = [], set()
        for n in range(max((len(x) for x in near_codes), default=0), -1, -1):
            for code in near_codes:
                if len(code) < n:
                    continue
                for e in self.by_prefix.get(code[:n], ()):
                    if e.location_id not in taken and e.location_id not in seen:
                        seen.add(e.location_id)
                        out.append(e)
                        if len(out) >= k:
                            return out
        return out

    def beside(self, loc, taken, k):
        """Up to k free empty places on each side of a route location in the walk order (where walk_seq follows the
        aisles, the neighbours in it are near even when the codes do not say so)."""
        walk = self.by_prefix.get("", [])
        if not walk:
            return []
        if self._keys is None:
            self._keys = [_walk(e) for e in walk]
        at = bisect.bisect_left(self._keys, (loc["walk_seq"] is None, loc["walk_seq"] or 0, loc["code"]))
        out = []
        for rng in (range(at - 1, -1, -1), range(at, len(walk))):
            n = 0
            for i in rng:
                if walk[i].location_id not in taken:
                    out.append(walk[i])
                    n += 1
                    if n >= k:
                        break
        return out


WAY_CANDIDATES = 30         # empty places of a building compared by the way of the space model (pre-chosen by the code)
WAY_NEIGHBOURS = 15         # and the empty places next to an anchor in the walk order, on each side (B1 variant 2)


def _route_loc(r):
    """An empty place as a route location (route.locations)."""
    f = lambda v: None if v is None else float(v)     # noqa: E731
    return {"id": r.location_id, "effective_id": r.location_id, "code": r.location_code, "walk_seq": r.walk_seq,
            "space_id": r.space_id, "node_id": r.node_id, "x": f(r.x), "y": f(r.y), "z": f(r.z), "zone_id": r.zone_id,
            "pos": f(r.walk_seq)}


class Empties:
    """Empty places of the warehouse by building (review v19 #2 A7): an item whose places are all full gets an empty
    place in the building of the source first (where the goods are now), then in the buildings of its places; among
    them the way of the space model decides (route.model), without a model the common prefix of the codes. The prefix
    over the whole warehouse is only the last resort (no building known).

    With a model (B1 variant 2, 22.12.2026): the candidates are the empty places around the item's places — in
    the smallest area of the model holding one of them, its parent when that has none free, up to the building (by
    the code and by the walk order inside the area) — and the way from the source decides among them, so the item
    stays by its places and the worker carries the goods the shortest way. A place outside the model's areas
    (part of the warehouse not mapped yet) falls back to its building or zone; the model is used where it exists."""

    def __init__(self, empty, m, modes):
        self.m, self.modes = m, modes
        self.rows = {e.location_id: e for e in empty}
        self.capped = [e for e in empty if _capped(e)]            # B1 variant 4
        self.loc = {e.location_id: _route_loc(e) for e in empty}
        groups, self.by_space, self._spaces, self.by_zone, self._zones, self._zone_way = {}, {}, {}, {}, {}, {}
        for e in empty:
            loc = self.loc[e.location_id]
            groups.setdefault(_building(m, loc), []).append(e)
            self.by_zone.setdefault(e.zone_id, []).append(e)
            if m is not None and loc["space_id"] in m.spaces:
                for s in m.ancestors(loc["space_id"]):
                    self.by_space.setdefault(s, []).append(e)
        self.by_building = {b: EmptyIndex(v) for b, v in groups.items()}
        self._anywhere = None if len(groups) > 1 else next(iter(self.by_building.values()), EmptyIndex([]))
        self._lock = threading.Lock()

    @property
    def anywhere(self):
        with self._lock:                                     # shared by the readers of one moment (empties())
            if self._anywhere is None:
                self._anywhere = EmptyIndex(list(self.rows.values()))
            return self._anywhere

    def _space(self, sid):
        with self._lock:
            idx = self._spaces.get(sid)
            if idx is None and sid in self.by_space:
                idx = self._spaces[sid] = EmptyIndex(self.by_space[sid])
            return idx

    def _around(self, a, building, taken):
        """(level, the empty places) around one anchor inside its building (B1 variant 2): the anchor's own area first
        (level 0), its parent when it has none free, up to the building; the places of one area by the code and the
        walk order."""
        levels = []
        if a["space_id"] in self.m.spaces:
            for s in self.m.ancestors(a["space_id"]):
                levels.append(self._space(s))
                if building == ("space", s):
                    break
        levels.append(self.by_building.get(building))
        for n, idx in enumerate(levels):
            if idx is None:
                continue
            got = idx.candidates([a["code"]], taken, WAY_CANDIDATES) + idx.beside(a, taken, WAY_NEIGHBOURS)
            if got:
                return n, got
        return None, []

    def _way(self, a, e):
        got = self.m.cost(a, self.loc[e.location_id], self.modes)
        return INF if got is None else got[0]

    def _mapped(self, src):
        return src is not None and self.m is not None and (src["node_id"] is not None or src["space_id"] in self.m.spaces)

    def _members(self, target):
        """The empty places of a rule's target: ("zone", id) or ("space", id) — an area of the space model with the
        areas under it; an area without a model (or not in it) has none, the suggestion goes on as without the rule."""
        kind, tid = target
        return self.by_zone.get(tid) if kind == "zone" else self.by_space.get(tid)

    def holds(self, target, e):
        """Whether the empty place e lies in the rule's target."""
        kind, tid = target
        if kind == "zone":
            return e.zone_id == tid
        sid = self.loc[e.location_id]["space_id"] if e.location_id in self.loc else None
        return self.m is not None and sid in self.m.spaces and tid in self.m.ancestors(sid)

    def _by_way(self, zone, src):
        """The empty places of the target the model knows, by the way from the source — once per target and source for
        the readers of one moment (the walk order and the codes need not follow the route in a mapped hall)."""
        key = (zone, src["effective_id"])
        got = self._zone_way.get(key)
        if got is None:
            ways = ((self._way(src, e), _walk(e), e) for e in self._members(zone) or ())
            got = [e for w, _k, e in sorted((x for x in ways if x[0] < INF), key=lambda x: (x[0], x[1]))]
            with self._lock:
                self._zone_way[key] = got
        return got

    def in_zone(self, zone, src, anchors, taken):
        """An empty place of the putaway zone or area (B1 variant 3, zone = the rule's target): by the way from the
        source with a model; without it by the item's places (the common prefix of the codes), then the nearest to the
        source in the walk order — a new item gets the free place of its zone nearest to the ramp (the start of the walk
        when the ramp has no walk order)."""
        with self._lock:
            idx = self._zones.get(zone)
            if idx is None and self._members(zone):
                idx = self._zones[zone] = EmptyIndex(self._members(zone))
        if idx is None:
            return None
        pts = anchors + ([src] if src is not None else [])
        walk = idx.by_prefix.get("", [])
        cands = [e for e in walk[:WAY_CANDIDATES + len(taken)] if e.location_id not in taken][:WAY_CANDIDATES]
        if pts:
            cands += idx.candidates([a["code"] for a in pts], taken, WAY_CANDIDATES)
        for a in pts:
            cands += idx.beside(a, taken, WAY_NEIGHBOURS)
        mapped = self._mapped(src)
        if mapped:                                           # the mapped places of the zone nearest by the way
            cands += [e for e in self._by_way(zone, src) if e.location_id not in taken][:WAY_CANDIDATES]
        if not cands:
            return None
        codes = [a["code"] for a in anchors]
        at = None if src is None or src["walk_seq"] is None else src["walk_seq"]

        def key(e):
            pre = -max((_common(x, e.location_code) for x in codes), default=0)
            dist = INF if at is None or e.walk_seq is None else abs(at - e.walk_seq)
            if mapped:
                return (self._way(src, e), pre, dist, *_walk(e))
            return (pre, dist, *_walk(e))
        return min(cands, key=key)

    def _best(self, src, anchors, cands, level=None):
        """level = {place: how far up from the area of an anchor it was found} — the item's own area first."""
        codes = [a["code"] for a in anchors]
        mapped = self._mapped(src)
        level = level or {}

        def key(e):
            pre = -max(_common(x, e.location_code) for x in codes)
            if self.m is None:
                return (pre, *_walk(e))
            up = level.get(e.location_id, 0)
            if mapped:                                       # the way the goods are carried (B1 variant 2)
                return (up, self._way(src, e), pre, *_walk(e))
            return (up, min((self._way(a, e) for a in anchors), default=INF), pre, *_walk(e))
        return min(cands, key=key) if cands else None

    def nearest(self, src, places, taken):
        """src = the source (route location) or None; places = the item's places (route locations)."""
        tiers = []
        if src is not None:
            b = _building(self.m, src)
            same = [p for p in places if _building(self.m, p) == b]
            # places outside the model's areas (not mapped yet) are in an unknown building, not in another one
            if same or not places or any(_building(self.m, p)[0] == b[0] for p in places):
                tiers.append(([b], same or [src]))
        tiers.append((list(dict.fromkeys(_building(self.m, p) for p in places)), places))
        for buildings, anchors in tiers:
            codes, idx = [a["code"] for a in anchors], [self.by_building[b] for b in buildings if b in self.by_building]
            level = {}
            if self.m is None:                               # the nearest by the code in each building
                cands = [e for e in (i.nearest(codes, taken) for i in idx) if e is not None]
            else:                                            # around the anchors by the model, then the way decides
                cands = []
                for a in anchors:
                    b = _building(self.m, a)
                    if b in buildings:
                        n, got = self._around(a, b, taken)
                        for e in got:
                            if e.location_id not in level:
                                cands.append(e)
                            level[e.location_id] = min(n, level.get(e.location_id, n))
            got = self._best(src, anchors, cands, level)
            if got is not None:
                return got
        return self.anywhere.nearest([p["code"] for p in places] or ([src["code"]] if src is not None else []), taken)


EMPTY_TTL_S = 5             # how long the empty places of a warehouse are shared by the readers (review v19 #2 A4)
_EMPTIES, _EMPTIES_LOCK, _BUILDING = {}, threading.Lock(), {}


def _mark(c, wh):
    """What changes when a place gets or loses goods or a shelf place comes or goes: the last movement, the last stock
    row, the active places of the warehouse (count and the last id) and their capacities (B1 variant 4)."""
    db = {"postgresql": "current_database()", "mariadb": "DATABASE()"}.get(c.dialect, "DB_NAME()")
    r = c.one(f"""
SELECT {db} AS d, (SELECT MAX(id) FROM {S}.stock_movement) AS m, (SELECT MAX(id) FROM {S}.stock) AS s,
       (SELECT COUNT(*) FROM {S}.location WHERE warehouse_id = %(w)s AND is_active = %(t)s) AS n,
       (SELECT MAX(id) FROM {S}.location WHERE warehouse_id = %(w)s) AS l,
       (SELECT COUNT(max_qty) + COUNT(max_volume_l) + COUNT(max_weight_kg) FROM {S}.location
         WHERE warehouse_id = %(w)s) AS k,
       (SELECT SUM(COALESCE(max_qty, 0) + 3 * COALESCE(max_volume_l, 0) + 7 * COALESCE(max_weight_kg, 0) + 11 * id
                   * (COALESCE(max_qty, 0) + COALESCE(max_volume_l, 0) + COALESCE(max_weight_kg, 0)))
          FROM {S}.location WHERE warehouse_id = %(w)s AND (max_qty IS NOT NULL OR max_volume_l IS NOT NULL
                                                            OR max_weight_kg IS NOT NULL)) AS q""", {"w": wh, "t": True})
    return r.d, (r.m, r.s, r.n, r.l, r.k, r.q)


def empties(c, wh, m, modes):
    """The empty places of the warehouse (Empties), built once for the readers of one moment (review v19 #2 A4: 20
    workers opening the list at once each read 14 000 places and 12 000 stock rows — 15 s on SQL Server in one server
    process). Valid while nothing moved (_mark) and at most EMPTY_TTL_S (a change written outside the domain)."""
    db, mark = _mark(c, wh)
    key = (c.dialect, db, wh, id(m))

    def fresh():
        got = _EMPTIES.get(key)
        return got[2] if got and got[0] == mark and time.monotonic() - got[1] < EMPTY_TTL_S else None
    with _EMPTIES_LOCK:
        got = fresh()
        if got is not None:
            return got
        building = _BUILDING.setdefault(key, threading.Lock())
    with building:                                           # one reader builds, the others of the moment wait for it
        with _EMPTIES_LOCK:
            got = fresh()
        if got is not None:
            return got
        got = Empties(empty_places(c, wh), m, modes)
        with _EMPTIES_LOCK:
            if len(_EMPTIES) > 64:
                _EMPTIES.clear()
            _EMPTIES[key] = (mark, time.monotonic(), got)
    return got


def _building(m, loc):
    """The building of a location: the area under the root of the space model (the root itself when the model has more
    roots); without a model or a place in it, the zone."""
    sid = loc["space_id"]
    if m is not None and sid in m.spaces:
        a = m.ancestors(sid)
        return ("space", a[-2] if len(a) > 1 and len(m.children.get(None, ())) == 1 else a[-1])
    return ("zone", loc["zone_id"])


def _labels(c, wh, m, ids):
    """{place: its building} for the places of the suggestions when the warehouse has more than one ("H1 · A-12-03",
    AI review v19 #2 B1): the area under the root of the space model, without a model the zone of the place."""
    if not ids:
        return {}
    if m is not None:
        roots = m.children.get(None, ())
        if len(roots) == 1 and len(m.children.get(roots[0], ())) > 1 or len(roots) > 1:
            out = {}
            for i, loc in route_mod.locations(c, ids).items():
                kind, b = _building(m, loc)
                out[i] = m.spaces[b]["code"] if kind == "space" else None
            return out
    zones = {r.id: r.code for r in c.all(f"""
SELECT z.id, z.code FROM {S}.zone z WHERE z.warehouse_id = %(w)s
   AND EXISTS (SELECT 1 FROM {S}.location l WHERE l.zone_id = z.id AND l.kind IN ('storage', 'pick'))""", {"w": wh})}
    if len(zones) < 2:                  # one building: no label and no read of the places (review v19 #2 A4 time)
        return {}
    return {i: zones.get(loc["zone_id"]) for i, loc in route_mod.locations(c, ids).items()}


def _from_source(m, modes, src, loc):
    """How far a place of the item is from where its goods come from (review v19 M1): the same building (zone) first,
    then the way by the space model — without it the common prefix of the codes and the distance in the walk order."""
    same = 0 if _building(m, src) == _building(m, loc) else 1
    way = INF
    if m is not None:
        cost = m.cost(src, loc, modes)
        way = cost[0] if cost is not None else INF
    # a place outside a partial model keeps the order of a warehouse without one (B1: use the layout only where known)
    walk = INF if src["walk_seq"] is None or loc["walk_seq"] is None else abs(src["walk_seq"] - loc["walk_seq"])
    return same, way, -_common(src["code"], loc["code"]), walk


def _held(c, wh, now):
    """{place: item} of the valid reservations of empty places (review v19 M3)."""
    return {r.location_id: r.item_id for r in c.all(
        f"SELECT location_id, item_id FROM {S}.putaway_reserve WHERE warehouse_id = %(w)s AND expires_at > %(t)s",
        {"w": wh, "t": now})}


def _hold(c, wh, chosen, held, user_id, now, until):
    """Writes the reservations of the suggested empty places and commits them: a place already held for the item gets a
    new expiry and holder, a new one replaces the item's old reservation. False = a concurrent request has just reserved
    one of the places for another item (the unique key) or the short write hit a deadlock — nothing is written, the
    caller suggests again (review v19 V5)."""
    keep = sorted(lo for it, lo in chosen.items() if held.get(lo) == it)
    new = sorted((it, lo) for it, lo in chosen.items() if held.get(lo) != it)
    try:
        p = {"w": wh, "t": now}
        c.execute(f"DELETE FROM {S}.putaway_reserve WHERE warehouse_id = %(w)s AND expires_at <= %(t)s", p)
        if keep:
            p = {"t": until, "u": user_id}
            c.execute(f"UPDATE {S}.putaway_reserve SET expires_at = %(t)s, reserved_by = %(u)s "
                      f"WHERE location_id IN ({in_list('l', keep, p)})", p)
        if new:
            p = {"w": wh}
            c.execute(f"DELETE FROM {S}.putaway_reserve WHERE warehouse_id = %(w)s "
                      f"AND item_id IN ({in_list('i', [it for it, _ in new], p)})", p)
            p = {"w": wh, "u": user_id, "t": until}
            values = []
            for k, (it, lo) in enumerate(new):
                p[f"i{k}"], p[f"l{k}"] = it, lo
                values.append(f"(%(l{k})s, %(w)s, %(i{k})s, %(u)s, %(t)s)")
            c.execute(f"INSERT INTO {S}.putaway_reserve (location_id, warehouse_id, item_id, reserved_by, expires_at) "
                      f"VALUES {', '.join(values)}", p)
        c.commit()
        return True
    except DatabaseError as e:
        c.rollback()
        if not is_retryable(e):
            raise
        return False


def _secured(c, chosen, user_id, now):
    """The reservations read back after the commit: every chosen place held by this user for its item, still valid."""
    p = {"u": user_id, "t": now}
    got = {r.location_id: r.item_id for r in c.all(
        f"SELECT location_id, item_id FROM {S}.putaway_reserve WHERE reserved_by = %(u)s AND expires_at > %(t)s "
        f"AND location_id IN ({in_list('l', sorted(chosen.values()), p)})", p)}
    return all(got.get(lo) == it for it, lo in chosen.items())


def _suggest(c, wh, keys, skip, held):
    """{(item, source): suggestion}, {item: empty place chosen for it}. keys = (item, where its goods lie or None): the
    same item on two sources (two ramps) keeps the place nearest to each (review v19 S1); an empty place goes to one
    item only, also across the sources."""
    items = sorted({it for it, _ in keys})
    places, near, full = places_of(c, wh, items, skip)
    cap = Capacity(c, keys)
    capped = [x.location_id for v in places.values() for x in v if _capped(x)]
    if capped:                                               # B1 variant 4: the places the goods do not fit to are left
        cap.holding(capped)
    own = {k: [x for x in places.get(k[0], ()) if cap.fits(k, x)] for k in keys}
    many = [(it, src) for it, src in keys if src is not None and len(own[(it, src)]) > 1]
    # B1 variant 3; also for a row whose own places have a capacity — the rows before it can fill them (review run 277)
    zone = zones_of(c, wh, sorted({it for it, src in keys if not own[(it, src)] or any(map(_capped, own[(it, src)]))}))
    new_item = setting(c, wh, "putaway_new_item")
    # review v19 #2 A7: an item without a free place of its own gets an empty place by the source and its buildings;
    # B1 variant 3: one lying nowhere an empty place of its putaway zone (or the nearest one, putaway_new_item)
    empty = [(it, src) for it, src in keys if not own[(it, src)] and (
        near.get(it) or it in zone or (new_item == "nearest" and src is not None))]
    # review run 276: in a list the rows before can fill a row's only own place with a capacity — it then needs an
    # empty place by its source and places like one in `empty`
    spare = [k for k in keys if len(keys) > 1 and k not in many and k not in empty and any(map(_capped, own[k]))]
    order, m, modes, locs = {}, None, None, {}
    if many or empty or spare:
        m = route_mod.model(c, wh)
        modes = route_mod.modes_of(m, None)
        locs = route_mod.locations(c, [x.location_id for it, _ in many for x in places[it]]
                                   + [x.location_id for it, _ in empty + spare for x in near.get(it, ())]
                                   + [s for _, s in many + empty + spare if s is not None])
        for item, source in many:
            src = locs.get(source)
            if src is not None:
                order[(item, source)] = sorted(own[(item, source)], key=lambda r: (
                    *_from_source(m, modes, src, locs[r.location_id]), -r.qty, *_walk(r)))
    mine = {it: lo for lo, it in held.items()}
    index, taken, out, chosen = None, set(), {}, {}
    for key in keys:
        item = key[0]
        # with the goods of the rows before it on the places (review run 274): a place full by them is left
        pl = [x for x in order.get(key) or own[key] if cap.fits(key, x)]
        loc, rule = (pl[0], "same_item") if pl else (None, None)
        z = zone.get(item)
        if loc is None and item in chosen and cap.fits(key, index.rows[chosen[item]], empty=True):
            loc = index.rows[chosen[item]]
            rule = "zone" if z is not None and index.holds(z, loc) else "empty_near"
        if loc is None and (near.get(item) or z is not None or (new_item == "nearest" and key[1] is not None)):
            if index is None:
                index = empties(c, wh, m, modes)
            # an empty place marked full for the item (it does not fit there) is not suggested to it again; one held
            # for another item is not suggested either
            no = taken | skip | {lo for lo, it in held.items() if it != item} | {
                lo for (lo, it), q in full.items() if it == item and q == 0}
            if index.capped:                                 # B1 variant 4: an empty place the goods do not fit to
                no = _Unfit(no, index.rows, lambda e, k=key: cap.fits(k, e, empty=True))
            src = locs.get(key[1]) if key[1] is not None else None
            anchors = [locs[x.location_id] for x in near.get(item, ()) if x.location_id in locs]
            loc = index.rows.get(mine.get(item)) if mine.get(item) not in no else None
            if loc is None and z is not None:                 # its putaway zone first (B1 variant 3)
                loc = index.in_zone(z, src, anchors, no)
            if loc is None and (anchors or (src is not None and new_item == "nearest")):   # as without zones
                loc = index.nearest(src, anchors, no)
            if loc is not None:
                rule = "zone" if z is not None and index.holds(z, loc) else "empty_near"
                taken.add(loc.location_id)
                chosen[item] = loc.location_id
        if loc is not None:
            cap.plan(key, loc)
        out[key] = {"location_id": loc.location_id if loc else None,
                     "location_code": loc.location_code if loc else None, "rule": rule,
                     "walk": _walk(loc) if loc else None,
                     "others": [{"location_id": x.location_id, "location_code": x.location_code, "qty": str(x.qty)}
                                for x in pl[1:1 + ALTERNATIVES]]}
    ids = {v["location_id"] for v in out.values() if v["location_id"]} | {
        o["location_id"] for v in out.values() for o in v["others"]}
    if ids and m is None:
        m = route_mod.model(c, wh)
    labels = _labels(c, wh, m, ids)
    for v in out.values():
        v["building"] = labels.get(v["location_id"])
        for o in v["others"]:
            o["building"] = labels.get(o["location_id"])
    return out, chosen


def _skip(c, wh, exclude):
    return {exclude, receipt_location_id(c, wh)} - {None}


def _reading(c, wh):
    """{place: item} held now — read only; {} when places are not held (putaway_reserve_min 0)."""
    return _held(c, wh, db_now(c)) if int(setting(c, wh, "putaway_reserve_min")) else {}


def suggest_from(c, wh, keys, exclude=None):
    """{(item, source): suggestion} for the rows of a list (review v19 S1: by the warehouse, the source and the item).
    Only reads (review v19 V5): the counter of the home tile and every list write nothing; an empty place held for
    another item is not suggested, one held for the item is suggested again."""
    keys = sorted(set(keys), key=lambda k: (k[0], k[1] is None, k[1] or 0))
    return _suggest(c, wh, keys, _skip(c, wh, exclude), _reading(c, wh))[0]


def suggest(c, wh, item_ids, exclude=None, *, sources=None):
    """{item: {location_id, location_code, rule, walk, others}} — the suggested place of each item (rule same_item /
    empty_near; None = no suggestion, the worker scans a place), its walk order key and other places where it lies. An
    empty place is suggested to one item only. exclude = the source location (goods do not go back where they lie); the
    receipt location (setting receipt_location) is a ramp, never a suggestion, even when it is a shelf place.
    sources = {item: where its goods lie now} (by default exclude): of the item's places the one nearest to it first
    (review v19 M1). Only reads; the place is held by hold() when the worker takes a row (review v19 V5)."""
    sources = {i: s for i, s in (sources or {}).items() if s is not None}
    keys = [(i, sources.get(i, exclude)) for i in sorted(set(item_ids))]
    return {k[0]: v for k, v in suggest_from(c, wh, keys, exclude).items()}


def hold(c, wh, item_id, source, user_id, attempts=3):
    """The worker takes a row (review v19 V5): the suggestion of its item from its source; an empty place suggested is
    held for the item putaway_reserve_min minutes (review v19 M3), so another worker does not get it for another item.
    A concurrent reservation of the place (the unique key) or a deadlock repeats the short write with the place taken;
    the reservation is then read back — holder, item, expiry. When it is not secured after the attempts, no empty place
    is suggested (the worker scans a place) rather than one another worker may get too. "held" in the answer says it."""
    minutes = int(setting(c, wh, "putaway_reserve_min"))
    skip, key = _skip(c, wh, source), (item_id, source)
    for _ in range(attempts):
        now = db_now(c)
        held = _held(c, wh, now) if minutes else {}
        out, chosen = _suggest(c, wh, [key], skip, held)
        got = out[key]
        if not chosen or not minutes:
            return {**got, "held": False}
        if _hold(c, wh, chosen, held, user_id, now, now + timedelta(minutes=minutes)) and _secured(c, chosen, user_id, now):
            return {**got, "held": True}
    return {**got, "location_id": None, "location_code": None, "building": None, "rule": None, "walk": None,
            "held": False}


def release_reserve(c, wh, location_id, item_id):
    """Goods of the item went onto the place: its reservation (and the item's elsewhere) ends (review v19 M3). A mark
    "the item does not fit here" made on the empty place (qty_at_mark 0) ends too — it did fit; once the goods leave, the
    place is suggested again (review v19 S2). A mark of a place full of the item stays until goods of it leave."""
    p = {"l": location_id, "i": item_id}
    c.execute(f"DELETE FROM {S}.putaway_full WHERE location_id = %(l)s AND item_id = %(i)s AND qty_at_mark = 0", p)
    c.execute(f"DELETE FROM {S}.putaway_reserve WHERE location_id = %(l)s", {"l": location_id})
    c.execute(f"DELETE FROM {S}.putaway_reserve WHERE warehouse_id = %(w)s AND item_id = %(i)s", {"w": wh, "i": item_id})


def carts(c, wh=None):
    """Carts without a live picking run that carry goods (the overview "on carts" — goods on their way to places)."""
    p, where = {}, ""
    if wh is not None:
        where, p["w"] = "AND l.warehouse_id = %(w)s", wh
    return c.all(f"""
SELECT l.id AS cart_location_id, l.code AS cart_code, l.warehouse_id, COUNT(DISTINCT s.item_id) AS item_count
  FROM {S}.location l
  JOIN {S}.location_effective le ON le.effective_id = l.id
  JOIN {S}.stock s ON s.location_id = le.id AND s.qty > 0
 WHERE l.kind = 'cart' {where}
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.cart_location_id = l.id
                    AND r.status IN ('open', 'assigned', 'in_progress'))
 GROUP BY l.id, l.code, l.warehouse_id
 ORDER BY l.code""", p)


def waiting_goods(c, wh=None):
    """Goods on their way (review v19 M4): on a cart without a live picking run, on a ramp (kind receiving) or on the
    receipt location — each place with its items, quantity and since when nothing changed (the oldest stock row). A
    cart forgotten with goods stops the next run (start_run refuses cart_not_empty); the office sees it here."""
    p, where = {}, ""
    if wh is not None:
        where, p["w"] = "AND l.warehouse_id = %(w)s", wh
    whs = [wh] if wh is not None else c.column(f"SELECT id FROM {S}.warehouse")
    ramps = [x for x in (receipt_location_id(c, w) for w in whs) if x is not None]
    ramp = f" OR l.id IN ({in_list('rl', ramps, p)})" if ramps else ""
    return c.all(f"""
SELECT l.id AS place_id, l.code AS place_code, l.kind AS place_kind, l.warehouse_id,
       COUNT(DISTINCT s.item_id) AS item_count, SUM(s.qty) AS qty, MIN(s.updated_at) AS since
  FROM {S}.location l
  JOIN {S}.location_effective le ON le.effective_id = l.id
  JOIN {S}.stock s ON s.location_id = le.id AND s.qty > 0
 WHERE (l.kind IN ('cart', 'receiving'){ramp}) {where}
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.cart_location_id = l.id
                    AND r.status IN ('open', 'assigned', 'in_progress'))
 GROUP BY l.id, l.code, l.kind, l.warehouse_id
 ORDER BY MIN(s.updated_at), l.code""", p)
