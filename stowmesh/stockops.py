"""Putaway, move, tags (printing, marking, moving a tag) and the opening balance (4.2, 4.9, 4.12; Z10, Z26, Z31)."""
import re
from decimal import Decimal

from .core import (NOW, PICKABLE, S, DomainError, Msg, Replan, Retry, add_replan, add_stock, effective, find_stock, find_tag,
                   goods_target, in_list, insert, normalize_code, receipt_location_id,
                   lock, lock_ids, lock_stock, locked, move, note_moved, one, open_writeoff, parse_tag, quantity, refuse_waiting_tag,
                   repoint_allocation, require_role,
                   setting, signal, tag_code, take_stock, update)
from .putaway import release_reserve

COMMANDS = ("putaway", "print_tags", "import_tags", "undo_tag_adoption", "tag_move", "opening",
            "undo_opening")

_LOC_CODE = re.compile(r"[A-Z0-9-]{1,20}")         # location_ck1 / tag_import_ck1
_TAG_FORM = re.compile(r"TG[0-9]{10}")             # own tags — a foreign code must not have this shape


def _free_undone(c, ctx, tag):
    """Review v22 A23: a row of the opening balance had the wrong item and was taken back, but its label stayed bound to
    that item. A tag with nothing in it and no movement but the opening balance gives its code up; its history stays under
    another code. Returns whether it did."""
    tag = lock(c, "location", tag.id, Msg("Tag"))
    if c.scalar(f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {S}.stock WHERE location_id = %(t)s AND qty > 0) "
                f"OR EXISTS (SELECT 1 FROM {S}.stock_movement WHERE (from_location_id = %(t)s OR to_location_id = %(t)s) "
                "AND kind <> 'opening') THEN 1 ELSE 0 END", {"t": tag.id}):
        return False
    code = f"UNDONE-{tag.id}"
    insert(c, "tag_import", dict(code=code, source="undo_opening", imported_by=ctx.user_id), returning=False)
    update(c, "location", tag.id, {"code": code, "is_active": False})
    return True


def _target_tag(c, ctx, code, item_id, parent_id, wh, adopt=False, opening=False):
    """An existing or new tag (the first scan creates it under the parent); adopt = a foreign code confirmed as a new
    label (A3)."""
    code = parse_tag(c, code, ctx, wh, adopt=adopt)
    tag = find_tag(c, code)
    if tag is not None and opening and tag.tag_item_id != item_id and _free_undone(c, ctx, tag):
        tag = None
    if tag is None:
        parent = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": parent_id}, Msg("Location"))
        if parent.kind == "tag":
            raise DomainError("bad_location", "A tag cannot be in a tag")
        refuse_waiting_tag(c, code)
        tid = insert(c, "location", dict(warehouse_id=wh, code=code, kind="tag", parent_id=parent.id,
                                         parent_kind=parent.kind, tag_item_id=item_id))
        return one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": tid}, Msg("Tag"))
    if tag.tag_item_id != item_id:
        raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code)
    goods_target(c, tag, wh)            # U15: an existing tag may be elsewhere than the scanned location
    return tag


def putaway(c, ctx, *, stock_id, qty, to_location_id=None, reason=None, task_id=None, tag_code=None,
            entry_method="scan", adopt=False):
    """A stock move (putaway from receiving, move; reason optional — Z10). tag_code = into a tag:
    marking unmarked stock (E11) — allocations on the moved part go with it automatically. adopt = the person confirmed
    a code of the foreign label shape as a new label stuck now (A3)."""
    return put(c, ctx, stock_id=stock_id, qty=qty, to_location_id=to_location_id, reason=reason, task_id=task_id,
               tag_code=tag_code, entry_method=entry_method, adopt=adopt)


