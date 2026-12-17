"""Kmeňové dáta artikla z ERP (inbox doc_kind 'item'): založenie alebo zmena artikla a jeho kódu v ERP."""
import base64
import binascii
import hashlib
import re
from decimal import Decimal, InvalidOperation

from .core import (DBNOW, LOCAL_DOCS, MEASURE_MAX, NOW, S, DomainError, barcode_candidates, in_list, insert, lock,
                   normalize_code, own_master, one, quantity, raw_scan, require_role, scanned_code, update)

from .orders import remap_error_lines

COMMANDS = ("upsert_item", "add_item_barcodes", "save_item", "learn_barcode", "set_item_image", "set_item_handling")

IMAGE_TYPES = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n", "image/webp": b"RIFF"}
IMAGE_MAX = 5_000_000          # item_image_ck3
IMAGE_SEQ_MAX = 20             # item_image_ck1
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?")


def _measure(v, what):
    return None if v is None else quantity(v, zero=True, maximum=MEASURE_MAX, what=what)


def _category(v):
    v = None if v is None else str(v).strip()
    if v and len(v) > 40:
        raise DomainError("bad_payload", "Kategória artikla má najviac 40 znakov")
    return v or None


def _price(price, currency):
    """Z74: nákupná cena artikla (0 až 10^10, najviac 4 desatinné miesta) a mena ISO 4217 — obe, alebo nič."""
    if price is None and currency is None:
        return None, None
    cur = str(currency or "").strip().upper()
    if len(cur) != 3 or not cur.isascii() or not cur.isalpha():
        raise DomainError("bad_payload", "Cena artikla potrebuje menu (3 písmená, napr. EUR)")
    try:
        p = Decimal(str(price))
    except (InvalidOperation, ValueError):
        raise DomainError("bad_payload", f"Cena artikla {price!r} nie je číslo") from None
    if not p.is_finite() or p < 0 or p >= 10 ** 10 or p != p.quantize(Decimal("0.0001")):
        raise DomainError("bad_payload", "Cena artikla je 0 až 9 999 999 999 s najviac 4 desatinnými miestami")
    return p, cur


def upsert_item(c, ctx, *, erp_system_id, erp_code, sku, name, uom="ks", weight_kg=None, volume_l=None,
                tag_tracked=False, is_active=True, barcodes=None, fragile=None, category=None, min_qty=None,
                purchase_price=None, currency=None, names=None, pack_qty=None, critical=None, other_codes=None):
    """Artikel podľa kódu v ERP (erp_item_ref); bez väzby sa hľadá podľa SKU vlastníka ERP, inak sa založí.
    names = názvy v iných jazykoch {"en": "Brake pads"} — celý zoznam (None = nemeniť; design/17 V-K6).
    Vlastník = vlastník systému ERP. barcodes = celý zoznam čiarových kódov (None = nemeniť).
    fragile = krehký tovar (poradie trasy „krehké nakoniec“, docs/behaviour.md 3.5; None = nemeniť).
    category, min_qty = kategória a minimálne množstvo pre prehľad „pod minimom“ (Z70; None = nemeniť).
    purchase_price + currency = nákupná cena, ktorú si zapíše výdaj (Z74; obe None = nemeniť).
    pack_qty, critical = kusy v balení a kritická položka (design/17 V-P1/V-P2; None = nemeniť, inak set_item_handling).
    other_codes = ďalšie kódy s druhom {"oe": ["1K0615301AA"], "plu": ["4711"]} — celý zoznam (None = nemeniť; P3.3)."""
    code, sku = normalize_code(erp_code), str(sku).strip()
    if not code or not sku or not str(name).strip():
        raise DomainError("item_required", "Artikel potrebuje kód v ERP, SKU a názov")
    owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id})
    if owner is None:
        raise DomainError("not_found", f"Systém ERP {erp_system_id} neexistuje")
    vals = dict(sku=sku, name=str(name).strip(), uom=uom, tag_tracked=bool(tag_tracked), is_active=bool(is_active),
                weight_kg=_measure(weight_kg, "weight_kg"), volume_l=_measure(volume_l, "volume_l"))
    if fragile is not None:
        vals["fragile"] = bool(fragile)
    if category is not None:
        vals["category"] = _category(category)
    if min_qty is not None:
        vals["min_qty"] = quantity(min_qty, zero=True, what="Minimálne množstvo")
    if purchase_price is not None or currency is not None:
        vals["purchase_price"], vals["currency"] = _price(purchase_price, currency)
    if pack_qty is not None:
        vals["pack_qty"] = quantity(pack_qty, what="Počet kusov v balení")
    if critical is not None:
        vals["critical"] = bool(critical)
    ref_sql = f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s"
    ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if not ref:
        # M5: nová väzba pod zámkom systému ERP (ten istý berie map_item pri neznámom kóde) — doklad, ktorý kód
        # práve nenašiel, je potom už potvrdený a premapovanie ho uvidí
        lock(c, "erp_system", erp_system_id, "Systém ERP")
        ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if len(ref) > 1:
        raise DomainError("bad_state", f"Kód {code} patrí {len(ref)} artiklom — oprava v kmeňových dátach")
    item_id = ref[0] if ref else c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s",
                                          {"o": owner, "s": sku})
    created = item_id is None
    if created:
        item_id = insert(c, "item", dict(owner_id=owner, **vals))
    else:
        lock(c, "item", item_id, "Artikel")
        clash = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s AND id <> %(i)s",
                         {"o": owner, "s": sku, "i": item_id})
        if clash is not None:
            raise DomainError("duplicate_doc", f"SKU {sku} už má iný artikel ({clash})")
        p = {**vals, "i": item_id}
        c.execute(f"UPDATE {S}.item SET {', '.join(f'{k} = %({k})s' for k in vals)}, "
                  f"updated_at = {NOW[c.dialect]} WHERE id = %(i)s", p)
    if not ref:
        insert(c, "erp_item_ref", dict(erp_system_id=erp_system_id, owner_id=owner, erp_code=code, item_id=item_id),
               returning=False)
    remapped = remap_error_lines(c, ctx, erp_system_id, code)      # M5: vždy — je idempotentné
    skipped = set_barcodes(c, item_id, barcodes) if barcodes is not None else []
    if names is not None:
        set_names(c, item_id, names)
    if other_codes is not None:
        set_other_codes(c, item_id, other_codes)
    return {"item_id": item_id, "created": created, **({"remapped": remapped} if remapped else {}),
            **({"skipped_barcodes": skipped} if skipped else {})}


