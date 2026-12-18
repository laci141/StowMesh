"""Nový tovar (Z86, Peter 18.12.2026): tovar bez dokladu, ktorý sklad ešte nepozná.

Skladník v aplikácii zachytí, čo prišlo: fotky, čiarový kód výrobcu a/alebo náš štítok (nálepka TG… alebo
prevzatý kód), počet a voliteľne miesto, kam tovar položil. Zachytenie zásobu nemení — riadok čaká vo fronte.
Kancelária (človek, aj cez MCP) ho spracuje: priradí existujúci artikel alebo založí nový (save_item). Čiarový kód
výrobcu sa naučí k artiklu (learn_barcode), fotky prejdú k artiklu (item_image) a s miestom sa tovar hneď prijme
(receive_free) — bez miesta sa naskladní neskôr bežným príjmom bez dokladu. Ostatné čakajúce riadky s tým istým
čiarovým kódom sa spracujú s ním. Riadok sa dá zamietnuť s dôvodom (omyl, duplicita).
"""
import json

from .core import (DBNOW, S, DomainError, barcode_candidates, find_tag, goods_target, in_list, insert, location, lock,
                   normalize_code, one, parse_tag, quantity, raw_scan, update)
from .free_receipt import receive_free
from .items import _TAG_LIKE, IMAGE_SEQ_MAX, _barcode_ok, _code_text, image_bytes, learn_barcode, save_item

COMMANDS = ("capture_new_goods", "resolve_new_goods", "reject_new_goods")

PHOTOS_MAX = 5           # new_goods_photo_ck1
NOTE_MAX = 500


def _note(note, required=False, what="Poznámka"):
    n = (note or "").strip()
    if required and not n:
        raise DomainError("reason_required", "Napíš dôvod")
    if len(n) > NOTE_MAX:
        raise DomainError("invalid_value", f"{what} má najviac {NOTE_MAX} znakov")
    return n or None


def _log(c, ctx, payload):
    insert(c, "event_log", dict(event_type="new_goods", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id, payload=json.dumps(payload)), returning=False)


def known_item(c, code):
    """Artikel, ktorý sken kódu nájde (SKU alebo čiarový kód v ktoromkoľvek tvare GTIN), alebo None."""
    p = {"c": raw_scan(code), "u": normalize_code(code)}
    rows = c.all(f"SELECT i.id, i.sku, i.name FROM {S}.item i WHERE i.sku IN (%(c)s, %(u)s) OR i.id IN "
                 f"(SELECT b.item_id FROM {S}.item_barcode b WHERE b.barcode IN "
                 f"({in_list('bc', barcode_candidates(code), p)})) ORDER BY i.id", p)
    return rows[0] if rows else None


def _is_tag(c, code):
    """Náš štítok: tvar nálepky TG… alebo prevzatý kód (Z72)."""
    s = normalize_code(code)
    return bool(_TAG_LIKE.fullmatch(s)) or bool(
        c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": s}))


def _waiting_same(c, warehouse_id, barcode, exclude=None):
    return c.column(f"SELECT id FROM {S}.new_goods WHERE warehouse_id = %(w)s AND barcode = %(b)s "
                    "AND status = 'waiting'" + (" AND id <> %(x)s" if exclude else "") + " ORDER BY id",
                    {"w": warehouse_id, "b": barcode, "x": exclude})


def capture_new_goods(c, ctx, *, qty, warehouse_id=None, barcode=None, tag_code=None, location_id=None, note=None,
                      photos=None):
    """Skladník zachytí nový tovar: photos = [{content_type, data_base64}] (najviac 5), barcode = čiarový kód
    výrobcu, tag_code = náš štítok, location_id = miesto, kam tovar položil (pri spracovaní sa naň prijme).
    Fotka je povinná, iba ak ten istý čiarový kód už čaká vo fronte, netreba ju. Kód, ktorý sklad pozná, sa
    odmietne (known_item) — taký tovar sa prijíma bežným príjmom bez dokladu. Zásoba sa nemení. Sklad = sklad miesta;
    bez miesta warehouse_id, alebo jediný sklad."""
    if warehouse_id is None and location_id is not None:
        warehouse_id = location(c, location_id).warehouse_id
    if warehouse_id is None:
        whs = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
        if len(whs) != 1:
            raise DomainError("location_required", "Naskenuj miesto, kam si tovar položil — skladov je viac")
        warehouse_id = whs[0]
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}")
    q = quantity(qty, what="Počet")
    if barcode is not None and _code_text(barcode) and not (tag_code and _code_text(tag_code)) \
            and _is_tag(c, raw_scan(_code_text(barcode))):
        barcode, tag_code = None, barcode           # náš štítok naskenovaný ako kód výrobcu
    code = None
    if barcode is not None and _code_text(barcode):
        code = raw_scan(_code_text(barcode))
        hit = known_item(c, code)
        if hit is not None:
            raise DomainError("known_item", f"Kód {code} už sklad pozná: {hit.sku} {hit.name} — prijmi ho v Príjme "
                                            "bez dokladu", data={"item_id": hit.id, "sku": hit.sku, "name": hit.name})
        if not _barcode_ok(code) or c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = %(c)s",
                                             {"c": code.upper()}):
            raise DomainError("bad_payload", f"{code} nie je čiarový kód výrobcu (4 až 64 znakov, nie kód miesta "
                                             "ani nálepky)")
    tag = None
    if tag_code is not None and _code_text(tag_code):
        tag = parse_tag(c, tag_code)
        used = find_tag(c, tag)
        if used is not None:
            raise DomainError("tag_used", f"Nálepka {tag} už v sklade je — nalep novú")
        if c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE tag_code = %(t)s AND status = 'waiting'", {"t": tag}):
            raise DomainError("tag_used", f"Nálepka {tag} už čaká vo fronte nového tovaru — nalep novú")
    loc = None
    if location_id is not None:
        loc = location(c, location_id)
        if loc.kind == "tag":
            raise DomainError("bad_location", f"{loc.code} je nálepka — naskenuj miesto (policu)")
        goods_target(c, loc, warehouse_id)
    pics = list(photos or [])
    if len(pics) > PHOTOS_MAX:
        raise DomainError("bad_payload", f"Najviac {PHOTOS_MAX} fotiek")
    decoded = []
    for p in pics:
        p = dict(p)
        decoded.append(image_bytes(p.get("data_base64"), p.get("content_type")) + (p.get("content_type"),))
    same = _waiting_same(c, warehouse_id, code) if code else []
    if not decoded and not same:
        raise DomainError("photo_required", "Odfoť tovar — bez fotky ho kancelária nespozná")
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
        raise DomainError("erp_owner", "Nový artikel potrebuje kmeň skladu bez ERP"
                          if not systems else "Je viac kmeňov skladu bez ERP — treba určiť erp_system_id")
    return systems[0]


