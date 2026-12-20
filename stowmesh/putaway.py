"""Directed putaway with a cart (Z91): goods from the ramp onto a cart, a route of stops and unloading at the stops.

Loading is a move from a receiving location onto a cart (loose stock, or a whole tag); the cart is then in putaway
(putaway_cart) and no picking run may take it until it is empty. The place of a stop is chosen only when the route is
read (places change meanwhile): where the item already lies — the most of it, a tie by the route; a place the worker
marked full for the item (mark_full) is skipped until goods of the item leave it. When all its places are full, the
empty place nearest to them by the location code (the longest common prefix — warehouse, block, aisle, section are the
code's own prefix in most warehouses; a tie by the route), each empty place to one stop of the cart. An item lying
nowhere has no suggestion and the worker scans a place (also a place with other items: mixed places are common).
The stops are in route order (route.sequence, without a space model walk_seq).
"""
from decimal import Decimal

from . import route as route_mod
from .core import S, DomainError, Msg, effective, find_tag, in_list, insert, lock, one, parse_tag, quantity
from .stockops import move_tag, put, release_cart

COMMANDS = ("load_cart", "load_receipt_to_cart", "unload_cart", "mark_full")

LIVE_RUN = "('open', 'assigned', 'in_progress')"
ALTERNATIVES = 3            # other places where the item lies, shown with a stop
REASONS = ("full", "other")


def _cart(c, ctx, cart_location_id, wh):
    """The cart locked, in putaway of this person (a colleague may take it over)."""
    cart = lock(c, "location", cart_location_id, Msg("Cart"))
    if cart.kind != "cart" or not cart.is_active or cart.warehouse_id != wh:
        raise DomainError("bad_cart", "{code} is not a cart of this warehouse", code=cart.code)
    if c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE cart_location_id = %(l)s AND status IN {LIVE_RUN}",
                {"l": cart.id}):
        raise DomainError("cart_busy", "Cart {code} has a picking run in progress", code=cart.code)
    who = c.scalar(f"SELECT user_id FROM {S}.putaway_cart WHERE cart_location_id = %(l)s", {"l": cart.id})
    if who is None:
        insert(c, "putaway_cart", dict(cart_location_id=cart.id, warehouse_id=wh, user_id=ctx.user_id),
               returning=False)
    elif who != ctx.user_id:
        c.execute(f"UPDATE {S}.putaway_cart SET user_id = %(u)s WHERE cart_location_id = %(l)s",
                  {"u": ctx.user_id, "l": cart.id})
    return cart


def _from_ramp(c, location_id):
    eff = effective(c, location_id)
    if eff.effective_kind != "receiving":
        raise DomainError("not_on_ramp", "{code} is not the ramp — only goods from the ramp go onto a cart",
                          code=eff.effective_code)
    return eff


def load_cart(c, ctx, *, cart_location_id, stock_id=None, qty=None, tag_code=None, entry_method="scan"):
    """Goods from the ramp onto a cart for putaway: qty of a stock row (also out of a tag), or a whole tag."""
    if tag_code:
        code = parse_tag(c, tag_code)
        tag = find_tag(c, code)
        if tag is None:
            raise DomainError("not_found", "Tag {code} is not in the system", code=code)
        _from_ramp(c, tag.id)
        cart = _cart(c, ctx, cart_location_id, tag.warehouse_id)
        move_tag(c, ctx, tag_code=code, to_location_id=cart.id, cart_ok=True)
        return {"cart_location_id": cart.id, "tag_code": code}
    if stock_id is None or qty is None:
        raise DomainError("bad_source", "Give the stock and the quantity, or a tag")
    s = one(c, f"SELECT warehouse_id, location_id FROM {S}.stock WHERE id = %(s)s", {"s": stock_id},
            Msg("Stock {id}", id=stock_id))
    if s.location_id is None:
        raise DomainError("bad_source", "The stock is not on a location")
    _from_ramp(c, s.location_id)
    cart = _cart(c, ctx, cart_location_id, s.warehouse_id)
    out = put(c, ctx, stock_id=stock_id, qty=qty, to_location_id=cart.id, entry_method=entry_method, cart_ok=True,
              kind="putaway")
    return {"cart_location_id": cart.id, "qty": out["qty"], "to_stock_id": out["to_stock_id"]}