def add_item_barcodes(c, ctx, *, erp_system_id, erp_code, barcodes):
    """Doplní čiarové kódy existujúcemu artiklu podľa kódu v ERP; ostatné kódy ostanú (ERP, ktorý posiela kódy
    samostatne bez celého artikla)."""
    code = normalize_code(erp_code)
    item_id = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                       {"e": erp_system_id, "c": code})
    if item_id is None:
        raise DomainError("not_found", f"Artikel s kódom {code} v sklade nie je — najprv kmeňové dáta artikla")
    given = sorted({_code_text(b) for b in barcodes or ()})
    wanted = _not_tags(c, [b for b in given if _barcode_ok(b)])
    if not wanted:
        raise DomainError("bad_payload", "Čiarový kód musí mať 4 až 64 tlačiteľných znakov a nesmie mať tvar nálepky")
    lock(c, "item", item_id, "Artikel")
    have = set(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item_id}))
    added = [b for b in wanted if b not in have]
    for b in added:
        insert(c, "item_barcode", dict(item_id=item_id, barcode=b), returning=False)
    skipped = [b for b in given if b not in wanted]
    return {"item_id": item_id, "added": added, **({"skipped_barcodes": skipped} if skipped else {})}


def set_names(c, item_id, names):
    """Názvy artikla v iných jazykoch (design/17 V-K6: anglický názov v detaile tovaru na čítačke) — celý zoznam:
    chýbajúci jazyk sa zmaže, prázdny názov = bez názvu v tom jazyku."""
    if not isinstance(names, dict):
        raise DomainError("bad_payload", "Názvy artikla sú {jazyk: názov}")
    want = {}
    for lang, name in names.items():
        lang, name = str(lang).strip(), "" if name is None else str(name).strip()
        if not _LANG.fullmatch(lang):
            raise DomainError("bad_payload", f"Jazyk {lang!r} nie je kód jazyka (en, de, pt-BR …)")
        if len(name) > 200:
            raise DomainError("bad_payload", f"Názov artikla v jazyku {lang} má najviac 200 znakov")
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
    """Tvar ďalšieho kódu artikla na uloženie aj hľadanie (P3.3): veľké písmená, bez medzier, pomlčiek, bodiek a
    lomiek — „1K0 615-301.AA“ a „1k0615301aa“ je ten istý OE kód."""
    return _SEPARATORS.sub("", str(code)).upper()


