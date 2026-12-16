"""Priebežná inventúra (4.10, 4.12): oprávnenie namiesto schvaľovania (Z1), rozdiel hneď do zásoby (Z5),
kolá s vlastnou identitou (Z4), snímka a verzia obsahu pri každom zadaní (Z3, Z33), pripočítať/opraviť (Z18),
prepočet pri pohybe medzi zadaniami (Z20), rozsah lokácia/artikel (Z19), prah prebytku (Z21), nálepky (Z32)."""
from decimal import Decimal

from .core import (PICKABLE, S, D, DBNOW, DomainError, Replan, Signal, add_replan, add_stock, effective, find_tag,
                   has_role, in_list, insert, location, lock, lock_stock, locked, move, new_status, one, parse_tag,
                   QTY_MAX, SUM_MAX, quantity, require_role, set_status, setting, signal, snapshot, take_stock, update)

COMMANDS = ("create_count", "count_scan", "finish_location")
COUNT_ROLES = ("counter", "supervisor")


def _new_count_location(c, ctx, doc_id, wh, loc, *, scope="full", item_id=None, parent_id=None, status="pending"):
    if effective(c, loc.id).effective_kind == "loan":     # M4: každá cesta k počítaniu (aj prepočet zo signálu)
        raise DomainError("bad_location", "Lokácia výpožičiek sa neinventarizuje — kontrolou je prehľad výpožičiek")
    vals = dict(count_id=doc_id, warehouse_id=wh, location_id=loc.id, location_kind=loc.kind, parent_id=parent_id,
                scope=scope, item_id=item_id, status=status)
    if status == "counting":
        vals["started_at"] = DBNOW
    clid = insert(c, "count_location", vals)
    new_status(c, ctx, "count_location", clid, status)
    return clid


