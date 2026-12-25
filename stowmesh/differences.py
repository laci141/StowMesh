"""A batch of count differences to the ERP (docs/behaviour.md 3.10, Z69).

A count difference corrects the stock only in the WMS (counting._apply) and stays as an immutable record stock_difference. To the ERP
it never goes by itself or one by one: a person creates a batch from the collected differences, checks it, assigns the lines
a category (e.g. the kind of correction document in the ERP) and only the confirmation writes one message stock.adjusted. A cancelled batch
releases the lines for the next batch; a difference in a confirmed batch never gets into another one.
"""
import hashlib
from decimal import Decimal

from .core import (S, DBNOW, DomainError, Msg, emit, in_list, insert, lock, new_status, normalize_code, require_role,
                   set_status)
from .issues import _text

COMMANDS = ("create_difference_batch", "set_difference_category", "confirm_difference_batch",
            "cancel_difference_batch")
ROLES = ("supervisor", "office")

# the place × item of a difference d waits for a new count (a late step, an item left out of a count — Z101)
_WAITS = f"""EXISTS (SELECT 1 FROM {S}.location_effective le JOIN {S}.stock_check k ON k.location_id = le.effective_id
                    WHERE le.id = d.location_id AND k.item_id = d.item_id AND k.status = 'open'
                      AND k.reason = 'incomplete_count')"""

# the ERP does not have the difference d yet
UNSENT = f"""NOT EXISTS (SELECT 1 FROM {S}.difference_batch_line bl JOIN {S}.difference_batch b ON b.id = bl.batch_id
                      WHERE bl.stock_difference_id = d.id AND b.status = 'confirmed')"""

_OPEN = f"""FROM {S}.stock_difference d JOIN {S}.item it ON it.id = d.item_id
 JOIN {S}.erp_system e ON e.owner_id = it.owner_id
 WHERE d.warehouse_id = %(w)s AND NOT EXISTS (SELECT 1 FROM {S}.difference_batch_line bl
                                              WHERE bl.stock_difference_id = d.id)
   AND NOT {_WAITS}"""


def create_difference_batch(c, ctx, *, warehouse_id, erp_system_id=None, until=None, note=None):
    """A batch proposal: all differences of the warehouse (up to the time until) for one ERP system that are not in a batch yet."""
    require_role(c, ctx, *ROLES)
    p = {"w": warehouse_id}
    cut = ""
    if until is not None:
        cut, p["u"] = " AND d.created_at <= %(u)s", until
    systems = c.column(f"SELECT DISTINCT e.id {_OPEN}{cut} ORDER BY e.id", p)
    if erp_system_id is None:
        if len(systems) > 1:
            raise DomainError("erp_system_required", "The differences are for more ERP systems — it must be given for which one")
        erp_system_id = systems[0] if systems else None
    if erp_system_id not in systems:
        raise DomainError("nothing_to_batch", "There is no count difference that would not be in a batch yet")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch WHERE warehouse_id = %(w)s AND erp_system_id = %(e)s "
                "AND status = 'draft'", {"w": warehouse_id, "e": erp_system_id}):
        raise DomainError("batch_open", "There already is a batch in progress for this warehouse and ERP system — confirm or cancel it")
    p["e"] = erp_system_id
    ids = c.column(f"SELECT d.id {_OPEN}{cut} AND e.id = %(e)s ORDER BY d.id", p)
    bid = insert(c, "difference_batch", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id, status="draft",
                                             note=_text(note, 500), created_by=ctx.user_id))
    new_status(c, ctx, "difference_batch", bid, "draft")
    for d in ids:
        insert(c, "difference_batch_line", dict(batch_id=bid, stock_difference_id=d), returning=False)
    return {"batch_id": bid, "erp_system_id": erp_system_id, "differences": len(ids)}


def release_waiting(c, location_id, item_id):
    """An open check of the place × item takes its differences out of a batch in progress: they go to the ERP only after
    the new count, together with its difference. The batch has another version then, so what a person checked before is
    not confirmed. The batch is locked after the stock (the confirmation locks nothing else); a confirmed one stays."""
    p = {"l": location_id, "i": item_id}
    for bid in c.column(f"""SELECT DISTINCT b.id FROM {S}.difference_batch b
  JOIN {S}.difference_batch_line bl ON bl.batch_id = b.id JOIN {S}.stock_difference d ON d.id = bl.stock_difference_id
  JOIN {S}.location_effective le ON le.id = d.location_id
 WHERE b.status = 'draft' AND le.effective_id = %(l)s AND d.item_id = %(i)s ORDER BY b.id""", p):
        if lock(c, "difference_batch", bid, Msg("Difference batch")).status == "draft":
            c.execute(f"""DELETE FROM {S}.difference_batch_line WHERE batch_id = %(b)s AND stock_difference_id IN (
  SELECT d.id FROM {S}.stock_difference d JOIN {S}.location_effective le ON le.id = d.location_id
   WHERE le.effective_id = %(l)s AND d.item_id = %(i)s)""", {**p, "b": bid})