def load_receipt_to_cart(c, ctx, *, cart_location_id, order_id):
    """Everything of a receipt lying on the ramp onto a cart: loose goods and whole tags with goods of the receipt."""
    o = one(c, f"SELECT warehouse_id FROM {S}.inbound_order WHERE id = %(o)s", {"o": order_id},
            Msg("Receipt {id}", id=order_id))
    cart = _cart(c, ctx, cart_location_id, o.warehouse_id)
    rows = c.all(f"""
SELECT s.id, s.qty - s.allocated_qty AS free, l.kind, l.code
  FROM {S}.stock s
  JOIN {S}.lot lt ON lt.id = s.lot_id
  JOIN {S}.inbound_line il ON il.id = lt.inbound_line_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE il.order_id = %(o)s AND s.qty > s.allocated_qty AND COALESCE(pl.kind, l.kind) = 'receiving'
 ORDER BY s.id""", {"o": order_id})
    if not rows:
        raise DomainError("nothing_on_ramp", "Nothing of the receipt lies on the ramp")
    qty, tags = Decimal(0), []
    for r in rows:
        if r.kind == "tag":
            if r.code not in tags:
                move_tag(c, ctx, tag_code=r.code, to_location_id=cart.id, cart_ok=True)
                tags.append(r.code)
        else:
            put(c, ctx, stock_id=r.id, qty=r.free, to_location_id=cart.id, cart_ok=True, kind="putaway")
        qty += r.free
    return {"cart_location_id": cart.id, "qty": qty, "tags": tags}


def unload_cart(c, ctx, *, cart_location_id, item_id, qty, location_id=None, tag_code=None, reason=None,
                entry_method="scan"):
    """A stop: qty of the item from the cart (loose goods, oldest lots first) onto a place or into a tag on it.
    reason = why not the suggested place (full / other); the place stays the one scanned."""
    if reason is not None and reason not in REASONS:
        raise DomainError("bad_reason", "Unknown reason {reason}", reason=reason)
    q = quantity(qty)
    wh = c.scalar(f"SELECT warehouse_id FROM {S}.location WHERE id = %(l)s", {"l": cart_location_id})
    cart = _cart(c, ctx, cart_location_id, wh)
    rows = c.all(f"""
SELECT s.id, s.qty - s.allocated_qty AS free
  FROM {S}.stock s JOIN {S}.lot lt ON lt.id = s.lot_id
 WHERE s.location_id = %(l)s AND s.item_id = %(i)s AND s.qty > s.allocated_qty
 ORDER BY lt.fifo_date, lt.id, s.id""", {"l": cart.id, "i": item_id})
    have = sum((r.free for r in rows), Decimal(0))
    if q > have:
        raise DomainError("insufficient_stock", "The cart has {have}, not {q}", have=have, q=q,
                          data={"available": str(have)})
    left, out = q, None
    for r in rows:
        if left <= 0:
            break
        x = min(left, r.free)
        out = put(c, ctx, stock_id=r.id, qty=x, to_location_id=location_id, tag_code=tag_code, reason=reason,
                  entry_method=entry_method, kind="putaway")
        left -= x
    release_cart(c, cart.id)
    return {"cart_location_id": cart.id, "item_id": item_id, "qty": q, "to_location_id": out["to_location_id"]}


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

def cart_goods(c, cart_id):
    """What lies on a cart: loose goods by item and tags (a tag = one stop, moved whole)."""
    loose = c.all(f"""
SELECT s.item_id, i.sku, i.name AS item_name, i.uom, SUM(s.qty - s.allocated_qty) AS qty
  FROM {S}.stock s JOIN {S}.item i ON i.id = s.item_id
 WHERE s.location_id = %(l)s AND s.qty > s.allocated_qty
 GROUP BY s.item_id, i.sku, i.name, i.uom""", {"l": cart_id})
    tags = c.all(f"""
SELECT t.code AS tag_code, s.item_id, i.sku, i.name AS item_name, i.uom, SUM(s.qty) AS qty
  FROM {S}.location t JOIN {S}.stock s ON s.location_id = t.id JOIN {S}.item i ON i.id = s.item_id
 WHERE t.parent_id = %(l)s AND t.kind = 'tag' AND s.qty > 0
 GROUP BY t.code, s.item_id, i.sku, i.name, i.uom""", {"l": cart_id})
    return loose, tags