def ensure_recount(c, ctx, wh, location_id, item_id, kind="recount", only_if_free=False):
    """Prepočet jedného artikla (Z19) na lokácii regálu; ak tam už je otvorené kolo, ktoré ho pokrýva, vráti ho
    (only_if_free: vtedy None — priebežná inventúra sa neponúkne, ak na lokácii už beží počítanie)."""
    row = c.one(f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s AND parent_id IS NULL "
                "AND status IN ('pending', 'counting') AND (scope = 'full' OR item_id = %(i)s) ORDER BY id",
                {"l": location_id, "i": item_id})
    if row:
        return None if only_if_free else row.id
    loc = location(c, location_id)
    doc = insert(c, "count_doc", dict(warehouse_id=wh, kind=kind, created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    return _new_count_location(c, ctx, doc, wh, loc, scope="item", item_id=item_id)


def create_count(c, ctx, *, warehouse_id, location_ids, kind="cyclic", scope="full", item_id=None):
    require_role(c, ctx, *COUNT_ROLES)
    if (scope == "item") != (item_id is not None):
        raise DomainError("bad_scope", "Rozsah 'item' vyžaduje artikel")
    cid = insert(c, "count_doc", dict(warehouse_id=warehouse_id, kind=kind, created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", cid, "planned")
    rows = []
    for lid in sorted(set(location_ids)):
        loc = location(c, lid)
        if loc.warehouse_id != warehouse_id:
            raise DomainError("bad_location", f"Lokácia {loc.code} nie je v sklade inventúry (Z7)")
        if loc.kind == "tag":
            raise DomainError("bad_location", "Nálepka sa počíta v kole lokácie, na ktorej je (Z32)")
        if loc.kind == "loan":
            raise DomainError("bad_location", "Lokácia výpožičiek sa neinventarizuje — kontrolou je prehľad výpožičiek")
        rows.append(_new_count_location(c, ctx, cid, warehouse_id, loc, scope=scope, item_id=item_id))
    return {"count_id": cid, "count_location_ids": rows}


def _ensure_entry(c, clid, item_id):
    rows = locked(c, "count_entry", "count_location_id = %(c)s AND item_id = %(i)s", {"c": clid, "i": item_id})
    if rows:
        return rows[0]
    eid = insert(c, "count_entry", dict(count_location_id=clid, item_id=item_id))
    return one(c, f"SELECT * FROM {S}.count_entry WHERE id = %(id)s", {"id": eid}, "Zadanie")


def _claim_tag(c, ctx, doc, parent_row, tag):
    """Z32: nálepka v kole = vlastný riadok; unikátny index (location_id WHERE counting) zaručí jedno kolo naraz."""
    other = c.one(f"SELECT * FROM {S}.count_location WHERE location_id = %(t)s AND status = 'counting'", {"t": tag.id})
    if other:
        return other
    clid = _new_count_location(c, ctx, doc.id, doc.warehouse_id, tag, scope=parent_row.scope,
                               item_id=parent_row.item_id, parent_id=parent_row.id, status="counting")
    _ensure_entry(c, clid, tag.tag_item_id)
    return one(c, f"SELECT * FROM {S}.count_location WHERE id = %(id)s", {"id": clid}, "Kolo")


def _start(c, ctx, doc, row):
    """Prvý sken lokácie: kolo začne (Z2 — iné kolo na nej nesmie bežať) a zapamätajú sa evidované artikle
    a nálepky (Z4, N7: tie, ktoré mali zásobu pri prvom skene)."""
    if row.status != "pending":
        return row
    busy = c.one(f"SELECT count_id FROM {S}.count_location WHERE location_id = %(l)s AND status = 'counting'",
                 {"l": row.location_id})
    if busy:
        raise DomainError("location_busy", f"Lokáciu práve počíta inventúra {busy.count_id}")
    set_status(c, ctx, "count_doc", doc.id, doc.status, "counting")
    set_status(c, ctx, "count_location", row.id, "pending", "counting",
               extra={"started_at": DBNOW, "counted_by": ctx.user_id})
    p = {"l": row.location_id}
    item_filter = ""
    if row.scope == "item":
        p["i"] = row.item_id
        item_filter = "AND item_id = %(i)s"
    for item_id in c.column(f"SELECT DISTINCT item_id FROM {S}.stock WHERE location_id = %(l)s AND qty > 0 "
                            f"{item_filter} ORDER BY item_id", p):
        _ensure_entry(c, row.id, item_id)
    row = one(c, f"SELECT * FROM {S}.count_location WHERE id = %(id)s", {"id": row.id}, "Kolo")
    for tag in c.all(f"SELECT l.* FROM {S}.location l WHERE l.parent_id = %(l)s AND l.kind = 'tag' "
                     f"{'AND l.tag_item_id = %(i)s' if row.scope == 'item' else ''} "
                     f"AND EXISTS (SELECT 1 FROM {S}.stock s WHERE s.location_id = l.id AND s.qty > 0) ORDER BY l.id", p):
        _claim_tag(c, ctx, doc, row, tag)
    return row


def _parent_row(c, count_id, location_id):
    rows = locked(c, "count_location", "count_id = %(c)s AND location_id = %(l)s AND parent_id IS NULL "
                                       "AND status IN ('pending', 'counting')", {"c": count_id, "l": location_id})
    if not rows:
        raise DomainError("not_found", f"Lokácia {location_id} nemá v inventúre {count_id} otvorené kolo")
    return rows[0]


def _other_counter(c, ctx, row):
    """Z81: neistý artikel prepočíta niekto iný, než kto ho dvakrát počítal (vedúci smie aj sám)."""
    who = c.all(f"SELECT entered_by, check_by FROM {S}.count_entry WHERE recount_location_id = %(r)s", {"r": row.id})
    if any(ctx.user_id in (w.entered_by, w.check_by) for w in who) and not has_role(c, ctx.user_id, "supervisor"):
        raise DomainError("other_counter", "Tento artikel si už počítal dvakrát — prepočíta ho niekto iný")


def count_scan(c, ctx, *, count_id, location_id, qty, item_id=None, mode="set", from_qty=None, tag_code=None):
    """Zadanie počtu (naslepo). mode: add = pripočítať, set = opraviť na, recount = celý artikel znova (Z18, Z20);
    Z81: check = kontrolné počítanie nesediaceho počtu (súčet sa nemení), not_found = nezadaný evidovaný artikel
    skladník hľadal a nenašiel (0, zároveň kontrola). from_qty = súčet, ktorý skladník videl; ak sa medzitým zmenil,
    krok sa odmietne (N8)."""
    require_role(c, ctx, *COUNT_ROLES)
    q = quantity(qty, zero=True, maximum=SUM_MAX, what="Počet")
    seen = None if from_qty is None else quantity(from_qty, zero=True, maximum=SUM_MAX, what="from_qty")
    if mode not in ("add", "set", "recount", "check", "not_found"):
        raise DomainError("bad_mode", "Režim je add, set, recount, check alebo not_found")
    if mode == "not_found" and q != 0:
        raise DomainError("bad_qty", "Nenašiel som = počet 0")
    doc = lock(c, "count_doc", count_id, "Inventúra")
    if doc.status not in ("planned", "counting"):
        raise DomainError("bad_state", f"Inventúra {count_id} je {doc.status}")
    row = _parent_row(c, count_id, location_id)
    _other_counter(c, ctx, row)
    parent = _start(c, ctx, doc, row)
    target = parent
    if tag_code:
        code = parse_tag(c, tag_code)
        tag = find_tag(c, code)
        if tag is None:
            raise DomainError("unknown_tag", f"Nálepka {code} nie je v systéme — tovar spočítaj bez nálepky",
                              signals=[Signal(doc.warehouse_id, location_id, item_id, "found_here", note=code)])
        if item_id is not None and item_id != tag.tag_item_id:
            raise DomainError("wrong_item", f"Nálepka {code} patrí inému artiklu")
        item_id = tag.tag_item_id
        if parent.scope == "item" and parent.item_id != item_id:
            raise DomainError("out_of_scope", "Kolo počíta iný artikel")
        if mode in ("check", "not_found") and tag.parent_id != location_id:
            raise DomainError("bad_state", f"Nálepka {code} je podľa systému inde — tu sa nepočíta")
        child = _claim_tag(c, ctx, doc, parent, tag)
        if tag.parent_id != location_id:                 # nájdená inde, než eviduje systém — presun, nie rozdiel
            from .stockops import tag_move
            tag_move(c, ctx, tag_code=code, to_location_id=location_id, reason="found_in_count",
                     count_location_id=child.id)
        target = lock(c, "count_location", child.id, "Kolo nálepky")
    else:
        if item_id is None:
            raise DomainError("item_required", "Chýba artikel")
        if parent.scope == "item" and parent.item_id != item_id:
            raise DomainError("out_of_scope", "Kolo počíta iný artikel")
    entry = _ensure_entry(c, target.id, item_id)
    if seen is not None and seen != entry.qty_counted:
        raise DomainError("count_conflict", f"Medzitým zadal niekto iný — súčet je {entry.qty_counted}",
                          data={"qty_counted": entry.qty_counted})
    exp, ver = snapshot(c, target.location_id, item_id)
    entered = entry.entries > 0 and not entry.needs_recount
    if mode == "check":
        return _check(c, ctx, target, entry, q, exp, ver, entered)
    if mode == "not_found" and entered:
        raise DomainError("bad_state", "Artikel už je spočítaný — oprav počet")
    first = entry.entries == 0 or mode in ("recount", "not_found")
    new = quantity(entry.qty_counted + q if mode == "add" and not first else q, zero=True, maximum=SUM_MAX,
                   what="Súčet počtu")
    if new - exp > QTY_MAX:                              # prebytok ide jedným pohybom do jedného riadku zásoby
        raise DomainError("bad_qty", f"Počet {new} je o viac ako {QTY_MAX} nad stavom ({exp}) — skontroluj zadanie")
    moved = (not first) and ver != entry.first_ver
    vals = dict(qty_counted=new, entries=entry.entries + 1, expected_qty=exp, expected_ver=ver,
                entered_by=ctx.user_id, entered_at=DBNOW,       # Z81: nový súčet = kontrola znova; hľadal = kontrola
                check_qty=new if mode == "not_found" else None,
                check_by=ctx.user_id if mode == "not_found" else None)
    if first:
        vals.update(first_ver=ver, needs_recount=False)
    elif moved:
        vals["needs_recount"] = True                     # Z20/Z33: pohyb medzi zadaniami -> prepočítať celý
    if mode == "set" and entry.entries > 0:
        vals["edits"] = entry.edits + 1
    update(c, "count_entry", entry.id, vals)
    insert(c, "count_entry_log", dict(count_entry_id=entry.id, mode=mode, qty=q, from_qty=entry.qty_counted,
                                      to_qty=new, expected_qty=exp, expected_ver=ver, moved_between=moved,
                                      user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                                      client_step_id=ctx.client_step_id))
    needs = vals.get("needs_recount", entry.needs_recount and not first)
    return {"entry_id": entry.id, "count_location_id": target.id, "qty_counted": new, "needs_recount": needs}


def _check(c, ctx, target, entry, q, exp, ver, entered):
    """Z81: kontrolné počítanie (naslepo) artikla, ktorého súčet nesedí so stavom; súčet sa nemení. Pohyb od zadania
    = počítať celý artikel znova (Z20)."""
    if not entered:
        raise DomainError("bad_state", "Tovar sa medzitým hýbal — spočítaj artikel celý znova" if entry.needs_recount
                          else "Artikel ešte nie je spočítaný — najprv zadaj počet")
    moved = ver != entry.first_ver
    vals = ({"needs_recount": True, "check_qty": None, "check_by": None} if moved
            else {"check_qty": q, "check_by": ctx.user_id})
    update(c, "count_entry", entry.id, vals)
    insert(c, "count_entry_log", dict(count_entry_id=entry.id, mode="check", qty=q, from_qty=entry.qty_counted,
                                      to_qty=entry.qty_counted, expected_qty=exp, expected_ver=ver, moved_between=moved,
                                      user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                                      client_step_id=ctx.client_step_id))
    return {"entry_id": entry.id, "count_location_id": target.id, "qty_counted": entry.qty_counted,
            "needs_recount": moved}


# ------------------------------------------------------------------ ukončenie lokácie

def _threshold_hit(c, wh, expected, net):
    if net <= 0:
        return False
    if expected <= 0:
        return net > D(setting(c, wh, "surplus_qty"))
    return net * 100 / expected > D(setting(c, wh, "surplus_pct"))


def _ensure_hold_code(c, code, name):
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code}):
        insert(c, "hold_code", dict(code=code, name=name), returning=False)


def _surplus_lot(c, item_id, live):
    """Dávka prebytku (R4): dávka živej zásoby artikla na lokácii, ak nečaká na potvrdenie ERP; inak vlastná
    dávka inventúry bez príjmu — hneď rezervovateľná, FIFO dátum najstaršej živej dávky artikla (inak dnešok)
    a dátum spotreby tej, ktorá expiruje najskôr (P1: opatrnejší odhad).
    Cudzia dávka príjmu by nájdený tovar zablokovala a príjmu by pripísala kusy, ktoré neprišli."""
    if live:
        p = {}
        ok = c.scalar(f"SELECT MAX(id) FROM {S}.lot WHERE id IN ({in_list('l', [r.lot_id for r in live], p)}) "
                      "AND (receipt_part_id IS NULL OR erp_confirmed_at IS NOT NULL)", p)
        if ok is not None:
            return ok
    r = c.one(f"SELECT MIN(lt.fifo_date) AS fifo, MIN(lt.best_before) AS bb FROM {S}.lot lt "
              f"JOIN {S}.stock st ON st.lot_id = lt.id WHERE lt.item_id = %(i)s AND st.qty > 0 "
              "AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)", {"i": item_id})
    return insert(c, "lot", dict(item_id=item_id, best_before=r.bb, **({"fifo_date": r.fifo} if r.fifo else {})))


def _apply(c, ctx, doc, cl, e, counted, rows, hold_surplus):
    """Rozdiel jedného artikla na lokácii/nálepke: nový stav = súčasný + (napočítané − snímka posledného zadania).
    Manko na rezervovanej zásobe ide do požiadavky na preplánovanie (Z5, N2) — ukončenie nezamyká výdajky."""
    delta = counted - e.expected_qty
    eff = effective(c, cl.location_id)
    held = deferred = Decimal(0)
    here = sorted((r for r in rows if r.location_id == cl.location_id and r.item_id == e.item_id),
                  key=lambda r: r.id, reverse=True)
    if delta > 0:
        live = [r for r in here if r.qty > 0]
        hold = None
        codes = {r.hold_code for r in live}
        if live and len(codes) == 1 and None not in codes:
            hold = codes.pop()                                         # N13: prebytok preberá blokovanie
        if hold is None and (eff.effective_kind == "quarantine" or hold_surplus):
            _ensure_hold_code(c, "COUNT", "Prebytok inventúry nad prahom")
            hold = "COUNT"
        lot_id = _surplus_lot(c, e.item_id, [r for r in live if r.hold_code == hold])
        to_id = add_stock(c, ctx, doc.warehouse_id, e.item_id, lot_id, delta, location_id=cl.location_id, hold=hold)
        move(c, ctx, "count", doc.warehouse_id, e.item_id, lot_id, delta, to_location_id=cl.location_id, to_hold=hold,
             count_id=doc.id, stock_to_id=to_id)
        held = delta if hold else Decimal(0)
    elif delta < 0:
        missing = -delta
        for r in here:
            fresh = c.one(f"SELECT qty, allocated_qty FROM {S}.stock WHERE id = %(id)s", {"id": r.id})
            take = min(fresh.qty - fresh.allocated_qty, missing)
            if take <= 0:
                continue
            take_stock(c, r.id, take)
            move(c, ctx, "count", doc.warehouse_id, e.item_id, r.lot_id, take, from_location_id=cl.location_id,
                 from_hold=r.hold_code, count_id=doc.id, stock_from_id=r.id)
            missing -= take
            if not missing:
                break
        if missing:
            add_replan(c, ctx, Replan(doc.warehouse_id, cl.location_id, e.item_id, None, "count_shortage",
                                      writeoff_qty=missing, count_id=doc.id))
            deferred = missing
    if delta != 0:
        insert(c, "stock_difference", dict(warehouse_id=doc.warehouse_id, count_location_id=cl.id,
                                           location_id=cl.location_id, item_id=e.item_id, expected_qty=e.expected_qty,
                                           counted_qty=counted, delta=delta, edited=e.entries > 1,
                                           held_qty=held, deferred_qty=deferred, user_id=ctx.user_id))
        signal(c, ctx, doc.warehouse_id, eff.effective_id, e.item_id, "count_difference", note=str(delta),
               count_location_id=cl.id)
    for sc in locked(c, "stock_check", "location_id = %(l)s AND item_id = %(i)s AND status = 'open'",
                     {"l": eff.effective_id, "i": e.item_id}):
        update(c, "stock_check", sc.id, {"status": "closed", "closed_at": DBNOW, "count_location_id": cl.id,
                                         "result": "difference" if delta != 0 else "was_there"})
    # expected/counted: čítačka po uzavretí povie, čo sa zapísalo (papierový test 16.12.: po kontrolnom počte nevedel rozdiel)
    return {"location_id": cl.location_id, "item_id": e.item_id, "delta": delta, "held": held, "deferred": deferred,
            "expected": e.expected_qty, "counted": counted}


def _verdict(e, check):
    """Z81: ktorý počet artikla platí — (počet, neistý). Bez kontroly alebo pri zhode so stavom prvý počet; kontrola
    rovnaká ako prvý počet ho potvrdí; kontrola rovnaká ako stav = prvý bol omyl; inak sú tri rôzne čísla."""
    if not check or e.qty_counted == e.expected_qty or e.check_qty == e.qty_counted:
        return e.qty_counted, False
    if e.check_qty == e.expected_qty:
        return e.expected_qty, False
    return None, True


def _items(c, pairs):
    """Artikle (a nálepky) kola pre odpoveď čítačke — bez množstiev (naslepo)."""
    out = []
    for cl, e in pairs:
        sku = c.scalar(f"SELECT sku FROM {S}.item WHERE id = %(i)s", {"i": e.item_id})
        tag = location(c, cl.location_id).code if cl.parent_id is not None else None
        out.append({"item_id": e.item_id, "sku": sku, "tag_code": tag})
    return out


def finish_location(c, ctx, *, count_id, location_id, partial=False):
    """Lokácia spočítaná: rozdiely zadaných artiklov (aj nálepiek kola) sa zapíšu hneď; odnesená nálepka úplnosť
    nekazí (E10). Nezadaný evidovaný artikel alebo nálepka = nedopočítaná lokácia (Z4) a nové kolo.

    Z81 (nastavenie count_check): najprv sa rozhodne o každom nezadanom (not_found alebo partial = zatiaľ preskočiť,
    bez zmeny zásoby), potom sa každý nesediaci počet spočíta ešte raz naslepo (count_scan mode=check); kým to nie
    je, ukončenie sa odmietne a vráti zoznam. Tri rôzne čísla = neistý artikel: zásoba sa nemení a artikel prepočíta
    niekto iný. partial: preskočené artikle (bez signálu a nového kola, okrem kôl prepočtu)."""
    require_role(c, ctx, *COUNT_ROLES)
    doc = lock(c, "count_doc", count_id, "Inventúra")
    if doc.status not in ("planned", "counting"):
        raise DomainError("bad_state", f"Inventúra {count_id} je {doc.status}")
    row = _parent_row(c, count_id, location_id)
    _other_counter(c, ctx, row)
    parent = _start(c, ctx, doc, row)
    doc = lock(c, "count_doc", count_id, "Inventúra")
    children = locked(c, "count_location", "parent_id = %(p)s AND status = 'counting'", {"p": parent.id}, "id")
    rounds = [parent] + children
    entries = {cl.id: c.all(f"SELECT * FROM {S}.count_entry WHERE count_location_id = %(c)s ORDER BY item_id",
                            {"c": cl.id}) for cl in rounds}
    p = {}
    locs = [cl.location_id for cl in rounds]
    rows = list(lock_stock(c, c.column(f"SELECT id FROM {S}.stock WHERE location_id IN ({in_list('l', locs, p)})",
                                       p)).values())

    valid = {cl.id: [e for e in entries[cl.id] if e.entries > 0 and not e.needs_recount] for cl in rounds}
    gone = set()
    for cl in children:
        if not valid[cl.id]:
            tag = location(c, cl.location_id)
            if tag.parent_id != parent.location_id and c.scalar(
                    f"SELECT COUNT(*) FROM {S}.tag_move WHERE tag_id = %(t)s AND from_parent_id = %(p)s",
                    {"t": tag.id, "p": parent.location_id}):
                gone.add(cl.id)
    live = [cl for cl in rounds if cl.id not in gone]
    missing = {cl.id: [e for e in entries[cl.id] if e not in valid[cl.id]] for cl in live}
    check = setting(c, doc.warehouse_id, "count_check") == "1"
    if check:
        todo = [(cl, e) for cl in live for e in missing[cl.id]]
        if todo and not partial:
            raise DomainError("count_open", f"Nespočítané artikle: {len(todo)} — ku každému Nenašiel som alebo "
                              "Zatiaľ preskočiť", data={"items": _items(c, todo)})
        todo = [(cl, e) for cl in live for e in valid[cl.id] if e.qty_counted != e.expected_qty and e.check_qty is None]
        if todo:
            items = _items(c, todo)                   # papierový test 16.12.: „Nesedí počet: 1“ nepovie, ktorý artikel
            raise DomainError("count_check", "Počet nesedí so stavom: "
                              f"{', '.join(str(i.get('sku') or i.get('item_id')) for i in items)} — spočítaj ešte raz",
                              data={"items": items})

    verdict = {e.id: _verdict(e, check) for cl in live for e in valid[cl.id]}
    net, expected = {}, {}
    for cl in live:
        for e in valid[cl.id]:
            counted, unsure = verdict[e.id]
            if not unsure:
                net[e.item_id] = net.get(e.item_id, 0) + (counted - e.expected_qty)
                expected[e.item_id] = expected.get(e.item_id, 0) + e.expected_qty
    hold_items = {i for i in net if _threshold_hit(c, doc.warehouse_id, expected[i], net[i])}   # Z21, E15

    changes, uncertain, incomplete, again = [], [], False, False
    keep = doc.kind in ("recount", "short_pick")     # preskočený artikel kola prepočtu sa nestratí
    for cl in rounds:
        if cl.id in gone:
            set_status(c, ctx, "count_location", cl.id, "counting", "cancelled", "odnesená riadnym presunom")
            continue
        unsure_here = False
        for e in valid[cl.id]:
            counted, unsure = verdict[e.id]
            if unsure:
                uncertain.append((cl, e))
                unsure_here = True
                continue
            ch = _apply(c, ctx, doc, cl, e, counted, rows, e.item_id in hold_items)
            if ch["delta"]:
                changes.append(ch)
        for e in missing[cl.id]:
            if partial:
                update(c, "count_entry", e.id, {"outcome": "skipped"})
                continue
            eff = effective(c, cl.location_id).effective_id
            signal(c, ctx, doc.warehouse_id, eff, e.item_id, "incomplete_count", count_location_id=cl.id)
            if not c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                            "AND status = 'open' AND reason = 'incomplete_count'", {"l": eff, "i": e.item_id}):
                insert(c, "stock_check", dict(warehouse_id=doc.warehouse_id, location_id=eff, item_id=e.item_id,
                                              reason="incomplete_count", opened_by=ctx.user_id,
                                              count_location_id=cl.id))
        if missing[cl.id] and (keep or not partial):
            again = True
        status = "incomplete" if missing[cl.id] or unsure_here else "done"
        incomplete = incomplete or status == "incomplete"
        if cl.parent_id is not None:
            set_status(c, ctx, "count_location", cl.id, "counting", status, extra={"done_at": DBNOW})
    status = "incomplete" if incomplete else "done"
    set_status(c, ctx, "count_location", parent.id, "counting", status,
               extra={"done_at": DBNOW, "counted_by": ctx.user_id})
    recount = None
    if again:                                         # Z4: nedopočítaná lokácia dostane nové kolo
        loc = location(c, parent.location_id)
        nd = insert(c, "count_doc", dict(warehouse_id=doc.warehouse_id, kind="recount", created_by=ctx.user_id))
        new_status(c, ctx, "count_doc", nd, "planned")
        recount = _new_count_location(c, ctx, nd, doc.warehouse_id, loc, scope=parent.scope, item_id=parent.item_id)
    for cl, e in uncertain:                           # Z81: prepočet artikla niekým iným, oba počty ostanú pri zadaní
        rc = ensure_recount(c, ctx, doc.warehouse_id, parent.location_id, e.item_id)
        update(c, "count_entry", e.id, {"outcome": "uncertain", "recount_location_id": rc})
    left = c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE count_id = %(c)s "
                    "AND status IN ('pending', 'counting')", {"c": doc.id})
    doc_status = doc.status
    if not left:
        set_status(c, ctx, "count_doc", doc.id, doc.status, "closed", extra={"closed_at": DBNOW})
        doc_status = "closed"
    return {"count_id": doc.id, "location_id": location_id, "status": status, "changes": changes,
            "recount_count_location_id": recount, "count_status": doc_status,
            "uncertain": _items(c, uncertain), "skipped": sum(len(m) for m in missing.values()) if partial else 0}
