"""Parcel check (docs/decisions.md, V-C1): the warehouse worker scans the content of a parcel blind — only the items (each
kind once is enough) or with the number of pieces too — and the server compares it with the stock in the parcel. The worker does the check
themselves on their own parcel, or the office assigns it to a specific person (or to anybody).

A difference is only a warning for the office: the stock, the parcel and the ERP do not change (the same as with a count). The warehouse
setting parcel_check_block = 1 stops packing and shipping a parcel with a difference until somebody resolves it
(resolve_parcel_check) or until a further check passes without a difference.
"""
import json
from decimal import Decimal

from .db import Row
from .core import DBNOW, S, DomainError, Msg, has_role, in_list, insert, j, lock, one, quantity, setting, update, works_in

COMMANDS = ("assign_parcel_check", "finish_parcel_check", "resolve_parcel_check")

MODES = ("items", "qty")
CHECKABLE = ("open", "closed")            # a shipped parcel is no longer in the warehouse
ANY_PARCEL = ("packer", "supervisor", "office")
NOTE_MAX = 500
CODE_MAX = 100


def _mode(mode):
    if mode not in MODES:
        raise DomainError("invalid_value", "The check mode is items (only items) or qty (with the number of pieces)")
    return mode


def _note(note, required=False):
    n = (note or "").strip()
    if required and not n:
        raise DomainError("reason_required", "Write how the difference was resolved")
    if len(n) > NOTE_MAX:
        raise DomainError("invalid_value", "A note has at most {n} characters", n=NOTE_MAX)
    return n or None


def _parcel(c, parcel_id):
    p = one(c, f"SELECT id, warehouse_id, sscc, status, outbound_order_id, order_part_id FROM {S}.parcel "
               "WHERE id = %(p)s", {"p": parcel_id}, Msg("Parcel {id}", id=parcel_id))
    if p.status not in CHECKABLE:
        raise DomainError("bad_state", "Parcel {sscc} is shipped — a parcel in the warehouse is checked" if p.status == "shipped"
                          else "Parcel {sscc} is cancelled — a parcel in the warehouse is checked", sscc=p.sscc)
    return p


def _log(c, ctx, payload):
    insert(c, "event_log", dict(event_type="parcel_check", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id, payload=json.dumps(payload)), returning=False)


def _own(c, user_id, p):
    """The worker's parcel: they opened, closed or reopened it, or they are the picker of its order part."""
    if c.scalar(f"SELECT COUNT(*) FROM {S}.status_history WHERE entity = 'parcel' AND entity_id = %(p)s "
                "AND user_id = %(u)s", {"p": p.id, "u": user_id}):
        return True
    return p.order_part_id is not None and bool(c.scalar(
        f"SELECT COUNT(*) FROM {S}.order_part WHERE id = %(o)s AND picker_id = %(u)s",
        {"o": p.order_part_id, "u": user_id}))


def assign_parcel_check(c, ctx, *, parcel_id, mode="items", user_id=None, note=None):
    """The office assigns a parcel check: to whom (user_id; without it anybody from the warehouse takes it), in which mode
    (items = only items, qty = with the number of pieces) and why (note). A parcel waits for at most one assigned check."""
    p = _parcel(c, parcel_id)
    _mode(mode)
    if user_id is not None:
        u = one(c, f"SELECT id, is_active FROM {S}.app_user WHERE id = %(u)s", {"u": user_id}, Msg("User {id}", id=user_id))
        if not u.is_active:
            raise DomainError("invalid_value", "The user is not active")
        works_in(c, user_id, p.warehouse_id)
    lock(c, "parcel", p.id, Msg("Parcel"))                    # two concurrent assignments of the same parcel one after another
    if c.scalar(f"SELECT COUNT(*) FROM {S}.parcel_check WHERE parcel_id = %(p)s AND status = 'assigned'",
                {"p": p.id}):
        raise DomainError("duplicate", "Parcel {sscc} already waits for a check", sscc=p.sscc)
    cid = insert(c, "parcel_check", dict(warehouse_id=p.warehouse_id, parcel_id=p.id, mode=mode, status="assigned",
                                         assigned_to=user_id, created_by=ctx.user_id, note=_note(note)))
    _log(c, ctx, {"check_id": cid, "parcel_id": p.id, "action": "assigned", "mode": mode, "assigned_to": user_id})
    return {"check_id": cid, "parcel_id": p.id, "sscc": p.sscc, "status": "assigned", "mode": mode}


