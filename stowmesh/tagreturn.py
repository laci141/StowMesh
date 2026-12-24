"""Returning an issued tag (Z82): goods with a tag that left the warehouse according to the records (an issue in Stowmesh or
still in the original system) were found on a shelf again — the warehouse worker stocks them back at the place where they stand.

- import_issued_tags: a register of tags issued in the original system (code, item, issued quantity, date and to whom);
  the code is adopted as a foreign label at the same time (Z72), so that after the return it is valid as a tag;
- tag_return: at most the issued quantity; writes a movement tag_return (stock from nowhere onto the tag) and a row tag_return
  with the original issue, who returned it and when; the tag is created or moved to the place;
- cancel_tag_return: the supervisor cancels the return while the whole returned quantity is on the tag and nothing of it is allocated —
  the movement tag_return takes the stock away and the tag is issued again (it can be returned again).

None of this goes to the ERP automatically (Z69 — differences only by a batch a person checks).
"""
from .core import (DBNOW, PICKABLE, S, DomainError, Msg, add_stock, find_tag, goods_target, in_list, insert, lock, lock_stock,
                   move, normalize_code, one, parse_tag, quantity, refuse_waiting_tag, require_role, take_stock, update)
from .stockops import _LOC_CODE, _TAG_FORM, take_over_codes

COMMANDS = ("import_issued_tags", "tag_return", "cancel_tag_return")

MAX_TO = 200            # tag_issued.issued_to


def issued_tag(c, code):
    """The issue by which tag `code` left the warehouse and which can be returned, or None (the tag has stock, was not
    issued or is already returned). Dict: code, warehouse_id, item_id, sku, name, uom, qty (issued), issued_on,
    issued_to, source, tag_issued_id | issue_id, tag_id (the existing location of the tag or None)."""
    code = normalize_code(code)
    tag = find_tag(c, code)
    if tag is not None and c.scalar(f"SELECT COUNT(*) FROM {S}.stock WHERE location_id = %(t)s AND qty > 0",
                                    {"t": tag.id}):
        return None
    r = c.one(f"""
SELECT t.id, t.warehouse_id, t.item_id, t.qty, t.issued_on, t.issued_to, t.source, i.sku, i.name, i.uom
  FROM {S}.tag_issued t JOIN {S}.item i ON i.id = t.item_id
 WHERE t.code = %(c)s AND NOT EXISTS (SELECT 1 FROM {S}.tag_return x WHERE x.tag_issued_id = t.id
                                         AND x.cancelled_at IS NULL)""", {"c": code})
    if r is not None and (tag is None or tag.tag_item_id == r.item_id):
        return dict(code=code, warehouse_id=r.warehouse_id, item_id=r.item_id, sku=r.sku, name=r.name, uom=r.uom,
                    qty=r.qty, issued_on=r.issued_on, issued_to=r.issued_to, source=r.source, tag_issued_id=r.id,
                    issue_id=None, tag_id=tag.id if tag else None)
    if tag is None:
        return None
    # an issue in Stowmesh: the last departure of goods from the tag was an issue (a cancelled return does not count)
    m = c.one(f"""
SELECT m.issue_id FROM {S}.stock_movement m
 WHERE m.id = (SELECT MAX(x.id) FROM {S}.stock_movement x WHERE x.from_location_id = %(t)s AND x.kind <> 'tag_return')""",
              {"t": tag.id})
    if m is None or m.issue_id is None:
        return None
    p = {"t": tag.id, "iss": m.issue_id}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.tag_return WHERE tag_id = %(t)s AND issue_id = %(iss)s "
                "AND cancelled_at IS NULL", p):
        return None
    r = c.one(f"""
SELECT si.created_at, COALESCE(pr.name, si.recipient) AS issued_to, i.sku, i.name, i.uom,
       (SELECT SUM(x.qty) FROM {S}.stock_movement x WHERE x.issue_id = si.id AND x.from_location_id = %(t)s) AS qty
  FROM {S}.stock_issue si LEFT JOIN {S}.project pr ON pr.id = si.project_id
  JOIN {S}.item i ON i.id = %(item)s
 WHERE si.id = %(iss)s""", {**p, "item": tag.tag_item_id})
    return dict(code=code, warehouse_id=tag.warehouse_id, item_id=tag.tag_item_id, sku=r.sku, name=r.name,
                uom=r.uom, qty=r.qty, issued_on=r.created_at.date(), issued_to=r.issued_to, source="stowmesh",
                tag_issued_id=None, issue_id=m.issue_id, tag_id=tag.id)


