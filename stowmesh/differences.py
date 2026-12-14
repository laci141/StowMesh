"""Dávka rozdielov inventúry do ERP (docs/behaviour.md 3.10, Z69).

Rozdiel inventúry opraví zásobu iba vo WMS (counting._apply) a ostane ako nemenný záznam stock_difference. Do ERP
nejde nikdy sám ani po jednom: človek z nazbieraných rozdielov založí dávku, skontroluje ju, riadkom priradí
kategóriu (napr. druh korekčného dokladu v ERP) a až potvrdenie zapíše jednu správu stock.adjusted. Zrušená dávka
riadky uvoľní pre ďalšiu dávku; rozdiel v potvrdenej dávke sa už do inej nedostane.
"""
from decimal import Decimal

from .core import (S, DBNOW, DomainError, emit, in_list, insert, lock, new_status, normalize_code, require_role,
                   set_status)
from .issues import _text

COMMANDS = ("create_difference_batch", "set_difference_category", "confirm_difference_batch",
            "cancel_difference_batch")
ROLES = ("supervisor", "office")

_OPEN = f"""FROM {S}.stock_difference d JOIN {S}.item it ON it.id = d.item_id
 JOIN {S}.erp_system e ON e.owner_id = it.owner_id
 WHERE d.warehouse_id = %(w)s AND NOT EXISTS (SELECT 1 FROM {S}.difference_batch_line bl
                                              WHERE bl.stock_difference_id = d.id)"""


def create_difference_batch(c, ctx, *, warehouse_id, erp_system_id=None, until=None, note=None):
    """Návrh dávky: všetky rozdiely skladu (do času until) pre jeden systém ERP, ktoré ešte nie sú v dávke."""
    require_role(c, ctx, *ROLES)
    p = {"w": warehouse_id}
    cut = ""
    if until is not None:
        cut, p["u"] = " AND d.created_at <= %(u)s", until
    systems = c.column(f"SELECT DISTINCT e.id {_OPEN}{cut} ORDER BY e.id", p)
    if erp_system_id is None:
        if len(systems) > 1:
            raise DomainError("erp_system_required", "Rozdiely sú pre viac systémov ERP — treba určiť, pre ktorý")
        erp_system_id = systems[0] if systems else None
    if erp_system_id not in systems:
        raise DomainError("nothing_to_batch", "Nie je žiadny rozdiel inventúry, ktorý by ešte nebol v dávke")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch WHERE warehouse_id = %(w)s AND erp_system_id = %(e)s "
                "AND status = 'draft'", {"w": warehouse_id, "e": erp_system_id}):
        raise DomainError("batch_open", "Pre tento sklad a systém ERP už je rozpracovaná dávka — potvrď ju alebo zruš")
    p["e"] = erp_system_id
    ids = c.column(f"SELECT d.id {_OPEN}{cut} AND e.id = %(e)s ORDER BY d.id", p)
    bid = insert(c, "difference_batch", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id, status="draft",
                                             note=_text(note, 500), created_by=ctx.user_id))
    new_status(c, ctx, "difference_batch", bid, "draft")
    for d in ids:
        insert(c, "difference_batch_line", dict(batch_id=bid, stock_difference_id=d), returning=False)
    return {"batch_id": bid, "erp_system_id": erp_system_id, "differences": len(ids)}


def set_difference_category(c, ctx, *, batch_id, categories):
    """Priradí kategóriu riadkom rozpracovanej dávky: categories = [{stock_difference_id, category}] (None = zmaže)."""
    require_role(c, ctx, *ROLES)
    _draft(c, batch_id)
    for ln in categories:
        cat = normalize_code(ln["category"]) if ln.get("category") else None
        if cat is not None and not 1 <= len(cat) <= 20:
            raise DomainError("bad_category", "Kategória rozdielu má 1–20 znakov")
        if c.execute(f"UPDATE {S}.difference_batch_line SET category = %(c)s "
                     "WHERE batch_id = %(b)s AND stock_difference_id = %(d)s",
                     {"c": cat, "b": batch_id, "d": ln["stock_difference_id"]}) != 1:
            raise DomainError("not_found", f"Rozdiel {ln['stock_difference_id']} nie je v dávke {batch_id}")
    return {"batch_id": batch_id, "updated": len(categories)}


def confirm_difference_batch(c, ctx, *, batch_id):
    """Potvrdenie človekom: jedna správa stock.adjusted so súčtom rozdielov po artikloch a kategóriách."""
    require_role(c, ctx, *ROLES)
    b = _draft(c, batch_id)
    rows = c.all(f"SELECT d.item_id, bl.category, SUM(d.delta) AS qty FROM {S}.difference_batch_line bl "
                 f"JOIN {S}.stock_difference d ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s "
                 "GROUP BY d.item_id, bl.category", {"b": batch_id})
    p = {"e": b.erp_system_id}
    codes = {r.item_id: r.code for r in c.all(
        f"SELECT item_id, MIN(erp_code) AS code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
        f"AND item_id IN ({in_list('i', sorted({r.item_id for r in rows}), p)}) GROUP BY item_id", p)}
    missing = sorted({r.item_id for r in rows} - set(codes))
    if missing:
        raise DomainError("not_found", f"Artikle {missing} nemajú kód v systéme ERP", data={"items": missing})
    lines = sorted(({"erp_item_code": codes[r.item_id], "qty": r.qty, "category": r.category}
                    for r in rows if r.qty != Decimal(0)), key=lambda x: (x["erp_item_code"], x["category"] or ""))
    if lines:                          # dávka, ktorej rozdiely sa vyrušili, nemá čo poslať
        wh = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": b.warehouse_id})
        emit(c, b.erp_system_id, "stock.adjusted", "difference_batch", batch_id,  # bez item_id a mien (K25)
             {"warehouse": wh, "batch": batch_id, "note": b.note, "lines": lines},
             stock_effect=[(x["erp_item_code"], x["qty"]) for x in lines])
    set_status(c, ctx, "difference_batch", batch_id, "draft", "confirmed",
               extra={"confirmed_by": ctx.user_id, "confirmed_at": DBNOW})
    return {"batch_id": batch_id, "lines": len(lines)}


def cancel_difference_batch(c, ctx, *, batch_id, reason):
    """Zruší rozpracovanú dávku; jej rozdiely pôjdu do ďalšej dávky."""
    require_role(c, ctx, *ROLES)
    _draft(c, batch_id)
    c.execute(f"DELETE FROM {S}.difference_batch_line WHERE batch_id = %(b)s", {"b": batch_id})
    set_status(c, ctx, "difference_batch", batch_id, "draft", "cancelled", _text(reason, 200))
    return {"batch_id": batch_id}


def _draft(c, batch_id):
    b = lock(c, "difference_batch", batch_id, "Dávka rozdielov")
    if b.status != "draft":
        raise DomainError("bad_state", f"Dávka rozdielov {batch_id} je {b.status}")
    return b
