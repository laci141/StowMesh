"""New goods (Z86, 18.12.2026): goods without a document that the warehouse does not know yet.

The warehouse worker records in the app what came: photos, the maker's barcode and/or our label (a tag TG… or an
adopted code), the count and optionally the place where they put the goods. Recording does not change the stock — the row waits in the queue.
The office (a person, through MCP too) processes it: assigns an existing item or creates a new one (save_item). The maker's
barcode is learned for the item (learn_barcode), the photos go to the item (item_image) and with a place the goods are received at once
(receive_free) — without a place they are stocked later by the usual receiving without a document. Other waiting rows with the same
barcode are processed with it. A row can be rejected with a reason (mistake, duplicate).
"""
import json

from .core import (DBNOW, S, DomainError, Msg, barcode_candidates, find_tag, goods_target, in_list, insert, location, lock,
                   normalize_code, one, parse_tag, quantity, raw_scan, update)
from .free_receipt import receive_free
from .items import _TAG_LIKE, IMAGE_SEQ_MAX, _barcode_ok, _code_text, image_bytes, learn_barcode, save_item

COMMANDS = ("capture_new_goods", "resolve_new_goods", "reject_new_goods")

PHOTOS_MAX = 5           # new_goods_photo_ck1
NOTE_MAX = 500


def _note(note, required=False, what=Msg("Note")):
    n = (note or "").strip()
    if required and not n:
        raise DomainError("reason_required", "Write a reason")
    if len(n) > NOTE_MAX:
        raise DomainError("invalid_value", "{what} has at most {n} characters", what=what, n=NOTE_MAX)
    return n or None


def _log(c, ctx, payload):
    insert(c, "event_log", dict(event_type="new_goods", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id, payload=json.dumps(payload)), returning=False)


def known_item(c, code):
    """The item a scan of the code finds (SKU or a barcode in any GTIN shape), or None."""
    p = {"c": raw_scan(code), "u": normalize_code(code)}
    rows = c.all(f"SELECT i.id, i.sku, i.name FROM {S}.item i WHERE i.sku IN (%(c)s, %(u)s) OR i.id IN "
                 f"(SELECT b.item_id FROM {S}.item_barcode b WHERE b.barcode IN "
                 f"({in_list('bc', barcode_candidates(code), p)})) ORDER BY i.id", p)
    return rows[0] if rows else None


