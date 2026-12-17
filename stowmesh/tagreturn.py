"""Vrátenie vydanej nálepky (Z82): tovar s nálepkou, ktorý podľa záznamov zo skladu odišiel (výdaj v Stowmeshi alebo
ešte v pôvodnom systéme), sa znova našiel na polici — skladník ho naskladní späť na miesto, kde stojí.

- import_issued_tags: register nálepiek vydaných v pôvodnom systéme (kód, artikel, vydané množstvo, dátum a komu);
  kód sa zároveň prevezme ako cudzí štítok (Z72), aby po vrátení platil ako nálepka;
- tag_return: najviac vydané množstvo; zapíše pohyb tag_return (zásoba odnikiaľ na nálepku) a riadok tag_return
  s pôvodným výdajom, kto a kedy vrátil; nálepka sa založí alebo presunie na miesto;
- cancel_tag_return: vedúci vrátenie zruší, kým je na nálepke celé vrátené množstvo a nič z neho nie je rezervované —
  pohyb tag_return zásobu odoberie a nálepka je znova vydaná (dá sa vrátiť znova).

Nič z toho nejde automaticky do ERP (Z69 — rozdiely iba dávkou, ktorú skontroluje človek).
"""
from .core import (DBNOW, PICKABLE, S, DomainError, add_stock, find_tag, goods_target, in_list, insert, lock, lock_stock,
                   move, normalize_code, one, parse_tag, quantity, require_role, take_stock, update)
from .stockops import _LOC_CODE, _TAG_FORM, take_over_codes

COMMANDS = ("import_issued_tags", "tag_return", "cancel_tag_return")

MAX_TO = 200            # tag_issued.issued_to


def issued_tag(c, code):
    """Výdaj, ktorým nálepka `code` odišla zo skladu a ktorý sa dá vrátiť, alebo None (nálepka má zásobu, nebola
    vydaná alebo už je vrátená). Dict: code, warehouse_id, item_id, sku, name, uom, qty (vydané), issued_on,
    issued_to, source, tag_issued_id | issue_id, tag_id (existujúca lokácia nálepky alebo None)."""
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
    # výdaj v Stowmeshi: posledný odchod tovaru z nálepky bol výdaj (zrušené vrátenie sa nepočíta)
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
    """Register nálepiek vydaných v pôvodnom systéme: issued_lines = [{code, item_code (SKU alebo kód v ERP), qty
    (vydané), issued_on, issued_to (komu/projekt)}]. Kód už registrovaný alebo nálepka, ktorú Stowmesh má, sa
    preskočí (skipped). Riadok, ktorý sa prevziať nedá (zlé údaje, tvar kódu, kód je lokáciou/čiarovým kódom/SKU,
    neznámy artikel), je v refused {kód: dôvod} — staré záznamy bývajú neúplné a jeden zlý nesmie zastaviť ostatné.
    Kódy sa prevezmú ako cudzie štítky (Z72)."""
    from datetime import date
    require_role(c, ctx, "office", "admin", "integration")
    if isinstance(issued_lines, (str, bytes)) or not issued_lines:
        raise DomainError("bad_payload", "Riadky sú neprázdny zoznam")
    src = str(source or "").strip()
    if not 1 <= len(src) <= 40:
        raise DomainError("bad_payload", "Zdroj kódov má 1 až 40 znakov")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}")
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
            refused[code or str(ln)[:40]] = "zlé údaje riadku"
            continue
        if not _LOC_CODE.fullmatch(code) or _TAG_FORM.fullmatch(code):
            refused[code] = "tvar kódu štítka (1 až 20 znakov A–Z, 0–9, '-', nie TG…)"
            continue
        rows[code] = (item_code, q, day, (str(ln.get("issued_to") or "").strip()[:MAX_TO]) or None)
    todo = {}
    if rows:
        p = {}
        lst = in_list("k", list(rows), p)
        skip = set(c.column(f"SELECT code FROM {S}.tag_issued WHERE code IN ({lst})", p))
        # nálepku, ktorú Stowmesh už má, sleduje sám (aj jej výdaj v Stowmeshi)
        skip |= set(c.column(f"SELECT code FROM {S}.location WHERE kind = 'tag' AND code IN ({lst})", p))
        clash = set()
        for sql in (f"SELECT code FROM {S}.location WHERE kind <> 'tag' AND code IN ({lst})",
                    f"SELECT barcode FROM {S}.item_barcode WHERE barcode IN ({lst})",
                    f"SELECT sku FROM {S}.item WHERE sku IN ({lst})"):
            clash.update(c.column(sql, p))
        for k in sorted(clash - skip):
            refused[k] = "kód je už lokáciou, čiarovým kódom alebo SKU"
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
                refused[k] = f"neznámy alebo nejednoznačný artikel {v[0]}"
                del todo[k]
    if todo:
        take_over_codes(c, ctx, list(todo), src)
    for code, (item_code, q, day, to) in todo.items():
        insert(c, "tag_issued", dict(warehouse_id=warehouse_id, code=code, item_id=next(iter(items[item_code])),
                                     qty=q, issued_on=day, issued_to=to, source=src, imported_by=ctx.user_id),
               returning=False)
    return {"imported": len(todo), "skipped": sorted(set(rows) - set(todo) - set(refused)), "refused": refused}


