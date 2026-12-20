"""Putaway, move, tags (printing, marking, moving a tag) and the opening balance (4.2, 4.9, 4.12; Z10, Z26, Z31)."""
import re
from decimal import Decimal

from .core import (PICKABLE, S, DomainError, Msg, Replan, Retry, add_replan, add_stock, effective, find_stock, find_tag,
                   goods_target, in_list, insert, normalize_code,
                   lock, lock_ids, lock_stock, move, one, open_writeoff, parse_tag, quantity, repoint_allocation, require_role,
                   setting, signal, tag_code, take_stock, update)

COMMANDS = ("putaway", "print_tags", "import_tags", "tag_move", "opening")

_LOC_CODE = re.compile(r"[A-Z0-9-]{1,20}")         # location_ck1 / tag_import_ck1
_TAG_FORM = re.compile(r"TG[0-9]{10}")             # own tags — a foreign code must not have this shape


def _target_tag(c, code, item_id, parent_id, wh):
    """An existing or new tag (the first scan creates it under the parent)."""
    code = parse_tag(c, code)
    tag = find_tag(c, code)
    if tag is None:
        parent = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": parent_id}, Msg("Location"))
        if parent.kind == "tag":
            raise DomainError("bad_location", "A tag cannot be in a tag")
        tid = insert(c, "location", dict(warehouse_id=wh, code=code, kind="tag", parent_id=parent.id,
                                         parent_kind=parent.kind, tag_item_id=item_id))
        return one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": tid}, Msg("Tag"))
    if tag.tag_item_id != item_id:
        raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code)
    goods_target(c, tag, wh)            # U15: an existing tag may be elsewhere than the scanned location
    return tag


def putaway(c, ctx, *, stock_id, qty, to_location_id=None, reason=None, task_id=None, tag_code=None,
            entry_method="scan"):
    """A stock move (putaway from receiving, move; reason optional — Z10). tag_code = into a tag:
    marking unmarked stock (E11) — allocations on the moved part go with it automatically."""
    return put(c, ctx, stock_id=stock_id, qty=qty, to_location_id=to_location_id, reason=reason, task_id=task_id,
               tag_code=tag_code, entry_method=entry_method)


def release_cart(c, cart_id):
    """Z91: an emptied cart is no longer in putaway. The caller holds the lock of the cart (load_cart, unload_cart,
    start_run); an emptying by another movement leaves the row until then — reads show only carts with goods."""
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.stock s JOIN {S}.location_effective le ON le.id = s.location_id "
                    "WHERE le.effective_id = %(l)s AND s.qty > 0", {"l": cart_id}):
        c.execute(f"DELETE FROM {S}.putaway_cart WHERE cart_location_id = %(l)s", {"l": cart_id})


