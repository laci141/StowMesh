"""New goods (Z86, 18.12.2026): goods without a document that the warehouse does not know yet.

The warehouse worker records in the app what came: photos, the maker's barcode and/or our label (a tag TG… or an
adopted code), the count and optionally the place where they put the goods. Recording does not change the stock — the row waits in the queue.
The office (a person, through MCP too) processes it: assigns an existing item or creates a new one (save_item). The maker's
barcode is learned for the item (learn_barcode), the photos go to the item (item_image) and with a place the goods are received at once
(receive_free) — without a place onto the receipt location (setting receipt_location, Z92); without that setting such a
row cannot be processed, so goods never leave the queue off the stock. Other waiting rows with the same
barcode are processed with it. A row can be rejected with a reason (mistake, duplicate).

Goods not on a receipt (20.12.2026): a known item came that no receipt from the ERP has (or more of it than the receipt allows to
be found). The worker puts it on a place and records it (receive_unexpected) — no photo, the item is known. In a warehouse
whose documents are made in Stowmesh it is received at once (receive_free). With an ERP the row waits in the same queue: the
stock does not change, so nobody can pick or sell the goods and nothing goes to the ERP. The office makes the receipt in the ERP;
when it comes, the row is paired with its line (resolve_new_goods with inbound_line_id) and received onto it like every receipt
— or rejected (returned to the supplier, a mistake).
"""
import json

from . import gs1
from .core import (note_moved, DBNOW, LOCAL_DOCS, S, DomainError, Msg, barcode_candidates, find_tag, foreign_tag_shape, goods_target,
                   in_list, insert, location, lost_receipt_location, lock, normalize_code, one, parse_tag, quantity, raw_scan, receipt_location_id,
                   update)
from .free_receipt import receive_free
from .receipt import _lock_order_line, receive
from .items import _TAG_LIKE, IMAGE_SEQ_MAX, _barcode_ok, _code_text, image_bytes, learn_barcode, save_item

COMMANDS = ("capture_new_goods", "receive_unexpected", "resolve_new_goods", "reject_new_goods")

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


def _is_tag(c, code, wh, adopt=False):
    """Our label: the tag shape TG…, an adopted code (Z72), or the shape of labels printed outside Stowmesh (Z93) when
    the person confirmed it as a new label (adopt, A3 — otherwise it stays the maker's code)."""
    s = normalize_code(code)
    return bool(_TAG_LIKE.fullmatch(s)) or bool(
        c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": s})) or (
        bool(adopt) and foreign_tag_shape(c, s, wh))


def _waiting_same(c, warehouse_id, barcode, exclude=None):
    return c.column(f"SELECT id FROM {S}.new_goods WHERE warehouse_id = %(w)s AND barcode = %(b)s "
                    "AND status = 'waiting'" + (" AND id <> %(x)s" if exclude else "") + " ORDER BY id",
                    {"w": warehouse_id, "b": barcode, "x": exclude})


def _new_tag(c, ctx, tag_code, wh, adopt=False):
    """Our label that is not in the warehouse yet and does not wait in the queue, or None; adopt = a foreign code
    confirmed as a new label (A3)."""
    if tag_code is None or not _code_text(tag_code):
        return None
    tag = parse_tag(c, tag_code, ctx, wh, adopt=bool(adopt))
    if find_tag(c, tag) is not None:
        raise DomainError("tag_used", "Tag {tag} is already in the warehouse — stick a new one", tag=tag)
    if c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE tag_code = %(t)s AND status = 'waiting'", {"t": tag}):
        raise DomainError("tag_used", "Tag {tag} already waits in the queue of new goods — stick a new one", tag=tag)
    return tag


def _place(c, location_id, warehouse_id):
    loc = location(c, location_id)
    if loc.kind == "tag":
        raise DomainError("bad_location", "{code} is a tag — scan the place (shelf)", code=loc.code)
    goods_target(c, loc, warehouse_id)
    return loc