def _photos_to_item(c, gid, item_id):
    """Fotky riadku za fotky artikla (najviac IMAGE_SEQ_MAX); tá istá fotka sa nepridá druhýkrát."""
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
    """Kancelária spracuje riadok frontu: item_id = existujúci artikel, alebo sku + name (+ uom, category,
    tag_tracked) = nový artikel kmeňa bez ERP. Čiarový kód sa naučí k artiklu, fotky prejdú k artiklu a riadok
    s miestom sa prijme (príjem bez dokladu; náš štítok = celý počet na tú nálepku, artikel sledovaný nálepkami
    bez štítka = nová nálepka na každý kus). Spolu s ním sa spracujú ďalšie čakajúce riadky s tým istým kódom.
    Všetko, alebo nič."""
    g = lock(c, "new_goods", new_goods_id, "Nový tovar")
    if g.status != "waiting":
        raise DomainError("bad_state", f"Nový tovar {g.id} už je {'spracovaný' if g.status == 'done' else 'zamietnutý'}")
    created = False
    if item_id is None:
        if not sku or not name:
            raise DomainError("item_required", "Vyber existujúci artikel, alebo zadaj SKU a názov nového")
        r = save_item(c, ctx, erp_system_id=_own_system(c, erp_system_id), sku=sku, name=name, uom=uom or "ks",
                      category=category, tag_tracked=bool(tag_tracked))
        item_id, created = r["item_id"], True
    it = one(c, f"SELECT id, sku, name, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, f"Artikel {item_id}")
    if not it.is_active:
        raise DomainError("bad_state", f"Artikel {it.sku} je vyradený")
    rows = [g] + ([lock(c, "new_goods", x, "Nový tovar") for x in _waiting_same(c, g.warehouse_id, g.barcode, g.id)]
                  if g.barcode else [])
    learned = learn_barcode(c, ctx, item_id=it.id, barcode=g.barcode)["added"] if g.barcode else False
    n = _note(note)
    out = []
    for r in rows:
        photos = _photos_to_item(c, r.id, it.id)
        receipt = None
        if r.location_id is not None:
            receipt = receive_free(c, ctx, warehouse_id=r.warehouse_id, note=f"Nový tovar {r.id}",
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
    """Riadok frontu sa nespracuje (omyl, duplicita, tovar vrátený) — dôvod je povinný; zásoba sa nemení."""
    n = _note(note, required=True, what="Dôvod")
    g = lock(c, "new_goods", new_goods_id, "Nový tovar")
    if g.status != "waiting":
        raise DomainError("bad_state", f"Nový tovar {g.id} už je {'spracovaný' if g.status == 'done' else 'zamietnutý'}")
    update(c, "new_goods", g.id, {"status": "rejected", "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                  "resolve_note": n})
    _log(c, ctx, {"new_goods_id": g.id, "action": "rejected"})
    return {"new_goods_id": g.id, "status": "rejected"}