def put(c, ctx, *, stock_id, qty, to_location_id=None, reason=None, task_id=None, tag_code=None, entry_method="scan",
        cart_ok=False, kind=None):
    """putaway; cart_ok = loading a cart for putaway (Z91), kind = the kind of the movement instead of the derived one."""
    q = quantity(qty)
    src0 = one(c, f"SELECT * FROM {S}.stock WHERE id = %(id)s", {"id": stock_id}, Msg("Stock {id}", id=stock_id))
    if src0.location_id is None:
        raise DomainError("bad_source", "The stock is not on a location")
    src_eff = effective(c, src0.location_id)
    if tag_code:
        parent = to_location_id if to_location_id is not None else src_eff.effective_id
        tgt_loc = _target_tag(c, tag_code, src0.item_id, parent, src0.warehouse_id)
    else:
        if to_location_id is None:
            raise DomainError("bad_location", "The move target is missing")
        tgt_loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, Msg("Location"))
        if tgt_loc.kind == "tag" and tgt_loc.tag_item_id != src0.item_id:
            raise DomainError("wrong_item", "Tag {code} belongs to another item", code=tgt_loc.code)
    if tgt_loc.id == src0.location_id:
        raise DomainError("bad_location", "The target is the same location")
    if src_eff.effective_kind == "loan":                                # Z64: only lending and returning
        raise DomainError("bad_location", "Goods move to and from a loan location only by lending and returning")
    tgt_eff = goods_target(c, tgt_loc, src0.warehouse_id, cart_ok=cart_ok)   # M3: cart and loans too
    tagging = tgt_loc.kind == "tag" and tgt_eff.effective_id == src_eff.effective_id

    # E11: when marking on the same location the allocated part may go too — the allocations are locked before the stock
    allocs = []
    if tagging and q > src0.qty - src0.allocated_qty:
        allocs = list(lock_ids(c, "allocation", c.column(
            f"SELECT id FROM {S}.allocation WHERE stock_id = %(s)s AND status = 'open' ORDER BY id",
            {"s": src0.id})).values())
    tgt = find_stock(c, src0.lot_id, tgt_loc.id, None, src0.hold_code)
    # M2: a pending shortage write-off (count) belongs to the goods of this location — by a move it would be lost and goods
    # would appear that do not physically exist. The write-off applies to all rows of the item on the location, so all are locked.
    wo = open_writeoff(c, src0.location_id, src0.item_id)
    here = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                    {"l": src0.location_id, "i": src0.item_id}) if wo > 0 else []
    rows = lock_stock(c, [src0.id] + here + ([tgt] if tgt else []))
    src = rows[src0.id]
    free = src.qty - src.allocated_qty
    if wo > 0:
        free = min(free, max(sum(rows[i].qty - rows[i].allocated_qty for i in here) - wo, Decimal(0)))
        if q > free:
            raise DomainError("insufficient_stock", "The location has {free} free, not {q} — a shortage write-off of {wo} "
                              "from a count is pending", free=free, q=q, wo=wo, data={"available": free, "writeoff": wo})
    if q > src.qty or (q > free and not tagging):
        raise DomainError("insufficient_stock", "The location has {have} free, not {q}", have=free, q=q)
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, location_id=tgt_loc.id,
                      hold=src.hold_code)
    need = q - free if q > free else Decimal(0)
    moved = []
    for a in allocs:
        if need <= 0:
            break
        x = min(need, a.qty - a.picked_qty - a.short_qty)
        if x > 0:
            moved.append(repoint_allocation(c, ctx, a, to_id, x))
            need -= x
    if need > 0:                            # K26: allocations read without a lock changed meanwhile — again
        raise Retry()
    take_stock(c, src.id, q)
    kind = kind or ("tag" if tagging else ("putaway" if reason is None and task_id is None else "move"))
    move(c, ctx, kind, src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_location_id=tgt_loc.id, from_hold=src.hold_code, to_hold=src.hold_code,
         reason_code=(reason or None) and str(reason)[:20], task_id=task_id, stock_from_id=src.id, stock_to_id=to_id,
         entry_method=entry_method)
    if entry_method == "manual":
        signal(c, ctx, src.warehouse_id, tgt_eff.effective_id, src.item_id, "manual_entry", note="putaway")
    refilled = []
    if (src.hold_code is None and tgt_eff.effective_kind in ("storage", "pick")
            and src_eff.effective_kind not in ("storage", "pick")):        # P4: goods put away can be allocated
        from .outbound import refill_short
        refilled = refill_short(c, ctx, src.warehouse_id, [src.item_id])
    return {"from_stock_id": src.id, "to_stock_id": to_id, "to_location_id": tgt_loc.id, "qty": q,
            "moved_allocations": moved, "refilled": refilled}


def print_tags(c, ctx, *, warehouse_id, count):
    """Z31 (reviewer 1): codes only from one number series, every series written — two stations never get the same code.
    The device in the print record is the one the command came from (K24), not a value from the request body."""
    n = int(count)
    if not 1 <= n <= 1000:
        raise DomainError("bad_qty", "1 to 1000 tags at once")
    nxt = "SELECT nextval('stowmesh.tag_code_seq')" if c.dialect == "postgresql" else \
        "SELECT NEXT VALUE FOR stowmesh.tag_code_seq"
    nums = sorted(int(c.scalar(nxt)) for _ in range(n))
    runs, start, prev = [], nums[0], nums[0]
    for x in nums[1:]:
        if x != prev + 1:
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    for a, b in runs:
        insert(c, "tag_print", dict(warehouse_id=warehouse_id, first_no=a, last_no=b, printed_by=ctx.user_id,
                                    device_id=ctx.device_id))
    return {"codes": [tag_code(x) for x in nums]}


def import_tags(c, ctx, *, codes, source):
    """Z72: adopting label codes already stuck on goods from the original system — they are valid as tags from now on
    (the first scan or the opening balance creates them). All or nothing: a code of the shape TG…, outside the characters of a
    location code, or equal to a location, barcode or SKU of an item is refused (a scan would not be unambiguous).
    A code adopted earlier is skipped."""
    require_role(c, ctx, "office", "admin")
    return take_over_codes(c, ctx, codes, source)