def places_of(c, wh, item_ids):
    """({item: [places]} where the item lies on a shelf, best first — a place marked full (and not emptied since) is
    left out; {item: [codes of all its places]} incl. the full ones, for finding an empty place near them;
    {(place, item): qty at the mark} of the marks)."""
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
        if not r.is_active or (mark is not None and r.qty >= mark):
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


def route(c, cart_id):
    """Stops of a cart in route order: item (or tag), quantity, the suggested place and other places of the item."""
    cart = one(c, f"SELECT id, code, warehouse_id, kind FROM {S}.location WHERE id = %(l)s", {"l": cart_id}, Msg("Cart"))
    loose, tags = cart_goods(c, cart.id)
    places, near, full = places_of(c, cart.warehouse_id, sorted({r.item_id for r in loose} | {r.item_id for r in tags}))
    empty = None
    taken = set()                       # an empty place is suggested to one stop of the cart only
    stops = []
    for r in list(loose) + list(tags):
        pl = places.get(r.item_id, [])
        loc, rule = (pl[0], "same_item") if pl else (None, None)
        if loc is None and near.get(r.item_id):
            if empty is None:
                empty = empty_places(c, cart.warehouse_id)
            # an empty place marked full for the item (it does not fit there) is not suggested to it again
            skip = taken | {lo for (lo, it), q in full.items() if it == r.item_id and q == 0}
            loc = nearest_empty(empty, near[r.item_id], skip)
            if loc is not None:
                rule = "empty_near"
                taken.add(loc.location_id)
        stops.append({"item_id": r.item_id, "sku": r.sku, "item_name": r.item_name, "uom": r.uom, "qty": str(r.qty),
                      "tag_code": getattr(r, "tag_code", None),
                      "location_id": loc.location_id if loc else None,
                      "location_code": loc.location_code if loc else None,
                      "rule": rule,
                      "others": [{"location_id": x.location_id, "location_code": x.location_code, "qty": str(x.qty)}
                                 for x in pl[1:1 + ALTERNATIVES]]})
    order = route_mod.sequence(c, cart.warehouse_id, [s["location_id"] for s in stops if s["location_id"]])[0]
    pos = {loc: i for i, loc in enumerate(order)}
    stops.sort(key=lambda s: (s["location_id"] is None, pos.get(s["location_id"], 0), s["sku"], s["tag_code"] or ""))
    for n, s in enumerate(stops, 1):
        s["seq"] = n
    who = c.one(f"SELECT pc.user_id, u.display_name, pc.started_at FROM {S}.putaway_cart pc "
                f"JOIN {S}.app_user u ON u.id = pc.user_id WHERE pc.cart_location_id = %(l)s", {"l": cart.id})
    return {"cart_location_id": cart.id, "cart_code": cart.code, "warehouse_id": cart.warehouse_id,
            "user_id": who.user_id if who and stops else None,
            "user_name": who.display_name if who and stops else None, "stops": stops}


def carts(c, wh=None):
    """Carts in putaway that still carry goods (the overview "on carts")."""
    p, where = {}, ""
    if wh is not None:
        where, p["w"] = "AND pc.warehouse_id = %(w)s", wh
    return c.all(f"""
SELECT pc.cart_location_id, l.code AS cart_code, pc.warehouse_id, pc.user_id, u.display_name AS user_name,
       pc.started_at, COUNT(DISTINCT s.item_id) AS items
  FROM {S}.putaway_cart pc
  JOIN {S}.location l ON l.id = pc.cart_location_id
  JOIN {S}.app_user u ON u.id = pc.user_id
  JOIN {S}.location_effective le ON le.effective_id = pc.cart_location_id
  JOIN {S}.stock s ON s.location_id = le.id AND s.qty > 0
 WHERE 1 = 1 {where}
 GROUP BY pc.cart_location_id, l.code, pc.warehouse_id, pc.user_id, u.display_name, pc.started_at
 ORDER BY pc.started_at, l.code""", p)
