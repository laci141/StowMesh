"""Master data of an item from the ERP (inbox doc_kind 'item'): creating or changing an item and its code in the ERP."""
import base64
import binascii
import hashlib
import re

from .core import (DBNOW, LOCAL_DOCS, MEASURE_MAX, NOW, S, DomainError, Msg, barcode_candidates, in_list, insert, lock,
                   normalize_code, own_master, one, quantity, raw_scan, require_role, scanned_code, update)

from .orders import remap_error_lines

COMMANDS = ("upsert_item", "add_item_barcodes", "save_item", "learn_barcode", "set_item_image", "set_item_handling")

IMAGE_TYPES = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n", "image/webp": b"RIFF"}
IMAGE_MAX = 5_000_000          # item_image_ck3
IMAGE_SEQ_MAX = 20             # item_image_ck1
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?")


def sku_clash(c, sku):
    """AI review v19 #2 A10: what else a scan of the SKU would be — `tag` (a tag or a code taken over), `location`
    (a place), `tag_form` (the form of an own tag TG + 10 digits). The ERP SKU is not refused; the clash is reported."""
    code, out = scanned_code(sku), []
    kinds = set(c.column(f"SELECT DISTINCT kind FROM {S}.location WHERE code = %(c)s", {"c": code}))
    if "tag" in kinds or c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": code}):
        out.append("tag")
    if kinds - {"tag"}:
        out.append("location")
    if re.fullmatch(r"TG[0-9]{10}", code):
        out.append("tag_form")
    return out


def _measure(v, what):
    return None if v is None else quantity(v, zero=True, maximum=MEASURE_MAX, what=what)


def _category(v):
    v = None if v is None else str(v).strip()
    if v and len(v) > 40:
        raise DomainError("bad_payload", "An item category has at most 40 characters")
    return v or None


