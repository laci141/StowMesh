"""Blokovanie a uvoľnenie zásoby (docs/behaviour.md 3.11, Z68): reklamácia, kontrola kvality, poškodenie.

Blokuje sa iba voľná časť riadku zásoby (rezervovaná nie — blokovaná zásoba sa nikdy nerezervuje); tovar ostáva na
tej istej lokácii, mení sa iba kód blokovania (pohyb hold / release). Uvoľnený tovar na regáli sa hneď ponúkne
nedovychystaným výdajkám.

Do ERP ide správa stock.hold_changed iba pri kódoch v nastavení hold_erp_codes (predvolene žiadny) a iba pre
vlastníka so systémom ERP. Zásoba skladu sa blokovaním nemení, preto správa nemá stock_effect; čo z nej vznikne v ERP
(napr. prevodka na reklamačný sklad), rozhoduje adaptér.
"""
from decimal import Decimal

from .core import (S, DomainError, add_stock, effective, emit, find_stock, lock_stock, move, normalize_code, one,
                   open_writeoff, quantity, require_role, setting, take_stock)
from .issues import ISSUABLE, _owner_erp, _text

COMMANDS = ("upsert_hold_code", "hold_stock", "release_stock")
ROLES = ("supervisor", "office")


def upsert_hold_code(c, ctx, *, code, name):
    """Kód blokovania do číselníka (založí alebo premenuje)."""
    require_role(c, ctx, *ROLES)
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_hold", "Blokovanie potrebuje kód (1–20 znakov) a názov")
    if c.execute(f"UPDATE {S}.hold_code SET name = %(n)s WHERE code = %(c)s", {"c": code, "n": name[:200]}):
        return {"code": code, "created": False}
    c.execute(f"INSERT INTO {S}.hold_code (code, name) VALUES (%(c)s, %(n)s)", {"c": code, "n": name[:200]})
    return {"code": code, "created": True}


def hold_stock(c, ctx, *, stock_id, qty, hold, reason=None, erp_system_id=None):
    """Zablokuje qty z riadku zásoby kódom hold (aj zmena kódu už blokovanej zásoby)."""
    require_role(c, ctx, *ROLES)
    hold = normalize_code(hold) if hold else ""
    if not hold or not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(h)s", {"h": hold}):
        raise DomainError("bad_hold", f"Neznámy kód blokovania {hold!r}")
    return _change(c, ctx, stock_id, qty, hold, reason, erp_system_id)


def release_stock(c, ctx, *, stock_id, qty, reason=None, erp_system_id=None):
    """Uvoľní qty z blokovaného riadku zásoby."""
    require_role(c, ctx, *ROLES)
    return _change(c, ctx, stock_id, qty, None, reason, erp_system_id)


def _change(c, ctx, stock_id, qty, to_hold, reason, erp_system_id):
    q = quantity(qty)
    reason = _text(reason, 20)
    src0 = one(c, f"SELECT * FROM {S}.stock WHERE id = %(id)s", {"id": stock_id}, f"Zásoba {stock_id}")
    if src0.location_id is None or src0.parcel_id is not None:
        raise DomainError("bad_source", "Blokuje sa iba zásoba na lokácii")
    if src0.hold_code == to_hold:
        raise DomainError("bad_hold", "Zásoba už je blokovaná týmto kódom" if to_hold else "Zásoba nie je blokovaná")
    eff = effective(c, src0.location_id)
    if eff.effective_kind not in ISSUABLE:
        raise DomainError("bad_location", f"Na lokácii {eff.code} ({eff.effective_kind}) sa neblokuje")
    # M2 ako pri presune: voľnú zásobu zmenšuje čakajúci odpis manka z inventúry
    wo = open_writeoff(c, src0.location_id, src0.item_id) if src0.hold_code is None else 0
    here = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND hold_code IS NULL",
                    {"l": src0.location_id, "i": src0.item_id}) if wo > 0 else []
    tgt = find_stock(c, src0.lot_id, src0.location_id, None, to_hold)
    rows = lock_stock(c, [src0.id] + here + ([tgt] if tgt else []))
    src = rows[src0.id]
    free = src.qty - src.allocated_qty
    if wo > 0:
        free = min(free, max(sum(rows[i].qty - rows[i].allocated_qty for i in here) - wo, Decimal(0)))
    if q > free:
        raise DomainError("insufficient_stock", f"Na riadku zásoby je voľných {max(free, 0)}, nie {q}",
                          data={"available": max(free, 0), "writeoff": wo})
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, location_id=src.location_id,
                      hold=to_hold)
    take_stock(c, src.id, q)
    move(c, ctx, "hold" if to_hold else "release", src.warehouse_id, src.item_id, src.lot_id, q,
         from_location_id=src.location_id, to_location_id=src.location_id, from_hold=src.hold_code, to_hold=to_hold,
         reason_code=reason, stock_from_id=src.id, stock_to_id=to_id)
    erp = _notify(c, src, q, to_hold, reason, erp_system_id)
    refilled = []
    if to_hold is None and eff.effective_kind in ("storage", "pick"):
        from .outbound import refill_short
        refilled = refill_short(c, ctx, src.warehouse_id, [src.item_id])
    return {"from_stock_id": src.id, "to_stock_id": to_id, "from_hold": src.hold_code, "to_hold": to_hold, "qty": q,
            "erp_system_id": erp, "refilled": refilled}


def _notify(c, src, q, to_hold, reason, erp_system_id):
    """stock.hold_changed, ak sa blokovanie týka kódu z hold_erp_codes a vlastník má ERP; vráti systém ERP alebo None."""
    codes = {x for x in setting(c, src.warehouse_id, "hold_erp_codes").split(",") if x}
    if not codes & {src.hold_code, to_hold}:
        return None
    _, erp = _owner_erp(c, [src.item_id], erp_system_id)
    if erp is None:
        return None
    code = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                    {"e": erp, "i": src.item_id})
    if code is None:
        raise DomainError("not_found", f"Artikel {src.item_id} nemá kód v systéme ERP")
    wh_code = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": src.warehouse_id})
    emit(c, erp, "stock.hold_changed", "stock", src.id,       # bez interného item_id a mena skladníka (K25)
         {"warehouse": wh_code, "from_hold": src.hold_code, "to_hold": to_hold, "reason": reason,
          "lines": [{"erp_item_code": code, "qty": q}]})
    return erp
