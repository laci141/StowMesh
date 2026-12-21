"""Suggested places for a move (Z91, Z92): where goods from the ramp, a cart or a place should go.

A cart is an ordinary location of a move (Z92): goods go onto it and off it by the move (putaway / tag_move) like
between any two places; only the cart of a live picking run takes goods by collection alone. The place of an item is
chosen only when it is read (places change meanwhile): where the item already lies — the most of it, a tie by the
route; a place the worker marked full for the item (mark_full) is skipped until goods of the item leave it. When all
its places are full, the empty place nearest to them by the location code (the longest common prefix — warehouse,
block, aisle, section are the code's own prefix in most warehouses; a tie by the route), each empty place to one item.
An item lying nowhere has no suggestion and the worker scans a place (also a place with other items: mixed places are
common). The rows of a source are in the route order of their suggested places (route.sequence, without a space
model walk_seq).
"""
from . import route as route_mod
from .core import S, effective, in_list, insert, one, receipt_location_id, Msg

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
    the source and the receipt location (exclude) are left out; {item: [codes of all its places]} incl. the full ones, for finding an empty
    place near them; {(place, item): qty at the mark} of the marks)."""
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
        near.setdefault(r.item_id, []).append(r.location_code)
        mark = full.get((r.location_id, r.item_id))
        if not r.is_active or r.location_id in exclude or (mark is not None and r.qty >= mark):
            continue
        out.setdefault(r.item_id, []).append(r)
    for v in out.values():
        v.sort(key=lambda r: (-r.qty, r.walk_seq is None, r.walk_seq or 0, r.location_code))
    return out, near, full


def empty_places(c, wh):
    """Active shelf places of the warehouse with no goods (neither loose nor on a tag)."""
    return c.all(f"""
SELECT le.id AS location_id, le.code AS location_code, le.walk_seq
  FROM {S}.location_effective le
 WHERE le.warehouse_id = %(w)s AND le.id = le.effective_id AND le.effective_kind IN ('storage', 'pick')
   AND le.is_active = 1
   AND NOT EXISTS (SELECT 1 FROM {S}.stock s JOIN {S}.location_effective x ON x.id = s.location_id
                    WHERE x.effective_id = le.id AND s.qty > 0)""", {"w": wh})


def _common(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def nearest_empty(empty, near_codes, taken):
    """The empty place closest to the item's places by the location code (warehouse → block → aisle → section is the
    code's own prefix): the longest common prefix, a tie by the route and the code."""
    best, key = None, None
    for e in empty:
        if e.location_id in taken:
            continue
        k = (-max(_common(e.location_code, n) for n in near_codes), e.walk_seq is None, e.walk_seq or 0,
             e.location_code)
        if key is None or k < key:
            best, key = e, k
    return best


def suggest(c, wh, item_ids, exclude=None):
    """{item: {location_id, location_code, rule, others}} — the suggested place of each item (rule same_item /
    empty_near; None = no suggestion, the worker scans a place) and other places where it lies. An empty place is
    suggested to one item only. exclude = the source location (goods do not go back where they lie); the receipt
    location (setting receipt_location) is a ramp, never a suggestion, even when it is a shelf place."""
    items = sorted(set(item_ids))
    skip = {exclude, receipt_location_id(c, wh)} - {None}
    places, near, full = places_of(c, wh, items, skip)
    empty, taken, out = None, set(), {}
    for item in items:
        pl = places.get(item, [])
        loc, rule = (pl[0], "same_item") if pl else (None, None)
        if loc is None and near.get(item):
            if empty is None:
                empty = [e for e in empty_places(c, wh) if e.location_id not in skip]
            # an empty place marked full for the item (it does not fit there) is not suggested to it again
            skip = taken | {lo for (lo, it), q in full.items() if it == item and q == 0}
            loc = nearest_empty(empty, near[item], skip)
            if loc is not None:
                rule = "empty_near"
                taken.add(loc.location_id)
        out[item] = {"location_id": loc.location_id if loc else None,
                     "location_code": loc.location_code if loc else None, "rule": rule,
                     "others": [{"location_id": x.location_id, "location_code": x.location_code, "qty": str(x.qty)}
                                for x in pl[1:1 + ALTERNATIVES]]}
    return out


def route_order(c, wh, location_ids):
    """{location: position} in the route order (a stop without a place goes last)."""
    order = route_mod.sequence(c, wh, [x for x in location_ids if x is not None])[0]
    return {loc: i for i, loc in enumerate(order)}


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