def upsert_item(c, ctx, *, erp_system_id, erp_code, sku, name, uom="ks", weight_kg=None, volume_l=None,
                tag_tracked=False, is_active=True, barcodes=None, fragile=None, category=None, min_qty=None,
                names=None, pack_qty=None, critical=None, other_codes=None, erp_version=None):
    """An item by its code in the ERP (erp_item_ref); without a binding it is looked up by the SKU of the ERP owner, otherwise created.
    names = names in other languages {"en": "Brake pads"} — the whole list (None = do not change; V-K6).
    Owner = the owner of the ERP system. barcodes = the whole list of barcodes (None = do not change).
    fragile = fragile goods (route order "fragile last", docs/behaviour.md 3.5; None = do not change).
    category, min_qty = category and minimum quantity for the "below minimum" overview (Z70; None = do not change).
    pack_qty, critical = pieces in a pack and a critical item (V-P1/V-P2; None = do not change, otherwise set_item_handling).
    other_codes = further codes with a kind {"oe": ["1K0615301AA"], "plu": ["4711"]} — the whole list (None = do not change; P3.3).
    erp_version = version of the item message (inbox): kept on the binding and compared under the lock of the item, so an
    older version that overtook a newer one changes nothing and returns stale (review v17 V1); None = a change outside the inbox."""
    code, sku = normalize_code(erp_code), str(sku).strip()
    if not code or not sku or not str(name).strip():
        raise DomainError("item_required", "An item needs a code in the ERP, an SKU and a name")
    owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id})
    if owner is None:
        raise DomainError("not_found", "ERP system {id} does not exist", id=erp_system_id)
    vals = dict(sku=sku, name=str(name).strip(), uom=uom, tag_tracked=bool(tag_tracked), is_active=bool(is_active),
                weight_kg=_measure(weight_kg, "weight_kg"), volume_l=_measure(volume_l, "volume_l"))
    if fragile is not None:
        vals["fragile"] = bool(fragile)
    if category is not None:
        vals["category"] = _category(category)
    if min_qty is not None:
        vals["min_qty"] = quantity(min_qty, zero=True, what=Msg("Minimum quantity"))
    if pack_qty is not None:
        vals["pack_qty"] = quantity(pack_qty, what=Msg("Number of pieces in a pack"))
    if critical is not None:
        vals["critical"] = bool(critical)
    ref_sql = f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s"
    ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if not ref:
        # M5: a new binding under the lock of the ERP system (map_item takes the same one for an unknown code) — a document
        # that just did not find the code is then already committed and remapping sees it
        lock(c, "erp_system", erp_system_id, Msg("ERP system"))
        ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if len(ref) > 1:
        raise DomainError("bad_state", "Code {code} belongs to {n} items — fix it in the master data", code=code, n=len(ref))
    item_id = ref[0] if ref else c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s",
                                          {"o": owner, "s": sku})
    created = item_id is None
    if created:
        item_id = insert(c, "item", dict(owner_id=owner, **vals))
    else:
        lock(c, "item", item_id, Msg("Item"))
        if ref and erp_version is not None:
            applied = c.scalar(f"SELECT erp_version FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                               "AND erp_code = %(c)s AND item_id = %(i)s", {"e": erp_system_id, "c": code, "i": item_id})
            if applied is not None and applied > erp_version:
                return {"item_id": item_id, "created": False, "stale": True, "current_version": applied}
        clash = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s AND id <> %(i)s",
                         {"o": owner, "s": sku, "i": item_id})
        if clash is not None:
            raise DomainError("duplicate_doc", "SKU {sku} already has another item ({other})", sku=sku, other=clash)
        p = {**vals, "i": item_id}
        c.execute(f"UPDATE {S}.item SET {', '.join(f'{k} = %({k})s' for k in vals)}, "
                  f"updated_at = {NOW[c.dialect]} WHERE id = %(i)s", p)
    if not ref:
        insert(c, "erp_item_ref", dict(erp_system_id=erp_system_id, owner_id=owner, erp_code=code, item_id=item_id,
                                       erp_version=erp_version), returning=False)
    elif erp_version is not None:
        c.execute(f"UPDATE {S}.erp_item_ref SET erp_version = %(v)s WHERE erp_system_id = %(e)s AND erp_code = %(c)s "
                  "AND item_id = %(i)s", {"v": erp_version, "e": erp_system_id, "c": code, "i": item_id})
    remapped = remap_error_lines(c, ctx, erp_system_id, code)      # M5: always — it is idempotent
    skipped = set_barcodes(c, item_id, barcodes) if barcodes is not None else []
    if names is not None:
        set_names(c, item_id, names)
    if other_codes is not None:
        set_other_codes(c, item_id, other_codes)
    other_kinds = sku_clash(c, sku)
    return {"item_id": item_id, "created": created, **({"remapped": remapped} if remapped else {}),
            **({"skipped_barcodes": skipped} if skipped else {}), **({"sku_clash": other_kinds} if other_kinds else {})}


def add_item_barcodes(c, ctx, *, erp_system_id, erp_code, barcodes):
    """Adds barcodes to an existing item by its code in the ERP; the other codes stay (an ERP that sends codes
    separately without the whole item)."""
    code = normalize_code(erp_code)
    item_id = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                       {"e": erp_system_id, "c": code})
    if item_id is None:
        raise DomainError("not_found", "An item with code {code} is not in the warehouse — item master data first", code=code)
    given = sorted({_code_text(b) for b in barcodes or ()})
    valid = [b for b in given if _barcode_ok(b)]
    wanted = _not_tags(c, valid)
    if not wanted and valid:            # AI review v19 #2 A3: say why — not a misleading "looks like a tag"
        raise DomainError("code_taken", "{codes} is a label adopted in the warehouse — the office takes it back first "
                          "(Adopted labels)", codes=", ".join(valid[:20]), data={"codes": valid})
    if not wanted:
        raise DomainError("bad_payload", "A barcode must have 4 to 64 printable characters and must not look like a tag")
    lock(c, "item", item_id, Msg("Item"))
    have = set(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item_id}))
    added = [b for b in wanted if b not in have]
    for b in added:
        insert(c, "item_barcode", dict(item_id=item_id, barcode=b), returning=False)
    skipped = [b for b in given if b not in wanted]
    return {"item_id": item_id, "added": added, **({"skipped_barcodes": skipped} if skipped else {})}


