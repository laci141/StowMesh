"""Suggested places for a move (Z91, Z92): where goods from the ramp, a cart or a place should go.

A cart is an ordinary location of a move (Z92): goods go onto it and off it by the move (putaway / tag_move) like
between any two places; only the cart of a live picking run takes goods by collection alone. The place of an item is
chosen only when it is read (places change meanwhile): where the item already lies — the place nearest to the source
first (the same building, then the way; review v19 M1), then the most of it, a tie by the route; a place the worker
marked full for the item (mark_full) is skipped until goods of the item leave it. When all its places are full, an
empty place in the building of the source first, then in the buildings of its places (review v19 #2 A7); among them the
way of the space model decides, without a model the location code (the longest common prefix — warehouse, block, aisle,
section are the code's own prefix in most warehouses; a tie by the route), each empty place to one item. Reading a list writes nothing
(review v19 V5); when the worker takes a row, hold() keeps its empty place for the item a while (putaway_reserve,
review v19 M3), so another worker does not get it for another item.
An item lying nowhere has no suggestion and the worker scans a place (also a place with other items: mixed places are
common). The rows of a source are in the walk order of their suggested places (walk_seq, then the code — review v19
M2: the list is read at every opening, a tour through 200 places would cost a second).
"""
import threading
import time
from datetime import timedelta

from . import route as route_mod
from .core import S, effective, in_list, insert, one, receipt_location_id, setting, Msg
from .db import DatabaseError, is_retryable
from .pickrules import db_now
from .route import INF

COMMANDS = ("mark_full",)

ALTERNATIVES = 3            # other places where the item lies, shown with the suggestion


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
       MAX(le.is_active) AS is_active, SUM(s.qty) AS qty
  FROM {S}.stock s
  JOIN {S}.location_effective le ON le.id = s.location_id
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


def empty_places(c, wh):
    """Active shelf places of the warehouse with no goods (neither loose nor on a tag). Two plain reads and the difference
    in Python (review v19 T3): MariaDB evaluated NOT EXISTS over the view for every place — 90 s at 14 000 places."""
    p = {"w": wh}
    used = set(c.column(f"""
SELECT DISTINCT COALESCE(t.parent_id, t.id) FROM {S}.stock s JOIN {S}.location t ON t.id = s.location_id
 WHERE s.warehouse_id = %(w)s AND s.qty > 0""", p))
    return [r for r in c.all(f"""
SELECT id AS location_id, code AS location_code, walk_seq, is_active, zone_id, space_id, node_id, x, y, z
  FROM {S}.location WHERE warehouse_id = %(w)s AND kind IN ('storage', 'pick')""", p)
            if r.is_active and r.location_id not in used]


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
        self.by_prefix = {}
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


WAY_CANDIDATES = 30         # empty places of a building compared by the way of the space model (pre-chosen by the code)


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
    over the whole warehouse is only the last resort (no building known)."""

    def __init__(self, empty, m, modes):
        self.m, self.modes = m, modes
        self.rows = {e.location_id: e for e in empty}
        self.loc = {e.location_id: _route_loc(e) for e in empty}
        groups = {}
        for e in empty:
            groups.setdefault(_building(m, self.loc[e.location_id]), []).append(e)
        self.by_building = {b: EmptyIndex(v) for b, v in groups.items()}
        self._anywhere = None if len(groups) > 1 else next(iter(self.by_building.values()), EmptyIndex([]))
        self._lock = threading.Lock()

    @property
    def anywhere(self):
        with self._lock:                                     # shared by the readers of one moment (empties())
            if self._anywhere is None:
                self._anywhere = EmptyIndex(list(self.rows.values()))
            return self._anywhere

    def _best(self, anchors, cands):
        codes = [a["code"] for a in anchors]

        def key(e):
            pre = -max(_common(x, e.location_code) for x in codes)
            if self.m is None:
                return (pre, *_walk(e))
            costs = [self.m.cost(a, self.loc[e.location_id], self.modes) for a in anchors]
            way = min((x[0] for x in costs if x is not None), default=INF)
            return (way, pre, *_walk(e))
        return min(cands, key=key) if cands else None

    def nearest(self, src, places, taken):
        """src = the source (route location) or None; places = the item's places (route locations)."""
        tiers = []
        if src is not None:
            b = _building(self.m, src)
            tiers.append(([b], [p for p in places if _building(self.m, p) == b] or [src]))
        tiers.append((list(dict.fromkeys(_building(self.m, p) for p in places)), places))
        for buildings, anchors in tiers:
            codes, idx = [a["code"] for a in anchors], [self.by_building[b] for b in buildings if b in self.by_building]
            if self.m is None:                               # the nearest by the code in each building
                cands = [e for e in (i.nearest(codes, taken) for i in idx) if e is not None]
            else:                                            # pre-chosen by the code, then the way decides
                cands = [e for i in idx for e in i.candidates(codes, taken, WAY_CANDIDATES)]
            got = self._best(anchors, cands)
            if got is not None:
                return got
        return self.anywhere.nearest([p["code"] for p in places], taken)