def capture_new_goods(c, ctx, *, qty, warehouse_id=None, barcode=None, tag_code=None, location_id=None, note=None,
                      photos=None, adopt=False):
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
            and known_item(c, _code_text(barcode)) is None \
            and _is_tag(c, raw_scan(_code_text(barcode)), warehouse_id, adopt):
        barcode, tag_code = None, barcode           # our label scanned as the maker's code (a known SKU wins, v19 S4)
    code = None
    if barcode is not None and _code_text(barcode):
        hit = known_item(c, _code_text(barcode))          # with the separators GS: a lot may stand before the GTIN (A28)
        data = gs1.parse(_code_text(barcode))
        code = raw_scan(_code_text(barcode))
        if data and data["gtin"]:                         # the GTIN is learned, not the lot or the expiry with it
            code = data["gtin"][1:] if data["gtin"].startswith("0") else data["gtin"]
        if hit is not None:
            raise DomainError("known_item", "The warehouse already knows code {code}: {sku} {name} — these are not new goods, "
                              "receive them as goods not on a receipt", code=code, sku=hit.sku, name=hit.name,
                              data={"item_id": hit.id, "sku": hit.sku, "name": hit.name})
        if not _barcode_ok(code) or c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = %(c)s",
                                             {"c": code.upper()}):
            raise DomainError("bad_payload", "{code} is not a maker's barcode (4 to 64 characters, not a code of a place "
                              "or a tag)", code=code)
    tag = _new_tag(c, ctx, tag_code, warehouse_id, adopt)
    loc = _place(c, location_id, warehouse_id) if location_id is not None else None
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


def _erp_kinds(c, item_id):
    """(the item has a code in a system whose documents are made in Stowmesh, the item has a code in an ERP)."""
    rows = c.all(f"SELECT DISTINCT CASE WHEN {LOCAL_DOCS} THEN 1 ELSE 0 END AS local FROM {S}.erp_item_ref r "
                 f"JOIN {S}.erp_system e ON e.id = r.erp_system_id WHERE r.item_id = %(i)s", {"i": item_id})
    kinds = {int(r.local) for r in rows}
    return 1 in kinds, 0 in kinds