def put(c, ctx, *, stock_id, qty, to_location_id=None, reason=None, task_id=None, tag_code=None, entry_method="scan",
        kind=None, adopt=False):
    """putaway; kind = the kind of the movement instead of the derived one."""
    q = quantity(qty)
    src0 = one(c, f"SELECT * FROM {S}.stock WHERE id = %(id)s", {"id": stock_id}, Msg("Stock {id}", id=stock_id))
    if src0.location_id is None:
        raise DomainError("bad_source", "The stock is not on a location")
    src_eff = effective(c, src0.location_id)
    if tag_code:
        parent = to_location_id if to_location_id is not None else src_eff.effective_id
        tgt_loc = _target_tag(c, ctx, tag_code, src0.item_id, parent, src0.warehouse_id, adopt=bool(adopt))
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
    tgt_eff = goods_target(c, tgt_loc, src0.warehouse_id)   # M3: loans and the cart of a run too
    tagging = tgt_loc.kind == "tag" and tgt_eff.effective_id == src_eff.effective_id
    # review v19 #2 A5: goods on the receipt location are not allocated; an allocation made there before goes with the
    # goods to their place (as when marking), and leaving it is a putaway (refill_short below)
    from_rl = src_eff.effective_id == receipt_location_id(c, src0.warehouse_id)
    carry = tagging or (from_rl and tgt_eff.effective_kind in PICKABLE)

    # E11: when marking on the same location the allocated part may go too — the allocations are locked before the stock
    allocs = []
    if carry and q > src0.qty - src0.allocated_qty:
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
    if q > src.qty or (q > free and not carry):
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
    # review v19 H3: a putaway is goods leaving receiving (a ramp or the receipt location); any other move is a move
    kind = kind or ("tag" if tagging else ("putaway" if from_rl or src_eff.effective_kind == "receiving" else "move"))
    move(c, ctx, kind, src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_location_id=tgt_loc.id, from_hold=src.hold_code, to_hold=src.hold_code,
         reason_code=(reason or None) and str(reason)[:20], task_id=task_id, stock_from_id=src.id, stock_to_id=to_id,
         entry_method=entry_method)
    if entry_method == "manual":
        signal(c, ctx, src.warehouse_id, tgt_eff.effective_id, src.item_id, "manual_entry", note="putaway")
    if tgt_eff.effective_kind in ("storage", "pick"):              # review v19 M3: the held empty place is taken
        release_reserve(c, src.warehouse_id, tgt_eff.effective_id, src.item_id)
    refilled = []
    if (src.hold_code is None and tgt_eff.effective_kind in ("storage", "pick")
            and (src_eff.effective_kind not in ("storage", "pick") or from_rl)):  # P4: goods put away can be allocated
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
    batch = None          # AI review v19 S10: the runs of one print (two prints at once interleave) are one batch
    for a, b in runs:
        rid = insert(c, "tag_print", dict(warehouse_id=warehouse_id, first_no=a, last_no=b, printed_by=ctx.user_id,
                                          device_id=ctx.device_id, batch_id=batch))
        if batch is None:
            batch = rid
            c.execute(f"UPDATE {S}.tag_print SET batch_id = %(b)s WHERE id = %(b)s", {"b": batch})
    return {"codes": [tag_code(x) for x in nums], "batch_id": batch}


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


def undo_tag_adoption(c, ctx, *, code):
    """AI review v19 #2 A3: the office takes back a code adopted by a scan (source 'scan') that was a maker's code or a
    typo — only while nothing lies in its tag, no movement went through it and no new goods wait with it; then the code
    may become a barcode of an item again."""
    require_role(c, ctx, "office", "supervisor")
    code = normalize_code(code)
    row = next(iter(locked(c, "tag_import", "code = %(c)s", {"c": code})), None)
    if row is None:
        raise DomainError("not_found", "{what} does not exist", what=Msg("Adopted label {code}", code=code))
    if row.source != "scan":
        raise DomainError("bad_state", "Label {code} was imported ({source}), not adopted by a scan", code=code,
                          source=row.source)
    tag = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": code})
    p = {"t": tag, "c": code}
    used = c.scalar(f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {S}.stock WHERE location_id = %(t)s) "
                    f"OR EXISTS (SELECT 1 FROM {S}.stock_movement WHERE from_location_id = %(t)s OR to_location_id = %(t)s) "
                    f"OR EXISTS (SELECT 1 FROM {S}.new_goods WHERE tag_code = %(c)s AND status = 'waiting') "
                    "THEN 1 ELSE 0 END", p)
    if used:
        raise DomainError("bad_state", "Label {code} already holds goods or has movements — it stays a label", code=code)
    if tag is not None:
        c.execute(f"DELETE FROM {S}.location WHERE id = %(t)s", p)
    c.execute(f"DELETE FROM {S}.tag_import WHERE code = %(c)s", p)
    return {"code": code, "undone": True}