def batch_version(c, batch_id):
    """What the person checked (AI review v19 V6): the lines of the batch and their categories. A line added, gone or
    with another category gives another version."""
    rows = c.all(f"SELECT stock_difference_id AS d, category FROM {S}.difference_batch_line WHERE batch_id = %(b)s "
                 "ORDER BY stock_difference_id", {"b": batch_id})
    return hashlib.sha256(";".join(f"{r.d}:{r.category or ''}" for r in rows).encode()).hexdigest()[:16]


def set_difference_category(c, ctx, *, batch_id, categories):
    """Assigns a category to the lines of a batch in progress: categories = [{stock_difference_id, category}] (None = deletes)."""
    require_role(c, ctx, *ROLES)
    _draft(c, batch_id)
    _categories(c, batch_id, categories)
    return {"batch_id": batch_id, "updated": len(categories)}


def _categories(c, batch_id, categories):
    for ln in categories:
        cat = normalize_code(ln["category"]) if ln.get("category") else None
        if cat is not None and not 1 <= len(cat) <= 20:
            raise DomainError("bad_category", "A difference category has 1–20 characters")
        if c.execute(f"UPDATE {S}.difference_batch_line SET category = %(c)s "
                     "WHERE batch_id = %(b)s AND stock_difference_id = %(d)s",
                     {"c": cat, "b": batch_id, "d": ln["stock_difference_id"]}) != 1:
            raise DomainError("not_found", "Difference {id} is not in batch {batch}", id=ln["stock_difference_id"], batch=batch_id)


def confirm_difference_batch(c, ctx, *, batch_id, version=None, categories=None):
    """Confirmation by a person: one message stock.adjusted with the sum of differences per item and category.
    version = batch_version of what the person checked: another one is refused (V6). categories = the ones filled in
    the same form, saved in the same transaction before the confirmation (V7)."""
    require_role(c, ctx, *ROLES)
    b = _draft(c, batch_id)
    if version is not None and version != batch_version(c, batch_id):
        raise DomainError("batch_changed", "Batch {id} changed since it was shown — check it again", id=batch_id)
    if c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch_line bl JOIN {S}.stock_difference d "      # a check opened
                f"ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s AND {_WAITS}", {"b": batch_id}):  # just when
        raise DomainError("batch_changed", "Differences in batch {id} wait for a new count — cancel the batch and "
                                           "create a new one", id=batch_id)                 # the batch was being created
    if categories:
        _categories(c, batch_id, categories)
    rows = c.all(f"SELECT d.item_id, bl.category, SUM(d.delta) AS qty FROM {S}.difference_batch_line bl "
                 f"JOIN {S}.stock_difference d ON d.id = bl.stock_difference_id WHERE bl.batch_id = %(b)s "
                 "GROUP BY d.item_id, bl.category", {"b": batch_id})
    p = {"e": b.erp_system_id}
    codes = {r.item_id: r.code for r in c.all(
        f"SELECT item_id, MIN(erp_code) AS code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
        f"AND item_id IN ({in_list('i', sorted({r.item_id for r in rows}), p)}) GROUP BY item_id", p)} if rows else {}
    missing = sorted({r.item_id for r in rows} - set(codes))
    if missing:
        raise DomainError("not_found", "Items {ids} have no code in the ERP system", ids=missing, data={"items": missing})
    lines = sorted(({"erp_item_code": codes[r.item_id], "qty": r.qty, "category": r.category}
                    for r in rows if r.qty != Decimal(0)), key=lambda x: (x["erp_item_code"], x["category"] or ""))
    if lines:                          # a batch whose differences cancelled out has nothing to send
        wh = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": b.warehouse_id})
        emit(c, b.erp_system_id, "stock.adjusted", "difference_batch", batch_id,  # without item_id and names (K25)
             {"warehouse": wh, "batch": batch_id, "note": b.note, "lines": lines},
             stock_effect=[(x["erp_item_code"], x["qty"]) for x in lines])
    set_status(c, ctx, "difference_batch", batch_id, "draft", "confirmed",
               extra={"confirmed_by": ctx.user_id, "confirmed_at": DBNOW})
    return {"batch_id": batch_id, "lines": len(lines)}


def cancel_difference_batch(c, ctx, *, batch_id, reason):
    """Cancels a batch in progress; its differences will go into the next batch."""
    require_role(c, ctx, *ROLES)
    _draft(c, batch_id)
    c.execute(f"DELETE FROM {S}.difference_batch_line WHERE batch_id = %(b)s", {"b": batch_id})
    set_status(c, ctx, "difference_batch", batch_id, "draft", "cancelled", _text(reason, 200))
    return {"batch_id": batch_id}


def _draft(c, batch_id):
    b = lock(c, "difference_batch", batch_id, Msg("Difference batch"))
    if b.status != "draft":
        raise DomainError("bad_state", "Difference batch {id} is {status}", id=batch_id, status=b.status)
    return b