def _counted(counts, mode):
    out = {}
    for x in counts or []:
        item, qty = (x.get("item_id"), x.get("qty")) if isinstance(x, dict) else (x.item_id, x.qty)
        if not isinstance(item, int) or isinstance(item, bool):
            raise DomainError("invalid_value", "The item of a check is an item number")
        out[item] = out.get(item, Decimal(0)) + (quantity(qty) if mode == "qty" else Decimal(1))
    return out


def _codes(codes):
    out = []
    for code in codes or []:
        s = str(code).strip()
        if not s or len(s) > CODE_MAX:
            raise DomainError("invalid_value", "An unknown code has 1–{n} characters", n=CODE_MAX)
        if s not in out:
            out.append(s)
    return out


def compare(expected, counted, mode, names, unknown):
    """Result of a check: what is missing, what is extra, where the count does not match (only qty) and unknown codes."""
    def head(i):
        return {"item_id": i, "sku": names[i].sku, "name": names[i].name, "uom": names[i].uom}
    missing = [{**head(i), "expected": expected[i]} for i in sorted(expected) if i not in counted]
    extra = [{**head(i), "counted": counted[i] if mode == "qty" else None} for i in sorted(counted) if i not in expected]
    qty = [{**head(i), "expected": expected[i], "counted": counted[i]} for i in sorted(expected)
           if mode == "qty" and i in counted and counted[i] != expected[i]]
    ok = len([i for i in expected if i in counted]) - len(qty)
    return {"missing": missing, "extra": extra, "qty": qty, "unknown": unknown, "ok_items": ok}