def tag_move(c, ctx, *, tag_code, to_location_id, reason=None, count_location_id=None):
    """Moving a whole tag: changes only its parent; neither stock nor allocations change (Z29, Z31).
    A move to a location that is not picked from is allowed and the allocations are replanned (E2)."""
    return move_tag(c, ctx, tag_code=tag_code, to_location_id=to_location_id, reason=reason,
                    count_location_id=count_location_id)


def tag_moved_since(c, ctx, tag_id):
    """A step from the queue of a device comes late (design 20): was the tag moved after its scan? Both times are of the
    scan (scan_time: client_time may be moved to the start of a later session). A move of the same person on the same
    device scanned before waited in the same queue."""
    if ctx.device_id is None or ctx.scanned is None:
        return False
    if c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE id = %(g)s AND tag_seen_at > %(t)s",
                {"g": tag_id, "t": ctx.scanned}):
        return True
    return bool(c.scalar(f"""
SELECT COUNT(*) FROM {S}.tag_move m
  LEFT JOIN {S}.client_command k ON k.step_scope = m.device_id AND k.client_step_id = m.client_step_id
 WHERE m.tag_id = %(g)s AND m.moved_at > %(t)s AND COALESCE(k.scan_time, k.client_time, m.moved_at) > %(t)s""",
                         {"g": tag_id, "t": ctx.scanned}))


def tag_seen(c, ctx, tag_id):
    """The tag was put where it is recorded already: nothing moves, but a late step scanned before must not carry it
    away (someone took it from there without the network and it came back)."""
    p = {"g": tag_id} if ctx.scanned is None else {"g": tag_id, "t": ctx.scanned}
    t = NOW[c.dialect] if ctx.scanned is None else "%(t)s"
    c.execute(f"UPDATE {S}.location SET tag_seen_at = {t} WHERE id = %(g)s AND (tag_seen_at IS NULL OR tag_seen_at < {t})",
              p)


def move_tag(c, ctx, *, tag_code, to_location_id, reason=None, count_location_id=None):
    """tag_move."""
    code = parse_tag(c, tag_code, lookup=True)
    t0 = find_tag(c, code)
    if t0 is None:
        raise DomainError("not_found", "Tag {code} is not in the system", code=code)
    if count_location_id is None and ctx.scanned is not None:
        # a count of the place being finished holds this stock: a late move waits for its result, or it for the move
        # (late_moves), never past each other (Z101); before the tag, the order in which finishing takes them
        lock_stock(c, c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(t)s", {"t": t0.id}))
    tag = lock(c, "location", t0.id, Msg("Tag"))
    dest = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, Msg("Location"))
    if dest.kind == "tag":
        raise DomainError("bad_location", "The tag cannot be moved to {code}", code=dest.code)
    goods_target(c, dest, tag.warehouse_id)
    if count_location_id is None:                # also when the tag does not move: a count since the scan may have missed it
        note_moved(c, tag.tag_item_id, tag.id)
    if dest.id == tag.parent_id:
        tag_seen(c, ctx, tag.id)
        return {"tag_id": tag.id, "moved": False}
    if tag_moved_since(c, ctx, tag.id):          # a late step: the tag was carried on meanwhile, it lies where it is now
        return {"tag_id": tag.id, "moved": False, "superseded": True}
    frm = tag.parent_id
    update(c, "location", tag.id, {"parent_id": dest.id, "parent_kind": dest.kind})
    insert(c, "tag_move", dict(warehouse_id=tag.warehouse_id, tag_id=tag.id, from_parent_id=frm, to_parent_id=dest.id,
                               count_location_id=count_location_id, reason=reason, user_id=ctx.user_id,
                               device_id=ctx.device_id, session_id=ctx.session_id,
                               client_step_id=ctx.client_step_id))
    from .counting import carry_check
    carry_check(c, ctx, tag, frm, dest.id)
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