def take_over_codes(c, ctx, codes, source):
    """import_tags without a role check (also called by the register of issued tags, Z82)."""
    src = str(source or "").strip()
    if not 1 <= len(src) <= 40:
        raise DomainError("bad_payload", "The code source has 1 to 40 characters")
    if isinstance(codes, (str, bytes)) or not codes:
        raise DomainError("bad_payload", "The codes are a non-empty list")
    wanted = list(dict.fromkeys(normalize_code(x) for x in codes))
    bad = [x for x in wanted if not _LOC_CODE.fullmatch(x) or _TAG_FORM.fullmatch(x)]
    if bad:
        raise DomainError("bad_tag", "A label code has 1 to 20 characters A–Z, 0–9, '-' and not the shape TG…: {codes}",
                          codes=", ".join(bad[:20]), data={"codes": bad})
    p = {}
    lst = in_list("k", wanted, p)
    clash = set()
    for sql in (f"SELECT code FROM {S}.location WHERE kind <> 'tag' AND code IN ({lst})",
                f"SELECT barcode FROM {S}.item_barcode WHERE barcode IN ({lst})",
                f"SELECT sku FROM {S}.item WHERE sku IN ({lst})"):
        clash.update(c.column(sql, p))
    if clash:
        clash = sorted(clash)
        raise DomainError("duplicate_doc", "The code is already a location, barcode or SKU: {codes}",
                          codes=", ".join(clash[:20]), data={"codes": clash})
    have = set(c.column(f"SELECT code FROM {S}.tag_import WHERE code IN ({lst})", p))
    added = [x for x in wanted if x not in have]
    for x in added:
        insert(c, "tag_import", dict(code=x, source=src, imported_by=ctx.user_id), returning=False)
    return {"imported": len(added), "skipped": sorted(have)}


def tag_move(c, ctx, *, tag_code, to_location_id, reason=None, count_location_id=None):
    """Moving a whole tag: changes only its parent; neither stock nor allocations change (Z29, Z31).
    A move to a location that is not picked from is allowed and the allocations are replanned (E2)."""
    return move_tag(c, ctx, tag_code=tag_code, to_location_id=to_location_id, reason=reason,
                    count_location_id=count_location_id)


def move_tag(c, ctx, *, tag_code, to_location_id, reason=None, count_location_id=None, cart_ok=False):
    """tag_move; cart_ok = onto a cart for putaway (Z91)."""
    code = parse_tag(c, tag_code)
    t0 = find_tag(c, code)
    if t0 is None:
        raise DomainError("not_found", "Tag {code} is not in the system", code=code)
    tag = lock(c, "location", t0.id, Msg("Tag"))
    dest = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, Msg("Location"))
    if dest.kind == "tag":
        raise DomainError("bad_location", "The tag cannot be moved to {code}", code=dest.code)
    goods_target(c, dest, tag.warehouse_id, cart_ok=cart_ok)
    if dest.id == tag.parent_id:
        return {"tag_id": tag.id, "moved": False}
    frm = tag.parent_id
    update(c, "location", tag.id, {"parent_id": dest.id, "parent_kind": dest.kind})
    insert(c, "tag_move", dict(warehouse_id=tag.warehouse_id, tag_id=tag.id, from_parent_id=frm, to_parent_id=dest.id,
                               count_location_id=count_location_id, reason=reason, user_id=ctx.user_id,
                               device_id=ctx.device_id, session_id=ctx.session_id,
                               client_step_id=ctx.client_step_id))
    replans = []
    if dest.kind not in PICKABLE:
        for a in c.all(f"SELECT a.id, a.item_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                       "WHERE s.location_id = %(t)s AND a.status = 'open' ORDER BY a.id", {"t": tag.id}):
            rid = add_replan(c, ctx, Replan(tag.warehouse_id, tag.id, a.item_id, a.id, "tag_moved"))
            if rid:
                replans.append(rid)
    refilled = []
    if dest.kind in PICKABLE and tag.parent_kind not in PICKABLE:     # M11: from receiving to a shelf like putaway (P4)
        items = c.column(f"SELECT DISTINCT item_id FROM {S}.stock WHERE location_id = %(t)s AND hold_code IS NULL "
                         "AND qty > allocated_qty", {"t": tag.id})
        if items:
            from .outbound import refill_short
            refilled = refill_short(c, ctx, tag.warehouse_id, items)
    return {"tag_id": tag.id, "moved": True, "from": frm, "to": dest.id, "replans": replans, "refilled": refilled}


def opening(c, ctx, *, location_id, item_id, qty, migration_id, tag_code=None, best_before=None):
    """Z26: the opening balance when converting from the original system — only before operation is switched on; creates no difference or message.
    best_before = use-by date of the converted lot (P1)."""
    q = quantity(qty)
    loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, Msg("Location"))
    goods_target(c, loc, loc.warehouse_id)       # M3: not loans (lending comes later) nor a cart
    if setting(c, loc.warehouse_id, "live") == "1":
        raise DomainError("live", "Operation is switched on — the opening balance can no longer be written")
    target = loc
    if tag_code:
        target = _target_tag(c, tag_code, item_id, loc.id, loc.warehouse_id)
    lot_id = insert(c, "lot", dict(item_id=item_id, best_before=best_before))
    sid = add_stock(c, ctx, loc.warehouse_id, item_id, lot_id, q, location_id=target.id)
    move(c, ctx, "opening", loc.warehouse_id, item_id, lot_id, q, to_location_id=target.id, stock_to_id=sid,
         migration_id=migration_id)
    return {"stock_id": sid, "lot_id": lot_id, "location_id": target.id}