def receive_unexpected(c, ctx, *, item_id, qty, location_id, tag_code=None, inbound_order_id=None, note=None,
                       adopt=False):
    """Goods not on a receipt: a known item the worker put on location_id. tag_code = our label on the goods,
    inbound_order_id = the receipt the goods came with (a hint for the office). Without an ERP received at once
    (receive_free); with an ERP a row of the queue that waits for a receipt from the ERP — the stock does not change and
    no message goes to the ERP."""
    it = one(c, f"SELECT id, sku, name, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, Msg("Item {id}", id=item_id))
    if not it.is_active:
        raise DomainError("bad_state", "Item {sku} is retired", sku=it.sku)
    q = quantity(qty, what=Msg("Count"))
    loc = _place(c, location_id, location(c, location_id).warehouse_id)
    local, erp = _erp_kinds(c, it.id)
    if not local and not erp:
        raise DomainError("not_found", "Item {sku} has no code in any ERP system", sku=it.sku)
    if local and not erp:
        r = receive_free(c, ctx, warehouse_id=loc.warehouse_id, note=_note(note),
                         receipt_lines=[{"item_id": it.id, "qty": q, "location_id": loc.id,
                                         **({"tag_code": tag_code, "per_piece": False, "adopt": adopt}
                                            if tag_code else {})}])
        return {"new_goods_id": None, "status": "received", "item_id": it.id, "qty": q, "location_id": loc.id,
                "receipt_id": r["order_id"], "receipt_no": r["erp_doc_no"], "tags": r["tags"]}
    tag = _new_tag(c, ctx, tag_code, loc.warehouse_id, adopt)
    came_with = None
    if inbound_order_id is not None:
        o = one(c, f"SELECT id, warehouse_id FROM {S}.inbound_order WHERE id = %(o)s", {"o": inbound_order_id},
                Msg("Receipt {id}", id=inbound_order_id))
        came_with = o.id if o.warehouse_id == loc.warehouse_id else None
    gid = insert(c, "new_goods", dict(warehouse_id=loc.warehouse_id, status="waiting", item_id=it.id, tag_code=tag, qty=q,
                                      location_id=loc.id, receipt_id=came_with, note=_note(note),
                                      created_by=ctx.user_id))
    note_moved(c, it.id, loc.id)       # expected on the place from now on (Z90): a count written since the scan saw it already
    _log(c, ctx, {"new_goods_id": gid, "action": "unexpected", "item_id": it.id, "tag_code": tag, "qty": str(q),
                  "location_id": loc.id, "came_with": came_with})
    return {"new_goods_id": gid, "status": "waiting", "item_id": it.id, "qty": q, "location_id": loc.id,
            "tag_code": tag, "receipt_id": came_with}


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


def _receipt_line(c, g, it, inbound_line_id):
    """The receipt line the row is paired with: the same warehouse and item, a receipt (not a return) still receiving,
    and its rest (expected − received, locked) takes the whole count of the row (#2 A17: the goods were not received
    on the line from the ramp meanwhile — pairing would receive them a second time)."""
    _, locked = _lock_order_line(c, inbound_line_id)
    line = one(c, f"SELECT l.id, l.item_id, l.line_no, o.id AS order_id, o.warehouse_id, o.kind, o.erp_doc_no "
                  f"FROM {S}.inbound_line l JOIN {S}.inbound_order o "
                  "ON o.id = l.order_id WHERE l.id = %(l)s", {"l": inbound_line_id},
               Msg("Receipt line {id}", id=inbound_line_id))
    if line.warehouse_id != g.warehouse_id:
        raise DomainError("wrong_warehouse", "Receipt {doc} is for another warehouse", doc=line.erp_doc_no)
    if line.kind == "customer_return":
        raise DomainError("bad_state", "Document {doc} is a customer return, not a receipt", doc=line.erp_doc_no)
    if line.item_id != it.id:
        raise DomainError("wrong_item", "Line {no} of receipt {doc} is for another item, not {sku}", no=line.line_no,
                          doc=line.erp_doc_no, sku=it.sku)
    rest = locked.qty_expected - locked.qty_received
    if locked.qty_expected > 0 and g.qty > rest:
        raise DomainError("receipt_line_full", "Line {no} of receipt {doc} still takes {rest}, the new goods are {qty} — "
                          "the goods were perhaps received on it from the ramp; check the place and reject the row or "
                          "choose another line", no=line.line_no, doc=line.erp_doc_no, rest=max(rest, 0), qty=g.qty,
                          data={"remaining": max(rest, 0), "qty": g.qty})
    return line                 # receive() checks that the receipt and the line still take goods


def resolve_new_goods(c, ctx, *, new_goods_id, item_id=None, sku=None, name=None, uom="ks", category=None,
                      tag_tracked=False, erp_system_id=None, note=None, inbound_line_id=None):
    """The office processes a row of the queue: item_id = an existing item, or sku + name (+ uom, category,
    tag_tracked) = a new item of the master data without an ERP. The barcode is learned for the item, the photos go to the item and a row
    with a place is received (receiving without a document; our label = the whole count onto that tag, an item tracked by tags
    without a label = a new tag for every piece). Further waiting rows with the same code are processed with it.
    inbound_line_id = a line of a receipt (from the ERP) of the item: only this row is received onto it like every receipt
    (goods not on a receipt, an item of a warehouse with an ERP). Without a line, a row with a place of an item of an ERP only
    gets the item and keeps waiting for its receipt (waiting: true); a row that already has the item needs the line.
    All or nothing."""
    g = lock(c, "new_goods", new_goods_id, Msg("New goods"))
    if g.status != "waiting":
        raise DomainError("bad_state", "New goods {id} are already processed" if g.status == "done"
                          else "New goods {id} are already rejected", id=g.id)
    created = False
    if g.item_id is not None and (sku or item_id not in (None, g.item_id)):
        # review v19 V3: the item the row already has (scanned by the worker or recognized) is binding — another item
        # is a correction of its own: reject the row with the reason and record the goods again
        known = one(c, f"SELECT sku FROM {S}.item WHERE id = %(i)s", {"i": g.item_id}, Msg("Item"))
        raise DomainError("wrong_item", "New goods {id} are item {sku} — to take another item reject the row with the "
                          "reason and record the goods again", id=g.id, sku=known.sku)
    if item_id is None and not sku and g.item_id is not None:
        item_id = g.item_id                     # goods not on a receipt: the worker scanned a known item
    if item_id is None:
        if not sku or not name:
            raise DomainError("item_required", "Choose an existing item, or give the SKU and name of a new one")
        r = save_item(c, ctx, erp_system_id=_own_system(c, erp_system_id), sku=sku, name=name, uom=uom or "ks",
                      category=category, tag_tracked=bool(tag_tracked))
        item_id, created = r["item_id"], True
    it = one(c, f"SELECT id, sku, name, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, Msg("Item {id}", id=item_id))
    if not it.is_active:
        raise DomainError("bad_state", "Item {sku} is retired", sku=it.sku)
    line = _receipt_line(c, g, it, inbound_line_id) if inbound_line_id is not None else None
    # review v19 V2: a companion rejected or processed by another transaction between the lookup and its lock is
    # checked again under the lock and left out — never received after it was returned to the supplier
    rows = [g] + ([x for x in (lock(c, "new_goods", i, Msg("New goods"))
                               for i in _waiting_same(c, g.warehouse_id, g.barcode, g.id))
                   if x.status == "waiting" and x.barcode == g.barcode and x.warehouse_id == g.warehouse_id
                   and x.item_id in (None, it.id)]
                  if g.barcode and line is None else [])
    local, erp = _erp_kinds(c, it.id)
    erp_only = line is None and (local, erp) == (False, True)
    if erp_only and g.item_id is not None:
        raise DomainError("receipt_line_required", "Item {sku} belongs to a warehouse with an ERP — choose the line of its "
                          "receipt from the ERP", sku=it.sku)
    for r in rows if not erp_only else []:
        if r.tag_code and find_tag(c, r.tag_code) is not None:
            # V1: the tag of the waiting goods got into the warehouse another way (before its claim existed)
            raise DomainError("tag_used", "Tag {tag} of new goods {id} is already in the warehouse — reject the row with "
                              "the reason or receive the goods onto a new tag", tag=r.tag_code, id=r.id)
    # the codes of an item of an ERP come from the ERP (Z75): the office adds the maker's code there, nothing is learned
    learned = learn_barcode(c, ctx, item_id=it.id, barcode=g.barcode)["added"] if g.barcode and local else False
    n = _note(note)
    # Z92: goods recorded without a place go to the receipt location (receipt_location) — never processed off the stock
    fallback = receipt_location_id(c, g.warehouse_id) if any(r.location_id is None for r in rows) else None
    if fallback is None and any(r.location_id is None for r in rows):
        lost_receipt_location(c, g.warehouse_id)
        raise DomainError("place_required", "New goods {id} have no place — set the receipt location of the warehouse "
                          "(setting receipt_location)", id=next(r.id for r in rows if r.location_id is None))
    out = []
    for r in rows:
        photos = _photos_to_item(c, r.id, it.id)
        place = r.location_id or fallback
        receipt = None
        if erp_only:
            # goods of an ERP item on a place: recognized, they wait for the receipt from the ERP as goods not on a receipt
            update(c, "new_goods", r.id, {"item_id": it.id, "location_id": place})
            _log(c, ctx, {"new_goods_id": r.id, "action": "identified", "item_id": it.id, "created": created})
            out.append({"new_goods_id": r.id, "qty": r.qty, "location_id": place, "photos_added": photos,
                        "receipt_id": None, "receipt_no": None, "tags": [], "waiting": True})
            continue
        # done first: the row's own tag claim (refuse_waiting_tag) goes over to the receipt of the row
        update(c, "new_goods", r.id, {"status": "done", "item_id": it.id, "location_id": place,
                                      "resolved_by": ctx.user_id, "resolved_at": DBNOW, "resolve_note": n})
        if line is not None:
            receive(c, ctx, inbound_line_id=line.id, qty=r.qty, location_id=place, tag_code=r.tag_code)
            receipt = {"order_id": line.order_id, "erp_doc_no": line.erp_doc_no, "tags": []}
        else:
            receipt = receive_free(c, ctx, warehouse_id=r.warehouse_id, note=f"New goods {r.id}",
                                   receipt_lines=[{"item_id": it.id, "qty": r.qty, "location_id": place,
                                                   **({"tag_code": r.tag_code, "per_piece": False}
                                                      if r.tag_code else {})}])
        update(c, "new_goods", r.id, {"receipt_id": receipt["order_id"]})
        _log(c, ctx, {"new_goods_id": r.id, "action": "resolved", "item_id": it.id, "created": created,
                      "receipt_id": receipt["order_id"]})
        out.append({"new_goods_id": r.id, "qty": r.qty, "location_id": place, "photos_added": photos,
                    "receipt_id": receipt["order_id"], "receipt_no": receipt["erp_doc_no"],
                    "tags": receipt["tags"], "waiting": False})
    return {"item_id": it.id, "sku": it.sku, "name": it.name, "created": created, "barcode": g.barcode,
            "barcode_added": learned, "barcode_to_erp": bool(g.barcode) and not local, "rows": out}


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