def set_names(c, item_id, names):
    """Names of an item in other languages (V-K6: the English name in the goods detail on the scanner) — the whole list:
    a missing language is deleted, an empty name = no name in that language."""
    if not isinstance(names, dict):
        raise DomainError("bad_payload", "Item names are an object language: name")
    want = {}
    for lang, name in names.items():
        lang, name = str(lang).strip(), "" if name is None else str(name).strip()
        if not _LANG.fullmatch(lang):
            raise DomainError("bad_payload", "Language {lang} is not a language code (en, de, pt-BR …)", lang=repr(lang))
        if len(name) > 200:
            raise DomainError("bad_payload", "The item name in language {lang} has at most 200 characters", lang=lang)
        if name:
            want[lang] = name
    have = {r.lang: r.name for r in c.all(f"SELECT lang, name FROM {S}.item_text WHERE item_id = %(i)s",
                                         {"i": item_id})}
    for lang in have:
        if lang not in want:
            c.execute(f"DELETE FROM {S}.item_text WHERE item_id = %(i)s AND lang = %(l)s", {"i": item_id, "l": lang})
    for lang, name in want.items():
        if lang not in have:
            insert(c, "item_text", dict(item_id=item_id, lang=lang, name=name), returning=False)
        elif have[lang] != name:
            c.execute(f"UPDATE {S}.item_text SET name = %(n)s WHERE item_id = %(i)s AND lang = %(l)s",
                      {"n": name, "i": item_id, "l": lang})


_KIND = re.compile(r"[a-z0-9_]{1,20}")
_SEPARATORS = re.compile(r"[\s\-./]+")
MAX_OTHER_CODES = 200


def code_key(code):
    """Shape of a further item code for storing and searching (P3.3): upper case, without spaces, dashes, dots and
    slashes — "1K0 615-301.AA" and "1k0615301aa" are the same OE code."""
    return _SEPARATORS.sub("", str(code)).upper()


def set_other_codes(c, item_id, other_codes):
    """Further codes of an item with a kind {kind: [codes]} (P3.3: catalogue, PLU, OE, TecDoc, customer…) — the whole list.
    Unlike barcodes they need not be unique: one OE code has more items of different makers."""
    if not isinstance(other_codes, dict):
        raise DomainError("bad_payload", "Further item codes are an object kind: list of codes")
    want = set()
    for kind, codes in other_codes.items():
        kind = str(kind).strip().lower()
        if not _KIND.fullmatch(kind):
            raise DomainError("bad_payload", "Code kind {kind} has 1 to 20 characters a–z, 0–9 or _", kind=repr(kind))
        if not isinstance(codes, list):
            raise DomainError("bad_payload", "Codes of kind {kind} are a list", kind=kind)
        for code in codes:
            key = code_key(code)
            if not 1 <= len(key) <= 64 or not key.isprintable():
                raise DomainError("bad_payload", "Code {code} ({kind}) must have 1 to 64 printable characters",
                                  code=repr(code), kind=kind)
            want.add((kind, key))
    if len(want) > MAX_OTHER_CODES:
        raise DomainError("bad_payload", "An item has at most {n} further codes", n=MAX_OTHER_CODES)
    have = {(r.kind, r.code) for r in c.all(f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s",
                                           {"i": item_id})}
    for kind, code in sorted(have - want):
        c.execute(f"DELETE FROM {S}.item_code WHERE item_id = %(i)s AND kind = %(k)s AND code = %(c)s",
                  {"i": item_id, "k": kind, "c": code})
    for kind, code in sorted(want - have):
        insert(c, "item_code", dict(item_id=item_id, kind=kind, code=code), returning=False)


