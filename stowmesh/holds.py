"""Holding and releasing stock (docs/behaviour.md 3.11, Z68): a complaint, quality control, damage.

Only the free part of a stock row is held (not allocated — held stock is never allocated); the goods stay on
the same location, only the hold code changes (movement hold / release). Released goods on a shelf are offered at once
to orders not fully picked.

The message stock.hold_changed goes to the ERP only for codes in the setting hold_erp_codes (by default none) and only for
an owner with an ERP system. The warehouse stock does not change by a hold, so the message has no stock_effect; what becomes of it in the ERP
(e.g. a transfer to a complaints warehouse) is decided by the adapter.
"""
from decimal import Decimal

from .core import (S, DomainError, Msg, add_stock, effective, emit, find_stock, lock_stock, move, normalize_code, one,
                   open_writeoff, quantity, require_role, setting, take_stock)
from .issues import ISSUABLE, _owner_erp, _text

COMMANDS = ("upsert_hold_code", "hold_stock", "release_stock")
ROLES = ("supervisor", "office")


def upsert_hold_code(c, ctx, *, code, name):
    """A hold code into the code list (creates or renames)."""
    require_role(c, ctx, *ROLES)
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_hold", "A hold needs a code (1–20 characters) and a name")
    if c.execute(f"UPDATE {S}.hold_code SET name = %(n)s WHERE code = %(c)s", {"c": code, "n": name[:200]}):
        return {"code": code, "created": False}
    c.execute(f"INSERT INTO {S}.hold_code (code, name) VALUES (%(c)s, %(n)s)", {"c": code, "n": name[:200]})
    return {"code": code, "created": True}


def hold_stock(c, ctx, *, stock_id, qty, hold, reason=None, erp_system_id=None):
    """Holds qty from a stock row with the code hold (also a change of the code of already held stock)."""
    require_role(c, ctx, *ROLES)
    hold = normalize_code(hold) if hold else ""
    if not hold or not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(h)s", {"h": hold}):
        raise DomainError("bad_hold", "Unknown hold code {hold}", hold=repr(hold))
    return _change(c, ctx, stock_id, qty, hold, reason, erp_system_id)


def release_stock(c, ctx, *, stock_id, qty, reason=None, erp_system_id=None):
    """Releases qty from a held stock row."""
    require_role(c, ctx, *ROLES)
    return _change(c, ctx, stock_id, qty, None, reason, erp_system_id)


def _change(c, ctx, stock_id, qty, to_hold, reason, erp_system_id):
    q = quantity(qty)
    reason = _text(reason, 20)
    src0 = one(c, f"SELECT * FROM {S}.stock WHERE id = %(id)s", {"id": stock_id}, Msg("Stock {id}", id=stock_id))
    if src0.location_id is None or src0.parcel_id is not None:
        raise DomainError("bad_source", "Only stock on a location is held")
    if src0.hold_code == to_hold:
        raise DomainError("bad_hold", "The stock is already held with this code" if to_hold else "The stock is not held")
    eff = effective(c, src0.location_id)
    if eff.effective_kind not in ISSUABLE:
        raise DomainError("bad_location", "Nothing is held on location {code} ({kind})", code=eff.code, kind=eff.effective_kind)
    # M2 as with a move: a pending shortage write-off from a count reduces the free stock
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
        raise DomainError("insufficient_stock", "The stock row has {have} free, not {q}", have=max(free, 0), q=q,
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
    """stock.hold_changed if the hold concerns a code from hold_erp_codes and the owner has an ERP; returns the ERP system or None."""
    codes = {x for x in setting(c, src.warehouse_id, "hold_erp_codes").split(",") if x}
    if not codes & {src.hold_code, to_hold}:
        return None
    _, erp = _owner_erp(c, [src.item_id], erp_system_id)
    if erp is None:
        return None
    code = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                    {"e": erp, "i": src.item_id})
    if code is None:
        raise DomainError("not_found", "Item {id} has no code in the ERP system", id=src.item_id)
    wh_code = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": src.warehouse_id})
    emit(c, erp, "stock.hold_changed", "stock", src.id,       # without the internal item_id and the worker's name (K25)
         {"warehouse": wh_code, "from_hold": src.hold_code, "to_hold": to_hold, "reason": reason,
          "lines": [{"erp_item_code": code, "qty": q}]})
    return erp