def import_issued_tags(c, ctx, *, warehouse_id, issued_lines, source):
    """A register of tags issued in the original system: issued_lines = [{code, item_code (SKU or code in the ERP), qty
    (issued), issued_on, issued_to (to whom/project)}]. A code already registered or a tag Stowmesh has is
    skipped (skipped). A row that cannot be adopted (bad data, code shape, the code is a location/barcode/SKU,
    unknown item) is in refused {code: reason} — old records tend to be incomplete and one bad one must not stop the others.
    The codes are adopted as foreign labels (Z72)."""
    from datetime import date
    require_role(c, ctx, "office", "admin", "integration")
    if isinstance(issued_lines, (str, bytes)) or not issued_lines:
        raise DomainError("bad_payload", "The lines are a non-empty list")
    src = str(source or "").strip()
    if not 1 <= len(src) <= 40:
        raise DomainError("bad_payload", "The code source has 1 to 40 characters")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    rows, refused = {}, {}
    for ln in issued_lines:
        code = normalize_code(str(ln.get("code") or "")) if isinstance(ln, dict) else ""
        try:
            item_code = normalize_code(ln["item_code"])
            q = quantity(ln["qty"])
            day = ln["issued_on"] if isinstance(ln["issued_on"], date) else date.fromisoformat(str(ln["issued_on"]))
            if not code or not item_code:
                raise ValueError
        except (TypeError, ValueError, KeyError, AttributeError, DomainError):
            refused[code or str(ln)[:40]] = "bad data of the row"
            continue
        if not _LOC_CODE.fullmatch(code) or _TAG_FORM.fullmatch(code):
            refused[code] = "shape of a label code (1 to 20 characters A–Z, 0–9, '-', not TG…)"
            continue
        rows[code] = (item_code, q, day, (str(ln.get("issued_to") or "").strip()[:MAX_TO]) or None)
    todo = {}
    if rows:
        p = {}
        lst = in_list("k", list(rows), p)
        skip = set(c.column(f"SELECT code FROM {S}.tag_issued WHERE code IN ({lst})", p))
        # a tag Stowmesh already has it tracks itself (its issue in Stowmesh too)
        skip |= set(c.column(f"SELECT code FROM {S}.location WHERE kind = 'tag' AND code IN ({lst})", p))
        clash = set()
        for sql in (f"SELECT code FROM {S}.location WHERE kind <> 'tag' AND code IN ({lst})",
                    f"SELECT barcode FROM {S}.item_barcode WHERE barcode IN ({lst})",
                    f"SELECT sku FROM {S}.item WHERE sku IN ({lst})"):
            clash.update(c.column(sql, p))
        for k in sorted(clash - skip):
            refused[k] = "the code is already a location, barcode or SKU"
        todo = {k: v for k, v in rows.items() if k not in skip and k not in clash}
    items = {}
    if todo:
        p = {}
        lst = in_list("i", sorted({v[0] for v in todo.values()}), p)
        for r in c.all(f"SELECT sku AS k, id FROM {S}.item WHERE sku IN ({lst}) UNION ALL "
                       f"SELECT erp_code AS k, item_id AS id FROM {S}.erp_item_ref WHERE erp_code IN ({lst})", p):
            items.setdefault(r.k, set()).add(r.id)
        for k, v in list(todo.items()):
            if len(items.get(v[0], ())) != 1:
                refused[k] = f"unknown or ambiguous item {v[0]}"
                del todo[k]
    if todo:
        take_over_codes(c, ctx, list(todo), src)
    for code, (item_code, q, day, to) in todo.items():
        insert(c, "tag_issued", dict(warehouse_id=warehouse_id, code=code, item_id=next(iter(items[item_code])),
                                     qty=q, issued_on=day, issued_to=to, source=src, imported_by=ctx.user_id),
               returning=False)
    return {"imported": len(todo), "skipped": sorted(set(rows) - set(todo) - set(refused)), "refused": refused}