def opening(c, ctx, *, location_id, item_id, qty, migration_id, tag_code=None, best_before=None,
            fifo_date=None):
    """Z26: the opening balance when converting from the original system — only before operation is switched on; creates no difference or message.
    best_before = use-by date of the converted lot (P1); fifo_date = when the goods came to the original system, so that
    the oldest go out first also after the conversion (default today)."""
    q = quantity(qty)
    loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, Msg("Location"))
    goods_target(c, loc, loc.warehouse_id)       # M3: not loans (lending comes later) nor the cart of a run
    if setting(c, loc.warehouse_id, "live") == "1":
        raise DomainError("live", "Operation is switched on — the opening balance can no longer be written")
    target = loc
    if tag_code:
        target = _target_tag(c, ctx, tag_code, item_id, loc.id, loc.warehouse_id, adopt=True, opening=True)  # the old system's labels
    lot_id = insert(c, "lot", dict(item_id=item_id, best_before=best_before, **({"fifo_date": fifo_date} if fifo_date else {})))
    sid = add_stock(c, ctx, loc.warehouse_id, item_id, lot_id, q, location_id=target.id)
    move(c, ctx, "opening", loc.warehouse_id, item_id, lot_id, q, to_location_id=target.id, stock_to_id=sid,
         migration_id=migration_id)
    return {"stock_id": sid, "lot_id": lot_id, "location_id": target.id}


def undo_opening(c, ctx, *, location_id, item_id, migration_id):
    """Takes back what one conversion wrote of an item on a place (the original system was changed meanwhile, a wrong row) —
    only before operation is switched on; the right quantity is then written with opening again. The movements stay: a row in
    and a row out of the same conversion. Only while all of it still lies there (review v21 A4): what was moved on would
    stay in the stock beside the row written again."""
    loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, Msg("Location"))
    if setting(c, loc.warehouse_id, "live") == "1":
        raise DomainError("live", "Operation is switched on — the opening balance can no longer be written")
    net = "SUM(CASE WHEN to_location_id = %(l)s THEN qty ELSE -qty END)"
    lots = {r.lot_id: r.qty for r in c.all(
        f"SELECT lot_id, {net} AS qty FROM {S}.stock_movement WHERE kind = 'opening' AND migration_id = %(m)s "
        f"AND item_id = %(i)s AND (to_location_id = %(l)s OR from_location_id = %(l)s) GROUP BY lot_id HAVING {net} > 0",
        {"l": loc.id, "i": item_id, "m": migration_id})}
    if not lots:
        raise DomainError("not_found", "Conversion {id} has no stock of the item on {code}", id=migration_id, code=loc.code)
    p = {}
    rows = locked(c, "stock", f"qty > 0 AND lot_id IN ({in_list('k', sorted(lots), p)})", p)
    away = [st for st in rows if st.location_id != loc.id]
    here = sum((st.qty for st in rows if st.location_id == loc.id), Decimal(0))
    if away or here != sum(lots.values()):
        q = {}
        ids = sorted({st.location_id for st in away if st.location_id})
        codes = c.column(f"SELECT code FROM {S}.location WHERE id IN ({in_list('w', ids, q)}) ORDER BY code", q) if ids else []
        raise DomainError("bad_state", "Not everything conversion {id} wrote on {code} lies there: written {qty}, there {here}, "
                          "elsewhere: {places}. Move it back, or put the stock right with a count.", id=migration_id,
                          code=loc.code, qty=sum(lots.values()), here=here, places=", ".join(codes) or "—")
    for st in rows:
        take_stock(c, st.id, st.qty)
        move(c, ctx, "opening", loc.warehouse_id, item_id, st.lot_id, st.qty, from_location_id=loc.id, stock_from_id=st.id,
             migration_id=migration_id)
    return {"location_id": loc.id, "qty": sum((st.qty for st in rows), Decimal(0))}