def _is_tag(c, code):
    """Our label: the tag shape TG… or an adopted code (Z72)."""
    s = normalize_code(code)
    return bool(_TAG_LIKE.fullmatch(s)) or bool(
        c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": s}))


def _waiting_same(c, warehouse_id, barcode, exclude=None):
    return c.column(f"SELECT id FROM {S}.new_goods WHERE warehouse_id = %(w)s AND barcode = %(b)s "
                    "AND status = 'waiting'" + (" AND id <> %(x)s" if exclude else "") + " ORDER BY id",
                    {"w": warehouse_id, "b": barcode, "x": exclude})


def capture_new_goods(c, ctx, *, qty, warehouse_id=None, barcode=None, tag_code=None, location_id=None, note=None,
                      photos=None):
    """The warehouse worker records new goods: photos = [{content_type, data_base64}] (at most 5), barcode = the maker's
    barcode, tag_code = our label, location_id = the place where they put the goods (processing receives them onto it).
    A photo is required, only if the same barcode already waits in the queue it is not needed. A code the warehouse knows is
    refused (known_item) — such goods are received by the usual receiving without a document. The stock does not change. Warehouse = the
    warehouse of the place; without a place warehouse_id, or the only warehouse."""
    if warehouse_id is None and location_id is not None:
        warehouse_id = location(c, location_id).warehouse_id
    if warehouse_id is None:
        whs = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
        if len(whs) != 1:
            raise DomainError("location_required", "Scan the place where you put the goods — there are more warehouses")
        warehouse_id = whs[0]
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    q = quantity(qty, what=Msg("Count"))
    if barcode is not None and _code_text(barcode) and not (tag_code and _code_text(tag_code)) \
            and _is_tag(c, raw_scan(_code_text(barcode))):
        barcode, tag_code = None, barcode           # our label scanned as the maker's code
    code = None
    if barcode is not None and _code_text(barcode):
        code = raw_scan(_code_text(barcode))
        hit = known_item(c, code)
        if hit is not None:
            raise DomainError("known_item", "The warehouse already knows code {code}: {sku} {name} — receive it in Receiving "
                              "without a document", code=code, sku=hit.sku, name=hit.name,
                              data={"item_id": hit.id, "sku": hit.sku, "name": hit.name})
        if not _barcode_ok(code) or c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = %(c)s",
                                             {"c": code.upper()}):
            raise DomainError("bad_payload", "{code} is not a maker's barcode (4 to 64 characters, not a code of a place "
                              "or a tag)", code=code)
    tag = None
    if tag_code is not None and _code_text(tag_code):
        tag = parse_tag(c, tag_code)
        used = find_tag(c, tag)
        if used is not None:
            raise DomainError("tag_used", "Tag {tag} is already in the warehouse — stick a new one", tag=tag)
        if c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE tag_code = %(t)s AND status = 'waiting'", {"t": tag}):
            raise DomainError("tag_used", "Tag {tag} already waits in the queue of new goods — stick a new one", tag=tag)
    loc = None
    if location_id is not None:
        loc = location(c, location_id)
        if loc.kind == "tag":
            raise DomainError("bad_location", "{code} is a tag — scan the place (shelf)", code=loc.code)
        goods_target(c, loc, warehouse_id)
    pics = list(photos or [])
    if len(pics) > PHOTOS_MAX:
        raise DomainError("bad_payload", "At most {n} photos", n=PHOTOS_MAX)
    decoded = []
    for p in pics:
        p = dict(p)
        decoded.append(image_bytes(p.get("data_base64"), p.get("content_type")) + (p.get("content_type"),))
    same = _waiting_same(c, warehouse_id, code) if code else []
    if not decoded and not same:
        raise DomainError("photo_required", "Take a photo of the goods — without a photo the office will not recognize them")
    gid = insert(c, "new_goods", dict(warehouse_id=warehouse_id, status="waiting", barcode=code, tag_code=tag, qty=q,
                                      location_id=loc.id if loc else None, note=_note(note),
                                      created_by=ctx.user_id))
    for seq, (data, sha, ctype) in enumerate(decoded, 1):
        insert(c, "new_goods_photo", dict(new_goods_id=gid, seq=seq, content_type=ctype, data=data,
                                          size_bytes=len(data), sha256=sha), returning=False)
    _log(c, ctx, {"new_goods_id": gid, "action": "captured", "barcode": code, "tag_code": tag, "qty": str(q),
                  "location_id": loc.id if loc else None, "photos": len(decoded)})
    return {"new_goods_id": gid, "status": "waiting", "barcode": code, "tag_code": tag, "qty": q,
            "location_id": loc.id if loc else None, "photos": len(decoded), "same_barcode_waiting": len(same)}


def _own_system(c, erp_system_id):
    if erp_system_id is not None:
        return erp_system_id
    systems = c.column(f"SELECT id FROM {S}.erp_system WHERE adapter = 'none' ORDER BY id")
    if len(systems) != 1:
        raise DomainError("erp_owner", "A new item needs the master data of a warehouse without an ERP"
                          if not systems else "There are more master data of warehouses without an ERP — erp_system_id must be given")
    return systems[0]


def _photos_to_item(c, gid, item_id):
    """Photos of the row as photos of the item (at most IMAGE_SEQ_MAX); the same photo is not added a second time."""
    have = {r.sha256.strip(): r.seq for r in c.all(f"SELECT seq, sha256 FROM {S}.item_image WHERE item_id = %(i)s",
                                                   {"i": item_id})}
    nxt = max(have.values(), default=0) + 1
    added = 0
    for r in c.all(f"SELECT content_type, data, size_bytes, sha256 FROM {S}.new_goods_photo "
                   "WHERE new_goods_id = %(g)s ORDER BY seq", {"g": gid}):
        if r.sha256.strip() in have or nxt > IMAGE_SEQ_MAX:
            continue
        insert(c, "item_image", dict(item_id=item_id, seq=nxt, content_type=r.content_type, data=bytes(r.data),
                                     size_bytes=r.size_bytes, sha256=r.sha256.strip()), returning=False)
        have[r.sha256.strip()] = nxt
        nxt += 1
        added += 1
    return added