def tag_return(c, ctx, *, tag_code, to_location_id, qty):
    """Returns an issued tag to the place to_location_id (at most the issued quantity). A tag that is not issued or
    has stock is refused (not_issued) — such a one is moved by the command tag_move."""
    code = normalize_code(tag_code)
    q = quantity(qty)
    tag = find_tag(c, code)
    if tag is not None:
        tag = lock(c, "location", tag.id, Msg("Tag"))
    got = issued_tag(c, code)
    if got is None:
        raise DomainError("not_issued", "Tag {code} is not issued — there is nothing to return", code=code)
    if q > got["qty"]:
        raise DomainError("bad_qty", "At most {max} can be returned — that much was issued on tag {code}", max=got["qty"],
                          code=code,
                          data={"max": str(got["qty"])})
    dest = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, Msg("Location"))
    if dest.kind == "tag":
        raise DomainError("bad_location", "A tag cannot be returned into tag {code}", code=dest.code)
    if dest.warehouse_id != got["warehouse_id"]:
        raise DomainError("bad_location", "Tag {code} belongs to another warehouse", code=code)
    goods_target(c, dest, dest.warehouse_id)
    wh, item = dest.warehouse_id, got["item_id"]
    if tag is None:
        parse_tag(c, code)                                  # a foreign code is adopted (import_issued_tags)
        refuse_waiting_tag(c, code)
        tid = insert(c, "location", dict(warehouse_id=wh, code=code, kind="tag", parent_id=dest.id,
                                         parent_kind=dest.kind, tag_item_id=item))
    else:
        tid = tag.id
        if tag.parent_id != dest.id:
            update(c, "location", tid, {"parent_id": dest.id, "parent_kind": dest.kind})
            insert(c, "tag_move", dict(warehouse_id=wh, tag_id=tid, from_parent_id=tag.parent_id, to_parent_id=dest.id,
                                       reason="tag_return", user_id=ctx.user_id, device_id=ctx.device_id,
                                       session_id=ctx.session_id, client_step_id=ctx.client_step_id))
            from .counting import carry_check
            carry_check(c, ctx, tag, tag.parent_id, dest.id)
        else:
            from .stockops import tag_seen
            tag_seen(c, ctx, tid)
    lot_id = insert(c, "lot", dict(item_id=item))
    sid = add_stock(c, ctx, wh, item, lot_id, q, location_id=tid)
    move(c, ctx, "tag_return", wh, item, lot_id, q, to_location_id=tid, stock_to_id=sid)
    rid = insert(c, "tag_return", dict(warehouse_id=wh, tag_id=tid, item_id=item, lot_id=lot_id, qty=q,
                                       tag_issued_id=got["tag_issued_id"], issue_id=got["issue_id"],
                                       to_location_id=dest.id, user_id=ctx.user_id, device_id=ctx.device_id,
                                       session_id=ctx.session_id, client_step_id=ctx.client_step_id))
    refilled = []
    if dest.kind in PICKABLE:                                # P4: returned goods on a shelf can be allocated
        from .outbound import refill_short
        refilled = refill_short(c, ctx, wh, [item])
    return {"tag_return_id": rid, "tag_id": tid, "tag_code": code, "location_id": dest.id, "qty": q,
            "refilled": refilled}


def cancel_tag_return(c, ctx, *, tag_return_id):
    """Cancels a return: the whole returned quantity must be free on the tag (nothing picked, moved or allocated)."""
    require_role(c, ctx, "office", "supervisor")
    r = lock(c, "tag_return", tag_return_id, Msg("Stocking back"))
    if r.cancelled_at is not None:
        raise DomainError("already_cancelled", "The stocking back is already cancelled")
    sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(t)s AND lot_id = %(l)s AND hold_code IS NULL",
                   {"t": r.tag_id, "l": r.lot_id})
    st = lock_stock(c, [sid])[sid] if sid else None
    if st is None or st.qty < r.qty or st.qty - st.allocated_qty < r.qty:
        raise DomainError("stock_changed", "The goods stocked back were used meanwhile (picked, moved or allocated) "
                                           "— the stocking back can no longer be cancelled")
    take_stock(c, st.id, r.qty)
    move(c, ctx, "tag_return", r.warehouse_id, r.item_id, r.lot_id, r.qty, from_location_id=r.tag_id,
         stock_from_id=st.id, reason_code="cancel")
    update(c, "tag_return", r.id, {"cancelled_by": ctx.user_id, "cancelled_at": DBNOW})
    return {"tag_return_id": r.id, "cancelled": True}