def tag_return(c, ctx, *, tag_code, to_location_id, qty):
    """Vráti vydanú nálepku na miesto to_location_id (najviac vydané množstvo). Nálepka, ktorá nie je vydaná alebo
    má zásobu, sa odmietne (not_issued) — taká sa presúva príkazom tag_move."""
    code = normalize_code(tag_code)
    q = quantity(qty)
    tag = find_tag(c, code)
    if tag is not None:
        tag = lock(c, "location", tag.id, "Nálepka")
    got = issued_tag(c, code)
    if got is None:
        raise DomainError("not_issued", f"Nálepka {code} nie je vydaná — nie je čo vrátiť")
    if q > got["qty"]:
        raise DomainError("bad_qty", f"Vrátiť sa dá najviac {got['qty']} — toľko bolo na nálepke {code} vydané",
                          data={"max": str(got["qty"])})
    dest = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, "Lokácia")
    if dest.kind == "tag":
        raise DomainError("bad_location", f"Nálepku nemožno vrátiť do nálepky {dest.code}")
    if dest.warehouse_id != got["warehouse_id"]:
        raise DomainError("bad_location", f"Nálepka {code} patrí inému skladu")
    goods_target(c, dest, dest.warehouse_id)
    wh, item = dest.warehouse_id, got["item_id"]
    if tag is None:
        parse_tag(c, code)                                  # cudzí kód je prevzatý (import_issued_tags)
        tid = insert(c, "location", dict(warehouse_id=wh, code=code, kind="tag", parent_id=dest.id,
                                         parent_kind=dest.kind, tag_item_id=item))
    else:
        tid = tag.id
        if tag.parent_id != dest.id:
            update(c, "location", tid, {"parent_id": dest.id, "parent_kind": dest.kind})
            insert(c, "tag_move", dict(warehouse_id=wh, tag_id=tid, from_parent_id=tag.parent_id, to_parent_id=dest.id,
                                       reason="tag_return", user_id=ctx.user_id, device_id=ctx.device_id,
                                       session_id=ctx.session_id, client_step_id=ctx.client_step_id))
    lot_id = insert(c, "lot", dict(item_id=item))
    sid = add_stock(c, ctx, wh, item, lot_id, q, location_id=tid)
    move(c, ctx, "tag_return", wh, item, lot_id, q, to_location_id=tid, stock_to_id=sid)
    rid = insert(c, "tag_return", dict(warehouse_id=wh, tag_id=tid, item_id=item, lot_id=lot_id, qty=q,
                                       tag_issued_id=got["tag_issued_id"], issue_id=got["issue_id"],
                                       to_location_id=dest.id, user_id=ctx.user_id, device_id=ctx.device_id,
                                       session_id=ctx.session_id, client_step_id=ctx.client_step_id))
    refilled = []
    if dest.kind in PICKABLE:                                # P4: vrátený tovar na regáli sa dá rezervovať
        from .outbound import refill_short
        refilled = refill_short(c, ctx, wh, [item])
    return {"tag_return_id": rid, "tag_id": tid, "tag_code": code, "location_id": dest.id, "qty": q,
            "refilled": refilled}


def cancel_tag_return(c, ctx, *, tag_return_id):
    """Zruší vrátenie: celé vrátené množstvo musí byť na nálepke voľné (nič vychystané, presunuté ani rezervované)."""
    require_role(c, ctx, "office", "supervisor")
    r = lock(c, "tag_return", tag_return_id, "Naskladnenie späť")
    if r.cancelled_at is not None:
        raise DomainError("already_cancelled", "Naskladnenie späť je už zrušené")
    sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(t)s AND lot_id = %(l)s AND hold_code IS NULL",
                   {"t": r.tag_id, "l": r.lot_id})
    st = lock_stock(c, [sid])[sid] if sid else None
    if st is None or st.qty < r.qty or st.qty - st.allocated_qty < r.qty:
        raise DomainError("stock_changed", "Tovar naskladnený späť sa medzitým použil (vychystal, presunul alebo rezervoval) "
                                           "— naskladnenie späť sa už nedá zrušiť")
    take_stock(c, st.id, r.qty)
    move(c, ctx, "tag_return", r.warehouse_id, r.item_id, r.lot_id, r.qty, from_location_id=r.tag_id,
         stock_from_id=st.id, reason_code="cancel")
    update(c, "tag_return", r.id, {"cancelled_by": ctx.user_id, "cancelled_at": DBNOW})
    return {"tag_return_id": r.id, "cancelled": True}