def set_other_codes(c, item_id, other_codes):
    """Ďalšie kódy artikla s druhom {druh: [kódy]} (P3.3: katalóg, PLU, OE, TecDoc, zákaznícky…) — celý zoznam.
    Na rozdiel od čiarových kódov nemusia byť jedinečné: jeden OE kód má viac artiklov rôznych výrobcov."""
    if not isinstance(other_codes, dict):
        raise DomainError("bad_payload", "Ďalšie kódy artikla sú {druh: [kódy]}")
    want = set()
    for kind, codes in other_codes.items():
        kind = str(kind).strip().lower()
        if not _KIND.fullmatch(kind):
            raise DomainError("bad_payload", f"Druh kódu {kind!r} má 1 až 20 znakov a–z, 0–9 alebo _")
        if not isinstance(codes, list):
            raise DomainError("bad_payload", f"Kódy druhu {kind} sú zoznam")
        for code in codes:
            key = code_key(code)
            if not 1 <= len(key) <= 64 or not key.isprintable():
                raise DomainError("bad_payload", f"Kód {code!r} ({kind}) má mať 1 až 64 tlačiteľných znakov")
            want.add((kind, key))
    if len(want) > MAX_OTHER_CODES:
        raise DomainError("bad_payload", f"Artikel má najviac {MAX_OTHER_CODES} ďalších kódov")
    have = {(r.kind, r.code) for r in c.all(f"SELECT kind, code FROM {S}.item_code WHERE item_id = %(i)s",
                                           {"i": item_id})}
    for kind, code in sorted(have - want):
        c.execute(f"DELETE FROM {S}.item_code WHERE item_id = %(i)s AND kind = %(k)s AND code = %(c)s",
                  {"i": item_id, "k": kind, "c": code})
    for kind, code in sorted(want - have):
        insert(c, "item_code", dict(item_id=item_id, kind=kind, code=code), returning=False)