def resolve_new_goods(c, ctx, *, new_goods_id, item_id=None, sku=None, name=None, uom="ks", category=None,
                      tag_tracked=False, erp_system_id=None, note=None):
    """The office processes a row of the queue: item_id = an existing item, or sku + name (+ uom, category,
    tag_tracked) = a new item of the master data without an ERP. The barcode is learned for the item, the photos go to the item and a row
    with a place is received (receiving without a document; our label = the whole count onto that tag, an item tracked by tags
    without a label = a new tag for every piece). Further waiting rows with the same code are processed with it.
    All or nothing."""
    g = lock(c, "new_goods", new_goods_id, Msg("New goods"))
    if g.status != "waiting":
        raise DomainError("bad_state", "New goods {id} are already processed" if g.status == "done"
                          else "New goods {id} are already rejected", id=g.id)
    created = False
    if item_id is None:
        if not sku or not name:
            raise DomainError("item_required", "Choose an existing item, or give the SKU and name of a new one")
        r = save_item(c, ctx, erp_system_id=_own_system(c, erp_system_id), sku=sku, name=name, uom=uom or "ks",
                      category=category, tag_tracked=bool(tag_tracked))
        item_id, created = r["item_id"], True
    it = one(c, f"SELECT id, sku, name, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, Msg("Item {id}", id=item_id))
    if not it.is_active:
        raise DomainError("bad_state", "Item {sku} is retired", sku=it.sku)
    rows = [g] + ([lock(c, "new_goods", x, Msg("New goods")) for x in _waiting_same(c, g.warehouse_id, g.barcode, g.id)]
                  if g.barcode else [])
    learned = learn_barcode(c, ctx, item_id=it.id, barcode=g.barcode)["added"] if g.barcode else False
    n = _note(note)
    out = []
    for r in rows:
        photos = _photos_to_item(c, r.id, it.id)
        receipt = None
        if r.location_id is not None:
            receipt = receive_free(c, ctx, warehouse_id=r.warehouse_id, note=f"New goods {r.id}",
                                   receipt_lines=[{"item_id": it.id, "qty": r.qty, "location_id": r.location_id,
                                                   **({"tag_code": r.tag_code, "per_piece": False}
                                                      if r.tag_code else {})}])
        update(c, "new_goods", r.id, {"status": "done", "item_id": it.id,
                                      "receipt_id": receipt["order_id"] if receipt else None,
                                      "resolved_by": ctx.user_id, "resolved_at": DBNOW, "resolve_note": n})
        _log(c, ctx, {"new_goods_id": r.id, "action": "resolved", "item_id": it.id, "created": created,
                      "receipt_id": receipt["order_id"] if receipt else None})
        out.append({"new_goods_id": r.id, "qty": r.qty, "location_id": r.location_id, "photos_added": photos,
                    "receipt_id": receipt["order_id"] if receipt else None,
                    "receipt_no": receipt["erp_doc_no"] if receipt else None,
                    "tags": receipt["tags"] if receipt else []})
    return {"item_id": it.id, "sku": it.sku, "name": it.name, "created": created, "barcode": g.barcode,
            "barcode_added": learned, "rows": out}


def reject_new_goods(c, ctx, *, new_goods_id, note):
    """A row of the queue is not processed (mistake, duplicate, goods returned) — the reason is required; the stock does not change."""
    n = _note(note, required=True, what=Msg("Reason"))
    g = lock(c, "new_goods", new_goods_id, Msg("New goods"))
    if g.status != "waiting":
        raise DomainError("bad_state", "New goods {id} are already processed" if g.status == "done"
                          else "New goods {id} are already rejected", id=g.id)
    update(c, "new_goods", g.id, {"status": "rejected", "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                  "resolve_note": n})
    _log(c, ctx, {"new_goods_id": g.id, "action": "rejected"})
    return {"new_goods_id": g.id, "status": "rejected"}