EMPTY_TTL_S = 5             # how long the empty places of a warehouse are shared by the readers (review v19 #2 A4)
_EMPTIES, _EMPTIES_LOCK, _BUILDING = {}, threading.Lock(), {}


def _mark(c, wh):
    """What changes when a place gets or loses goods or a shelf place comes or goes: the last movement, the last stock
    row, the active places of the warehouse (count and the last id)."""
    db = {"postgresql": "current_database()", "mariadb": "DATABASE()"}.get(c.dialect, "DB_NAME()")
    r = c.one(f"""
SELECT {db} AS d, (SELECT MAX(id) FROM {S}.stock_movement) AS m, (SELECT MAX(id) FROM {S}.stock) AS s,
       (SELECT COUNT(*) FROM {S}.location WHERE warehouse_id = %(w)s AND is_active = %(t)s) AS n,
       (SELECT MAX(id) FROM {S}.location WHERE warehouse_id = %(w)s) AS l""", {"w": wh, "t": True})
    return r.d, (r.m, r.s, r.n, r.l)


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


def _from_source(m, modes, src, loc):
    """How far a place of the item is from where its goods come from (review v19 M1): the same building (zone) first,
    then the way by the space model — without it the common prefix of the codes and the distance in the walk order."""
    same = 0 if _building(m, src) == _building(m, loc) else 1
    if m is not None:
        cost = m.cost(src, loc, modes)
        return same, cost[0] if cost is not None else INF, 0
    walk = INF if src["walk_seq"] is None or loc["walk_seq"] is None else abs(src["walk_seq"] - loc["walk_seq"])
    return same, -_common(src["code"], loc["code"]), walk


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
    many = [(it, src) for it, src in keys if src is not None and len(places.get(it, ())) > 1]
    # review v19 #2 A7: an item without a free place of its own gets an empty place by the source and its buildings
    empty = [(it, src) for it, src in keys if not places.get(it) and near.get(it)]
    order, m, modes, locs = {}, None, None, {}
    if many or empty:
        m = route_mod.model(c, wh)
        modes = route_mod.modes_of(m, None)
        locs = route_mod.locations(c, [x.location_id for it, _ in many for x in places[it]]
                                   + [x.location_id for it, _ in empty for x in near[it]]
                                   + [s for _, s in many + empty if s is not None])
        for item, source in many:
            src = locs.get(source)
            if src is not None:
                order[(item, source)] = sorted(places[item], key=lambda r: (
                    *_from_source(m, modes, src, locs[r.location_id]), -r.qty, *_walk(r)))
    mine = {it: lo for lo, it in held.items()}
    index, taken, out, chosen = None, set(), {}, {}
    for key in keys:
        item = key[0]
        pl = order.get(key) or places.get(item, [])
        loc, rule = (pl[0], "same_item") if pl else (None, None)
        if loc is None and item in chosen:
            loc, rule = index.rows[chosen[item]], "empty_near"
        elif loc is None and near.get(item):
            if index is None:
                index = empties(c, wh, m, modes)
            # an empty place marked full for the item (it does not fit there) is not suggested to it again; one held
            # for another item is not suggested either
            no = taken | skip | {lo for lo, it in held.items() if it != item} | {
                lo for (lo, it), q in full.items() if it == item and q == 0}
            loc = index.rows.get(mine.get(item)) if mine.get(item) not in no else None
            loc = loc or index.nearest(locs.get(key[1]) if key[1] is not None else None,
                                       [locs[x.location_id] for x in near[item] if x.location_id in locs], no)
            if loc is not None:
                rule = "empty_near"
                taken.add(loc.location_id)
                chosen[item] = loc.location_id
        out[key] = {"location_id": loc.location_id if loc else None,
                     "location_code": loc.location_code if loc else None, "rule": rule,
                     "walk": _walk(loc) if loc else None,
                     "others": [{"location_id": x.location_id, "location_code": x.location_code, "qty": str(x.qty)}
                                for x in pl[1:1 + ALTERNATIVES]]}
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
    return {**got, "location_id": None, "location_code": None, "rule": None, "walk": None, "held": False}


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
