"""Príjem bez dokladu v sklade bez ERP (Z70, G2) a príjem po kusoch (G4).

Sklad bez ERP (adaptér none) nemá kto poslať príjemku: kancelária alebo skladník zapíše, čo prišlo, a vznikne
príjemka založená v sklade (origin wms, kind purchase), hneď prijatá, potvrdená a uzavretá. Riadok po kusoch
dostane každý kus vlastnú nálepku TG… s množstvom 1 (kódy sa vrátia na tlač); artikel sledovaný nálepkami sa
predvolene prijíma po kusoch.
"""
from uuid import uuid4

from .core import (LOCAL_DOCS, S, DomainError, in_list, insert, location, lock, new_status, no_erp, one, quantity,
                   require_role, update)
from .receipt import close_receipt, confirm_now, receive_line
from .stockops import print_tags

COMMANDS = ("receive_free",)
ROLES = ("receiver", "supervisor", "office")
MAX_PIECES = 1000                 # naraz najviac toľko nálepiek (ako print_tags)


def _text(v, n):
    v = None if v is None else str(v).strip()
    return v[:n] if v else None


def _erp_of(c, item_ids, erp_system_id):
    """Systém bez ERP, do ktorého patria všetky artikle príjmu; bez erp_system_id jediný taký systém artiklov."""
    p = {}
    rows = c.all(f"SELECT DISTINCT r.erp_system_id FROM {S}.erp_item_ref r JOIN {S}.erp_system e "
                 f"ON e.id = r.erp_system_id WHERE {LOCAL_DOCS} AND r.item_id IN ({in_list('i', item_ids, p)})", p)
    systems = sorted(r.erp_system_id for r in rows)
    if erp_system_id is None:
        if len(systems) != 1:
            raise DomainError("erp_owner", "Príjem bez dokladu je iba pre artikle skladu bez ERP"
                              if not systems else "Artikle patria rôznym skladom bez ERP — treba určiť systém")
        erp_system_id = systems[0]
    elif not no_erp(c, erp_system_id):
        raise DomainError("erp_owner", "Príjem bez dokladu je iba v sklade bez ERP — príjemky prichádzajú z ERP")
    codes = {}
    for i in item_ids:
        codes[i] = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                            "AND item_id = %(i)s", {"e": erp_system_id, "i": i})
        if codes[i] is None:
            raise DomainError("not_found", f"Artikel {i} nepatrí skladu bez ERP {erp_system_id}")
    return erp_system_id, codes


def receive_free(c, ctx, *, warehouse_id, receipt_lines, supplier=None, delivery_note=None, note=None,
                 erp_system_id=None):
    """receipt_lines = [{item_id, qty, location_id, per_piece?, tag_code?, best_before?}] (najviac 100).
    per_piece None = podľa artikla (sledovaný nálepkami = po kusoch); po kusoch musí byť množstvo celé číslo.
    tag_code = celý riadok do jednej (vytlačenej) nálepky. Všetko, alebo nič."""
    require_role(c, ctx, *ROLES)
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}")
    if not receipt_lines:
        raise DomainError("bad_payload", "Príjem potrebuje aspoň jeden riadok")
    lines = []
    for ln in receipt_lines:
        ln = dict(ln)
        q = quantity(ln.get("qty"))
        item = one(c, f"SELECT id, tag_tracked FROM {S}.item WHERE id = %(i)s", {"i": ln.get("item_id")},
                   f"Artikel {ln.get('item_id')}")
        per_piece = bool(item.tag_tracked) if ln.get("per_piece") is None else bool(ln["per_piece"])
        if per_piece and q != q.to_integral_value():
            raise DomainError("bad_qty", f"Po kusoch sa prijíma celý počet kusov, nie {q}")
        if per_piece and ln.get("tag_code"):
            raise DomainError("bad_payload", "Riadok po kusoch dostane nové nálepky — bez tag_code")
        lines.append(dict(item_id=item.id, qty=q, location_id=ln.get("location_id"), per_piece=per_piece,
                          tag_code=ln.get("tag_code"), best_before=ln.get("best_before")))
    pieces = sum(int(ln["qty"]) for ln in lines if ln["per_piece"])
    if pieces > MAX_PIECES:
        raise DomainError("bad_qty", f"Po kusoch naraz najviac {MAX_PIECES} kusov, nie {pieces}")
    erp, codes = _erp_of(c, sorted({ln["item_id"] for ln in lines}), erp_system_id)

    tmp = uuid4().hex
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp, erp_doc_id=tmp, erp_doc_no=tmp,
                                          kind="purchase", origin="wms", supplier_ref=_text(supplier, 100),
                                          orig_doc_no=_text(delivery_note, 40), note=_text(note, 500)))
    no = f"PR{oid}"
    update(c, "inbound_order", oid, {"erp_doc_id": f"WMS-{no}", "erp_doc_no": no})
    new_status(c, ctx, "inbound_order", oid, "expected")
    tags = iter(print_tags(c, ctx, warehouse_id=warehouse_id, count=pieces)["codes"]) if pieces else iter(())
    out, part_id = [], None
    for n, ln in enumerate(lines, 1):
        lid = insert(c, "inbound_line", dict(order_id=oid, line_no=n, erp_line_id=str(n),
                                             erp_item_code=codes[ln["item_id"]], item_id=ln["item_id"],
                                             qty_expected=ln["qty"]))
        new_status(c, ctx, "inbound_line", lid, "open")
        loc = location(c, ln["location_id"])
        got = []
        for q, tag in ([(1, next(tags)) for _ in range(int(ln["qty"]))] if ln["per_piece"]
                       else [(ln["qty"], ln["tag_code"])]):
            order = lock(c, "inbound_order", oid, "Príjemka")
            line = lock(c, "inbound_line", lid, "Riadok príjmu")
            r = receive_line(c, ctx, order, line, quantity(q), loc.id, fifo_date=None, tag_code=tag, hold=None,
                             loc=loc, best_before=ln["best_before"], confirm=False)
            part_id = r["part_id"]
            got.append({"stock_id": r["stock_id"], "tag_code": tag, "qty": quantity(q)})
        out.append({"line_id": lid, "item_id": ln["item_id"], "location_id": loc.id, "qty": ln["qty"],
                    "per_piece": ln["per_piece"], "stock": got})
    confirm_now(c, ctx, lock(c, "inbound_order", oid, "Príjemka"), part_id)
    close_receipt(c, ctx, order_id=oid)
    return {"order_id": oid, "erp_doc_no": no, "erp_system_id": erp, "lines": out,
            "tags": [g["tag_code"] for ln in out if ln["per_piece"] for g in ln["stock"]]}