def set_item_image(c, ctx, *, erp_system_id, erp_code, data_base64=None, content_type=None, seq=1):
    """Fotka artikla (design/17 V-K6: fotky v detaile tovaru na čítačke) podľa kódu v ERP; seq = poradie fotky
    (1 = hlavná). data_base64 None = fotku zmaž. Tá istá fotka znova nič nemení (adaptér môže posielať všetko)."""
    code = normalize_code(erp_code)
    item_id = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                       {"e": erp_system_id, "c": code})
    if item_id is None:
        raise DomainError("not_found", f"Artikel s kódom {code} v sklade nie je — najprv kmeňové dáta artikla")
    if not 1 <= seq <= IMAGE_SEQ_MAX:
        raise DomainError("bad_payload", f"Poradie fotky je 1 až {IMAGE_SEQ_MAX}")
    lock(c, "item", item_id, "Artikel")
    p = {"i": item_id, "q": seq}
    old = c.scalar(f"SELECT sha256 FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
    if data_base64 is None:
        if old is not None:
            c.execute(f"DELETE FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
        return {"item_id": item_id, "seq": seq, "changed": old is not None}
    try:
        data = base64.b64decode(data_base64, validate=True)
    except (binascii.Error, ValueError):
        raise DomainError("bad_payload", "Fotka nie je v base64") from None
    magic = IMAGE_TYPES.get(content_type)
    if magic is None:
        raise DomainError("bad_payload", f"Fotka je {', '.join(IMAGE_TYPES)}")
    if not data.startswith(magic) or (content_type == "image/webp" and data[8:12] != b"WEBP"):
        raise DomainError("bad_payload", f"Obsah fotky nie je {content_type}")
    if len(data) > IMAGE_MAX:
        raise DomainError("bad_payload", f"Fotka má najviac {IMAGE_MAX // 1_000_000} MB")
    sha = hashlib.sha256(data).hexdigest()
    if old == sha:
        return {"item_id": item_id, "seq": seq, "changed": False}
    if old is not None:
        c.execute(f"DELETE FROM {S}.item_image WHERE item_id = %(i)s AND seq = %(q)s", p)
    insert(c, "item_image", dict(item_id=item_id, seq=seq, content_type=content_type, data=data,
                                 size_bytes=len(data), sha256=sha), returning=False)
    return {"item_id": item_id, "seq": seq, "changed": True, "sha256": sha}


def set_item_handling(c, ctx, *, item_id, pack_qty=None, critical=False):
    """design/17 V-P1/V-P2/V-P3: kusy v balení (None = tovar sa nebalí po viac kusoch) a kritická položka (pred
    potvrdením počtu druhá otázka „kusy, nie balenia?“). ERP ich často nemá — nastavuje ich vedúci alebo kancelária pri
    akomkoľvek artikli, aj z ERP; ERP ich prepíše, iba keď ich samo pošle."""
    one(c, f"SELECT id FROM {S}.item WHERE id = %(i)s", {"i": item_id}, f"Artikel {item_id}")
    pack = None if pack_qty is None else quantity(pack_qty, what="Počet kusov v balení")
    lock(c, "item", item_id, "Artikel")
    update(c, "item", item_id, {"pack_qty": pack, "critical": bool(critical), "updated_at": DBNOW})
    return {"item_id": item_id, "pack_qty": pack, "critical": bool(critical)}


def learn_barcode(c, ctx, *, item_id, barcode):
    """Z75: neznámy čiarový kód zo skenu priradí obsluha k artiklu (učenie EAN, napr. pri preskladnení). Iba artiklu
    systému s dokladmi v Stowmeshi (LOCAL_DOCS) — kmeň z ERP posiela kódy sám. Kód, ktorý by sken nerozlíšil (kód
    iného artikla aj v inom tvare GTIN, SKU, kód lokácie, prevzatý štítok, tvar nálepky), sa odmietne. GS1 s AI 01
    sa uloží ako GTIN-14. Kód, ktorý artikel už má, nič nezmení."""
    require_role(c, ctx, "receiver", "office", "supervisor")
    it = one(c, f"SELECT id, sku, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id}, f"Artikel {item_id}")
    erp = c.column(f"SELECT e.id FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id "
                   f"WHERE r.item_id = %(i)s AND {LOCAL_DOCS} ORDER BY e.id", {"i": it.id})
    if not erp:
        raise DomainError("erp_owner", f"Čiarové kódy artikla {it.sku} posiela ERP")
    if not it.is_active:
        raise DomainError("bad_state", f"Artikel {it.sku} je vyradený")
    s = raw_scan(_code_text(barcode))
    cands = barcode_candidates(s)
    code = next((x for x in cands[1:] if len(x) == 14), s) if len(s) > 14 else s
    if not _barcode_ok(code):
        raise DomainError("bad_payload", "Čiarový kód musí mať 4 až 64 tlačiteľných znakov a nesmie mať tvar nálepky")
    lock(c, "erp_system", erp[0], "Systém ERP")        # dve priradenia toho istého kódu naraz
    lock(c, "item", it.id, "Artikel")
    p = {"i": it.id, "s": s, "l": scanned_code(s)}
    lst = in_list("b", cands, p)
    have = c.column(f"SELECT item_id FROM {S}.item_barcode WHERE barcode IN ({lst})", p)
    if it.id in have:
        return {"item_id": it.id, "barcode": code, "added": False}
    clash = (have or c.column(f"SELECT id FROM {S}.item WHERE sku = %(s)s AND id <> %(i)s", p)
             or c.column(f"SELECT id FROM {S}.location WHERE code = %(l)s", p)
             or c.column(f"SELECT code FROM {S}.tag_import WHERE code = %(l)s", p))
    if clash:
        raise DomainError("duplicate_doc", f"Kód {s} je už čiarovým kódom, SKU, lokáciou alebo štítkom")
    insert(c, "item_barcode", dict(item_id=it.id, barcode=code, learned_by=ctx.user_id, learned_at=DBNOW),
           returning=False)
    return {"item_id": it.id, "barcode": code, "added": True}


def save_item(c, ctx, *, erp_system_id, sku, name, item_id=None, uom="ks", weight_kg=None, volume_l=None,
              tag_tracked=False, is_active=True, barcodes=None, fragile=False, category=None, min_qty=None,
              purchase_price=None, currency=None):
    """Z70: artikel skladu bez ERP (systém ERP s adaptérom none) zakladá a mení kancelária v Stowmeshi.
    Kód v ERP = SKU. item_id None = nový artikel (SKU nesmie existovať), inak zmena celého záznamu (category,
    min_qty a cena None = bez kategórie/minima/ceny; barcodes None = kódy nemeniť). SKU sa mení iba artiklu bez pohybov
    a bez riadkov dokladov — inak by história a doklady ukazovali na iný kód."""
    require_role(c, ctx, "office", "admin")
    erp = one(c, f"SELECT id, code, owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id},
              f"Systém ERP {erp_system_id}")
    if not own_master(c, erp.id):
        raise DomainError("erp_owner", f"Artikle systému ERP {erp.code} prichádzajú z ERP")
    sku = str(sku).strip()
    if not 1 <= len(sku) <= 40 or not str(name).strip():
        raise DomainError("item_required", "Artikel potrebuje SKU (1–40 znakov) a názov")
    code = normalize_code(sku)
    price, cur = _price(purchase_price, currency)
    lock(c, "erp_system", erp.id, "Systém ERP")      # dve založenia toho istého SKU naraz
    taken = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                     {"e": erp.id, "c": code})
    if taken is None:
        taken = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s",
                         {"o": erp.owner_id, "s": sku})
    if item_id is None:
        if taken is not None:
            raise DomainError("duplicate_doc", f"Artikel so SKU {sku} už existuje ({taken})")
    else:
        old = c.scalar(f"SELECT erp_code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                       {"e": erp.id, "i": item_id})
        if old is None:
            raise DomainError("not_found", f"Artikel {item_id} v sklade {erp.code} nie je")
        if taken is not None and taken != item_id:
            raise DomainError("duplicate_doc", f"SKU {sku} už má iný artikel ({taken})")
        if old != code:
            lock(c, "item", item_id, "Artikel")
            p = {"i": item_id}
            used = c.scalar(f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {S}.stock_movement WHERE item_id = %(i)s) "
                            f"OR EXISTS (SELECT 1 FROM {S}.inbound_line WHERE item_id = %(i)s) "
                            f"OR EXISTS (SELECT 1 FROM {S}.outbound_line WHERE item_id = %(i)s) "
                            "THEN 1 ELSE 0 END", p)
            if used:
                raise DomainError("bad_state", f"Artikel {item_id} už má pohyby alebo doklady — SKU sa nedá zmeniť")
            c.execute(f"UPDATE {S}.erp_item_ref SET erp_code = %(c)s WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                      {"c": code, "e": erp.id, "i": item_id})
    r = upsert_item(c, ctx, erp_system_id=erp.id, erp_code=code, sku=sku, name=name, uom=uom, weight_kg=weight_kg,
                    volume_l=volume_l, tag_tracked=tag_tracked, is_active=is_active, fragile=bool(fragile))
    if barcodes is not None:
        skipped = set_barcodes(c, r["item_id"], barcodes, keep_learned=False)
        r = {**r, **({"skipped_barcodes": skipped} if skipped else {})}
    min_qty = None if min_qty is None else quantity(min_qty, zero=True, what="Minimálne množstvo")
    update(c, "item", r["item_id"], {"category": _category(category), "min_qty": min_qty, "purchase_price": price,
                                     "currency": cur})
    return {**r, "sku": sku}


_TAG_LIKE = re.compile(r"TG[0-9]{10}")            # tvar nálepky (item_barcode_ck2) — kód by sa s ňou plietol


def _code_text(b):
    """S4: None z Pythonu je prázdny (zlý) kód, nie text "None"."""
    return "" if b is None else str(b).strip()


def _barcode_ok(b):
    """Tie isté pravidlá ako CHECK item_barcode (Y5): 4 až 64 tlačiteľných znakov v BMP (SQL Server
    DATALENGTH = 2*LEN), nie tvar nálepky."""
    return (4 <= len(b) <= 64 and b.isprintable() and all(ord(ch) <= 0xFFFF for ch in b)
            and not _TAG_LIKE.fullmatch(b))


def _not_tags(c, codes):
    """Z72: prevzatý kód štítka (tag_import) nie je čiarový kód artikla — sken by nebol jednoznačný."""
    if not codes:
        return codes
    p = {}
    tags = set(c.column(f"SELECT code FROM {S}.tag_import WHERE code IN ({in_list('b', codes, p)})", p))
    return [b for b in codes if b not in tags]


def set_barcodes(c, item_id, barcodes, *, keep_learned=True):
    """Celý zoznam čiarových kódov artikla (chýbajúce sa zmažú, nové pridajú). U10: neplatný kód (mimo 4 až 64
    tlačiteľných znakov) sa vynechá a vráti — artikel aj jeho doklady kvôli nemu nečakajú. Keď nie je platný ani
    jeden z poslaných kódov, kódy artikla ostanú bez zmeny (Y5). Z79: zoznam z kmeňa (správa item) nahrádza iba kódy
    kmeňa — kód naučený zo skenu (Z75, learned_by) ostane; kancelária (save_item, keep_learned=False) mení všetky.
    Vráti vynechané kódy."""
    if isinstance(barcodes, (str, bytes)) or not hasattr(barcodes, "__iter__"):
        raise DomainError("bad_payload", "Čiarové kódy sú zoznam")
    given = sorted({_code_text(b) for b in barcodes})    # Q5: prázdny text je zlý kód, nie „bez kódov“
    wanted = _not_tags(c, [b for b in given if _barcode_ok(b)])
    if given and not wanted:              # Y5: zoznam iba zo zlých kódov je chyba zdroja, nie „zmaž všetky“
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