def finish_parcel_check(c, ctx, *, parcel_id, mode, counts, codes=None, check_id=None):
    """Result of a check from the scanner: counts = what the worker scanned in the parcel [{item_id, qty}] (in mode items
    each item once is enough, the count is not compared), codes = scanned codes that are no item. check_id =
    a check assigned by the office (otherwise it is an own check — only on the worker's parcel; a packer, supervisor
    and the office on any). The stock does not change; a difference is a warning, a check without a difference resolves older
    differences of the parcel."""
    _mode(mode)
    p = _parcel(c, parcel_id)
    if check_id is not None:
        k = lock(c, "parcel_check", check_id, Msg("Parcel check"))
        if k.parcel_id != p.id:
            raise DomainError("invalid_value", "Check {id} is a check of another parcel", id=check_id)
        if k.status != "assigned":
            raise DomainError("bad_state", "The check of parcel {sscc} is already {status}", sscc=p.sscc, status=k.status)
        if k.mode != mode:
            raise DomainError("invalid_value", "The check is assigned in another mode")
        if k.assigned_to not in (None, ctx.user_id) and not has_role(c, ctx.user_id, "supervisor", "office"):
            raise DomainError("forbidden", "Another person has the check of this parcel assigned")
    elif not _own(c, ctx.user_id, p) and not has_role(c, ctx.user_id, *ANY_PARCEL):
        raise DomainError("forbidden", "Parcel {sscc} is not yours — you can check it when the office assigns it to you", sscc=p.sscc)
    counted, unknown = _counted(counts, mode), _codes(codes)
    expected = {r.item_id: r.qty for r in c.all(
        f"SELECT item_id, SUM(qty) AS qty FROM {S}.stock WHERE parcel_id = %(p)s AND qty > 0 GROUP BY item_id",
        {"p": p.id})}
    ids = sorted(set(expected) | set(counted))
    names = {}
    if ids:
        q = {}
        names = {r.id: r for r in c.all(f"SELECT id, sku, name, uom FROM {S}.item WHERE id IN ({in_list('i', ids, q)})", q)}
        missing_items = [i for i in ids if i not in names]
        if missing_items:
            raise DomainError("not_found", "Item {id} does not exist", id=missing_items[0])
    result = compare(expected, counted, mode, names, unknown)
    status = "diff" if result["missing"] or result["extra"] or result["qty"] or result["unknown"] else "ok"
    stored = json.dumps(j(result))
    if check_id is None:
        check_id = insert(c, "parcel_check", dict(warehouse_id=p.warehouse_id, parcel_id=p.id, mode=mode,
                                                  status=status, created_by=ctx.user_id, checked_by=ctx.user_id,
                                                  checked_at=DBNOW, result=stored))
    else:
        update(c, "parcel_check", check_id, {"status": status, "checked_by": ctx.user_id, "checked_at": DBNOW,
                                             "result": stored})
    resolved = []
    if status == "ok":                       # a new check without a difference resolves older differences of the parcel
        for old in c.column(f"SELECT id FROM {S}.parcel_check WHERE parcel_id = %(p)s AND status = 'diff' "
                            "AND id <> %(k)s ORDER BY id", {"p": p.id, "k": check_id}):
            update(c, "parcel_check", old, {"status": "resolved", "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                            "resolve_note": f"Check {check_id} without a difference"})
            resolved.append(old)
    _log(c, ctx, {"check_id": check_id, "parcel_id": p.id, "action": "checked", "mode": mode, "status": status,
                  "resolved": resolved})
    blocked = status == "diff" and setting(c, p.warehouse_id, "parcel_check_block") == "1"
    return {"check_id": check_id, "parcel_id": p.id, "sscc": p.sscc, "mode": mode, "status": status,
            "blocked": blocked, **result}


def resolve_parcel_check(c, ctx, *, check_id, note):
    """The office closes a check: the difference is resolved (e.g. the parcel repacked, the stock corrected by a count) —
    the parcel may then be packed and shipped; an assigned check not done yet is cancelled. The reason is required."""
    n = _note(note, required=True)
    k = lock(c, "parcel_check", check_id, Msg("Parcel check"))
    if k.status == "diff":
        status = "resolved"
    elif k.status == "assigned":
        status = "cancelled"
    else:
        raise DomainError("bad_state", "Check {id} is {status} — there is nothing to resolve", id=check_id, status=k.status)
    update(c, "parcel_check", k.id, {"status": status, "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                     "resolve_note": n})
    _log(c, ctx, {"check_id": k.id, "parcel_id": k.parcel_id, "action": status})
    return {"check_id": k.id, "parcel_id": k.parcel_id, "status": status}


def require_checked(c, parcel_ids):
    """Packing and shipping: a parcel with an unresolved check difference does not pass, if the warehouse switched it on
    (parcel_check_block)."""
    if not parcel_ids:
        return
    q = {}
    rows = c.all(f"SELECT DISTINCT p.sscc, p.warehouse_id FROM {S}.parcel_check k JOIN {S}.parcel p ON p.id = k.parcel_id "
                 f"WHERE k.status = 'diff' AND k.parcel_id IN ({in_list('p', list(parcel_ids), q)}) ORDER BY p.sscc", q)
    blocked = [r.sscc for r in rows if setting(c, r.warehouse_id, "parcel_check_block") == "1"]
    if blocked:
        raise DomainError("parcel_check_diff", "Parcel {codes} has a difference at the check — the office must resolve it, "
                          "or check it again", codes=", ".join(blocked), data={"sscc": blocked})


def checks_of(c, parcel_ids):
    """Parcel checks (V-C1), the newest first: {parcel: [check with the names of people and the result]}."""
    if not parcel_ids:
        return {}
    p = {}
    rows = c.all(f"""
SELECT k.id AS check_id, k.parcel_id, k.mode, k.status, k.note, k.created_at, k.assigned_to,
       ua.display_name AS assigned_name, uc.display_name AS created_name, k.checked_at, uk.display_name AS checked_name,
       k.result, k.resolved_at, ur.display_name AS resolved_name, k.resolve_note
  FROM {S}.parcel_check k
  JOIN {S}.app_user uc ON uc.id = k.created_by
  LEFT JOIN {S}.app_user ua ON ua.id = k.assigned_to
  LEFT JOIN {S}.app_user uk ON uk.id = k.checked_by
  LEFT JOIN {S}.app_user ur ON ur.id = k.resolved_by
 WHERE k.parcel_id IN ({in_list('p', parcel_ids, p)})
 ORDER BY k.id DESC""", p)
    out = {}
    for r in rows:
        res = json.loads(r.result) if isinstance(r.result, str) else r.result
        out.setdefault(r.parcel_id, []).append(Row({**r, "result": res}))
    return out