def image_bytes(data_base64, content_type):
    """A photo from base64: checks the type (by the content, not only the header) and size; returns (bytes, sha256)."""
    try:
        data = base64.b64decode(data_base64 or "", validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise DomainError("bad_payload", "The photo is not in base64") from None
    magic = IMAGE_TYPES.get(content_type)
    if magic is None:
        raise DomainError("bad_payload", "A photo is {types}", types=", ".join(IMAGE_TYPES))
    if not data.startswith(magic) or (content_type == "image/webp" and data[8:12] != b"WEBP"):
        raise DomainError("bad_payload", "The content of the photo is not {type}", type=content_type)
    if len(data) > IMAGE_MAX:
        raise DomainError("bad_payload", "A photo has at most {n} MB", n=IMAGE_MAX // 1_000_000)
    return data, hashlib.sha256(data).hexdigest()


def set_item_image(c, ctx, *, erp_system_id, erp_code, data_base64=None, content_type=None, seq=1):
    """A photo of an item (V-K6: photos in the goods detail on the scanner) by its code in the ERP; seq = order of the photo
    (1 = main). data_base64 None = delete the photo. The same photo again changes nothing (the adapter may send everything)."""
    code = normalize_code(erp_code)
    item_id = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                       {"e": erp_system_id, "c": code})
    if item_id is None:
        raise DomainError("not_found", "An item with code {code} is not in the warehouse — item master data first", code=code)
    if not 1 <= seq <= IMAGE_SEQ_MAX:
        raise DomainError("bad_payload", "The order of a photo is 1 to {n}", n=IMAGE_SEQ_MAX)
    lock(c, "item", item_id, Msg("Item"))
    p = {"i": item_id, "q": seq}
    old = c.scalar(f"SELECT sha256 FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
    if data_base64 is None:
        if old is not None:
            c.execute(f"DELETE FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
        return {"item_id": item_id, "seq": seq, "changed": old is not None}
    data, sha = image_bytes(data_base64, content_type)
    if old == sha:
        return {"item_id": item_id, "seq": seq, "changed": False}
    if old is not None:
        c.execute(f"DELETE FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
    insert(c, "item_image", dict(item_id=item_id, seq=seq, content_type=content_type, data=data,
                                 size_bytes=len(data), sha256=sha), returning=False)
    return {"item_id": item_id, "seq": seq, "changed": True, "sha256": sha}


def set_item_handling(c, ctx, *, item_id, pack_qty=None, critical=False):
    """V-P1/V-P2/V-P3: pieces in a pack (None = the goods are not packed by more pieces) and a critical item (before
    confirming a count a second question "pieces, not packs?"). The ERP often does not have them — the supervisor or the office
    sets them for any item, from the ERP too; the ERP overwrites them only when it sends them itself."""
    one(c, f"SELECT id FROM {S}.item WHERE id = %(i)s", {"i": item_id}, Msg("Item {id}", id=item_id))
    pack = None if pack_qty is None else quantity(pack_qty, what=Msg("Number of pieces in a pack"))
    lock(c, "item", item_id, Msg("Item"))
    update(c, "item", item_id, {"pack_qty": pack, "critical": bool(critical), "updated_at": DBNOW})
    return {"item_id": item_id, "pack_qty": pack, "critical": bool(critical)}


def learn_barcode(c, ctx, *, item_id, barcode):
    """Z75: an unknown barcode from a scan is assigned to an item by the staff (learning an EAN, e.g. at a relocation). Only to an
    item of a system with documents in Stowmesh (LOCAL_DOCS) — master data from an ERP send codes themselves. A code that a scan
    would not tell apart (a code of another item also in another GTIN shape, SKU, location code, adopted label, tag shape) is refused.
    GS1 with AI 01 is stored as GTIN-14. A code the item already has changes nothing."""
    require_role(c, ctx, "receiver", "office", "supervisor")
    it = one(c, f"SELECT id, sku, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, Msg("Item {id}", id=item_id))
    erp = c.column(f"SELECT e.id FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id "
                   f"WHERE r.item_id = %(i)s AND {LOCAL_DOCS} ORDER BY e.id", {"i": it.id})
    if not erp:
        raise DomainError("erp_owner", "Barcodes of item {sku} are sent by the ERP", sku=it.sku)
    if not it.is_active:
        raise DomainError("bad_state", "Item {sku} is retired", sku=it.sku)
    s = raw_scan(_code_text(barcode))
    cands = barcode_candidates(_code_text(barcode))     # #2 A11: the GS1 parser needs the separators
    code = next((x for x in cands[1:] if len(x) == 14), s) if len(s) > 14 else s
    if not _barcode_ok(code):
        raise DomainError("bad_payload", "A barcode must have 4 to 64 printable characters and must not look like a tag")
    lock(c, "erp_system", erp[0], Msg("ERP system"))        # two assignments of the same code at once
    lock(c, "item", it.id, Msg("Item"))
    p = {"i": it.id, "s": s, "l": scanned_code(s)}
    lst = in_list("b", cands, p)
    have = c.column(f"SELECT item_id FROM {S}.item_barcode WHERE barcode IN ({lst})", p)
    if it.id in have:
        return {"item_id": it.id, "barcode": code, "added": False}
    if c.column(f"SELECT code FROM {S}.tag_import WHERE code = %(l)s", p):
        raise DomainError("code_taken", "{codes} is a label adopted in the warehouse — the office takes it back first "
                          "(Adopted labels)", codes=scanned_code(s), data={"codes": [scanned_code(s)]})
    clash = (have or c.column(f"SELECT id FROM {S}.item WHERE sku = %(s)s AND id <> %(i)s", p)
             or c.column(f"SELECT id FROM {S}.location WHERE code = %(l)s", p))
    if clash:
        raise DomainError("duplicate_doc", "Code {code} is already a barcode, SKU, location or label", code=s)
    insert(c, "item_barcode", dict(item_id=it.id, barcode=code, learned_by=ctx.user_id, learned_at=DBNOW),
           returning=False)
    return {"item_id": it.id, "barcode": code, "added": True}


def save_item(c, ctx, *, erp_system_id, sku, name, item_id=None, uom="ks", weight_kg=None, volume_l=None,
              tag_tracked=False, is_active=True, barcodes=None, fragile=False, category=None, min_qty=None):
    """Z70: an item of a warehouse without an ERP (ERP system with adapter none) is created and changed by the office in Stowmesh.
    Code in the ERP = SKU. item_id None = a new item (the SKU must not exist), otherwise a change of the whole record (category
    and min_qty None = without a category/minimum; barcodes None = do not change the codes). The SKU changes only for an item
    without movements and without document lines — otherwise history and documents would point to another code."""
    require_role(c, ctx, "office", "admin")
    erp = one(c, f"SELECT id, code, owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id},
              Msg("ERP system {id}", id=erp_system_id))
    if not own_master(c, erp.id):
        raise DomainError("erp_owner", "Items of ERP system {code} come from the ERP", code=erp.code)
    sku = str(sku).strip()
    if not 1 <= len(sku) <= 40 or not str(name).strip():
        raise DomainError("item_required", "An item needs an SKU (1–40 characters) and a name")
    code = normalize_code(sku)
    lock(c, "erp_system", erp.id, Msg("ERP system"))      # two creations of the same SKU at once
    taken = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                     {"e": erp.id, "c": code})
    if taken is None:
        taken = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s",
                         {"o": erp.owner_id, "s": sku})
    if item_id is None:
        if taken is not None:
            raise DomainError("duplicate_doc", "An item with SKU {sku} already exists ({other})", sku=sku, other=taken)
    else:
        old = c.scalar(f"SELECT erp_code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                       {"e": erp.id, "i": item_id})
        if old is None:
            raise DomainError("not_found", "Item {id} is not in warehouse {code}", id=item_id, code=erp.code)
        if taken is not None and taken != item_id:
            raise DomainError("duplicate_doc", "SKU {sku} already has another item ({other})", sku=sku, other=taken)
        if old != code:
            lock(c, "item", item_id, Msg("Item"))
            p = {"i": item_id}
            used = c.scalar(f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {S}.stock_movement WHERE item_id = %(i)s) "
                            f"OR EXISTS (SELECT 1 FROM {S}.inbound_line WHERE item_id = %(i)s) "
                            f"OR EXISTS (SELECT 1 FROM {S}.outbound_line WHERE item_id = %(i)s) "
                            "THEN 1 ELSE 0 END", p)
            if used:
                raise DomainError("bad_state", "Item {id} already has movements or documents — the SKU cannot be changed",
                                  id=item_id)
            c.execute(f"UPDATE {S}.erp_item_ref SET erp_code = %(c)s WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                      {"c": code, "e": erp.id, "i": item_id})
    r = upsert_item(c, ctx, erp_system_id=erp.id, erp_code=code, sku=sku, name=name, uom=uom, weight_kg=weight_kg,
                    volume_l=volume_l, tag_tracked=tag_tracked, is_active=is_active, fragile=bool(fragile))
    if barcodes is not None:
        skipped = set_barcodes(c, r["item_id"], barcodes, keep_learned=False)
        r = {**r, **({"skipped_barcodes": skipped} if skipped else {})}
    min_qty = None if min_qty is None else quantity(min_qty, zero=True, what=Msg("Minimum quantity"))
    update(c, "item", r["item_id"], {"category": _category(category), "min_qty": min_qty})
    return {**r, "sku": sku}


_TAG_LIKE = re.compile(r"TG[0-9]{10}")            # tag shape (item_barcode_ck2) — the code would be confused with it


def _code_text(b):
    """S4: None from Python is an empty (bad) code, not the text "None"."""
    return "" if b is None else str(b).strip()


def _barcode_ok(b):
    """The same rules as CHECK item_barcode (Y5): 4 to 64 printable characters in the BMP (SQL Server
    DATALENGTH = 2*LEN), not a tag shape."""
    return (4 <= len(b) <= 64 and b.isprintable() and all(ord(ch) <= 0xFFFF for ch in b)
            and not _TAG_LIKE.fullmatch(b))


def _not_tags(c, codes):
    """Z72: an adopted label code (tag_import) is not a barcode of an item — a scan would not be unambiguous."""
    if not codes:
        return codes
    p = {}
    tags = set(c.column(f"SELECT code FROM {S}.tag_import WHERE code IN ({in_list('b', codes, p)})", p))
    return [b for b in codes if b not in tags]


def set_barcodes(c, item_id, barcodes, *, keep_learned=True):
    """The whole list of barcodes of an item (missing ones are deleted, new ones added). U10: an invalid code (outside 4 to 64
    printable characters) is skipped and returned — the item and its documents do not wait because of it. When not even one of
    the sent codes is valid, the codes of the item stay unchanged (Y5). Z79: a list from master data (message item) replaces only
    master-data codes — a code learned from a scan (Z75, learned_by) stays; the office (save_item, keep_learned=False) changes all.
    Returns the skipped codes."""
    if isinstance(barcodes, (str, bytes)) or not hasattr(barcodes, "__iter__"):
        raise DomainError("bad_payload", "Barcodes are a list")
    given = sorted({_code_text(b) for b in barcodes})    # Q5: an empty text is a bad code, not "without codes"
    wanted = _not_tags(c, [b for b in given if _barcode_ok(b)])
    if given and not wanted:              # Y5: a list of only bad codes is an error of the source, not "delete all"
        return given
    p = {"i": item_id}
    c.execute(f"DELETE FROM {S}.item_barcode WHERE item_id = %(i)s"
              + (" AND learned_by IS NULL" if keep_learned else "")
              + (f" AND barcode NOT IN ({in_list('b', wanted, p)})" if wanted else ""), p)
    have = set(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item_id}))
    for b in wanted:
        if b not in have:
            insert(c, "item_barcode", dict(item_id=item_id, barcode=b), returning=False)
    return [b for b in given if b not in wanted]
