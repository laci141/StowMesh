"""Issue without an ERP document (Z63, docs/behaviour.md 3.9): goods really leave the warehouse — damaged, a sample, own
consumption, a loss — and the ERP learns about it by the message stock.issued.

An issue is one command with all lines (location, item, count, optionally a hold): everything is issued, or nothing.
Only free stock is issued (not allocated); held stock only explicitly (a line with hold). With more lots the oldest
first (use-by date, then FIFO). An issue is not a stock correction — that stays a count (Z5, Z6).

One issue = one owner of the items. An owner with an ERP system gets the message stock.issued with stock_effect (Z61);
an owner without an ERP (equipment, Z65) nothing. What the issue becomes in the ERP is decided by the adapter; Stowmesh assumes nothing.
"""
from uuid import uuid4

from .core import (DBNOW, S, DomainError, Msg, Retry, effective, emit, in_list, insert, lock_stock, move, normalize_code,
                   open_writeoff, quantity, require_role, setting, take_stock, update)

COMMANDS = ("upsert_issue_reason", "upsert_project", "issue_stock")
ROLES = ("supervisor", "office")
ISSUABLE = ("storage", "pick", "quarantine", "receiving")   # not a cart, dispatch (picking in progress)
MAX_LINES = 100


def upsert_issue_reason(c, ctx, *, code, name, project_required=None):
    """A reason of an issue without a document into the code list (creates or renames). project_required = an issue with this reason
    must have a project (Z74; None = do not change, a new reason without a project)."""
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_reason", "An issue reason needs a code (1–20 characters) and a name")
    vals = {"name": name[:200], **({} if project_required is None else {"project_required": bool(project_required)})}
    if c.execute(f"UPDATE {S}.issue_reason SET {', '.join(f'{k} = %({k})s' for k in vals)} WHERE code = %(c)s",
                 {**vals, "c": code}):
        return {"code": code, "created": False}
    insert(c, "issue_reason", dict(code=code, **vals), returning=False)
    return {"code": code, "created": True}


def upsert_project(c, ctx, *, code, name, is_active=True, external_ref=None):
    """Z74: a project (job) the goods are issued to — created or changed by code. The list is kept by the office or
    sent by another system (external_ref = id of the project there). An inactive project stays in issues, a new issue does not get it."""
    code, name = normalize_code(code), str(name or "").strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_payload", "A project needs a code (1–20 characters) and a name")
    ref = (str(external_ref).strip()[:64] or None) if external_ref is not None else None
    vals = {"name": name[:200], "is_active": bool(is_active), "external_ref": ref}
    pid = c.scalar(f"SELECT id FROM {S}.project WHERE code = %(c)s", {"c": code})
    if pid is None:
        return {"project_id": insert(c, "project", dict(code=code, **vals)), "code": code, "created": True}
    update(c, "project", pid, {**vals, "updated_at": DBNOW})
    return {"project_id": pid, "code": code, "created": False}


def _project(c, code, reason):
    """The project of an issue by code; a reason with project_required without a project is an error."""
    code = normalize_code(code) if code is not None else ""
    if not code:
        if c.scalar(f"SELECT project_required FROM {S}.issue_reason WHERE code = %(r)s", {"r": reason}):
            raise DomainError("project_required", "An issue with reason {reason} needs a project", reason=reason)
        return None
    p = c.one(f"SELECT id, code, is_active FROM {S}.project WHERE code = %(c)s", {"c": code})
    if p is None:
        raise DomainError("not_found", "Project {code} does not exist", code=code)
    if not p.is_active:
        raise DomainError("bad_state", "Project {code} is closed", code=code)
    return p


def _lines(c, wh, lines):
    """Lines of an issue: checked and merged by (location, item, hold)."""
    if not lines:
        raise DomainError("lines_required", "An issue needs at least one line")
    if len(lines) > MAX_LINES:
        raise DomainError("too_many_lines", "An issue has at most {n} lines", n=MAX_LINES)
    out = {}
    for ln in lines:
        try:
            loc, item = int(ln["location_id"]), int(ln["item_id"])
        except (KeyError, TypeError, ValueError):
            raise DomainError("bad_line", "An issue line needs location_id, item_id and qty") from None
        q = quantity(ln.get("qty"))
        hold = normalize_code(ln["hold"]) if ln.get("hold") else None
        eff = effective(c, loc)
        if eff.warehouse_id != wh:
            raise DomainError("wrong_warehouse", "Location {code} is in another warehouse", code=eff.code)
        if eff.effective_kind not in ISSUABLE:
            raise DomainError("bad_location", "Nothing is issued from location {code} ({kind})", code=eff.code,
                              kind=eff.effective_kind)
        key = (loc, item, hold)
        out[key] = out.get(key, 0) + q
    return out


def _owner_erp(c, items, erp_system_id):
    """The owner of the items of an issue and their ERP system (None = an owner without an ERP)."""
    p = {}
    found = c.all(f"SELECT id, owner_id FROM {S}.item WHERE id IN ({in_list('i', items, p)})", p)
    if len(found) != len(items):
        raise DomainError("not_found", "An item of the issue does not exist")
    owners = {r.owner_id for r in found}
    if len(owners) != 1:
        raise DomainError("mixed_owner", "Items of different owners must be issued by separate issues")
    owner = owners.pop()
    systems = c.column(f"SELECT id FROM {S}.erp_system WHERE owner_id = %(o)s ORDER BY id", {"o": owner})
    if erp_system_id is not None:
        if erp_system_id not in systems:
            raise DomainError("wrong_erp_system", "ERP system {id} does not belong to the owner of the items", id=erp_system_id)
        return owner, erp_system_id
    if len(systems) > 1:
        raise DomainError("erp_system_required", "The owner has more ERP systems — it must be given which one the issue goes to")
    return owner, (systems[0] if systems else None)


def _candidates(c, loc, item, hold):
    """Stock rows that may be issued from, in the order of issuing (oldest lot). A lot from a receipt the ERP has not
    confirmed yet (Z35) is not issued — the ERP would get an issue of goods it has not booked yet."""
    return c.all(f"""
SELECT st.id FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id
 WHERE st.location_id = %(l)s AND st.item_id = %(i)s AND st.parcel_id IS NULL
   AND {'st.hold_code = %(h)s' if hold else 'st.hold_code IS NULL'}
   AND st.qty > st.allocated_qty AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
 ORDER BY CASE WHEN lt.best_before IS NULL THEN 1 ELSE 0 END, lt.best_before, lt.fifo_date, st.id""",
                 {"l": loc, "i": item, "h": hold})


def issue_stock(c, ctx, *, warehouse_id, reason, issue_lines, recipient=None, note=None, erp_system_id=None,
                project=None):
    """An issue without an ERP document. issue_lines = [{location_id, item_id, qty, hold?}] (at most 100); hold = a hold code,
    if held stock is issued (e.g. damaged from a return). project = project code (Z74). Issues everything, or nothing."""
    require_role(c, ctx, *ROLES)
    if setting(c, warehouse_id, "issue_unannounced") != "1":
        raise DomainError("issues_disabled", "Issues without an ERP document are switched off in this warehouse")
    reason = _reason(c, reason)
    return issue(c, ctx, warehouse_id, reason, _lines(c, warehouse_id, issue_lines), recipient=recipient, note=note,
                 erp_system_id=erp_system_id, project=project)


def _reason(c, reason):
    reason = normalize_code(reason) if reason else ""
    if not reason:
        raise DomainError("reason_required", "An issue needs a reason")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.issue_reason WHERE code = %(r)s", {"r": reason}):
        raise DomainError("bad_reason", "Unknown issue reason {reason}", reason=reason)
    return reason


def issue(c, ctx, warehouse_id, reason, want, *, recipient=None, note=None, erp_system_id=None, loan_id=None,
          project=None):
    """Core of an issue: want = {(location, item, hold): quantity}; the caller checks the locations.
    loan_id = loss of a lent thing (Z64): an issue from the loan location. Z85: an issue writes no price (the warehouse keeps no prices)."""
    reason = _reason(c, reason)
    reason_name = c.scalar(f"SELECT name FROM {S}.issue_reason WHERE code = %(r)s", {"r": reason})
    proj = _project(c, project, reason)
    owner, erp = _owner_erp(c, sorted({i for _, i, _ in want}), erp_system_id)
    codes = {}
    if erp is not None:
        for item in sorted({i for _, i, _ in want}):
            codes[item] = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                                   "AND item_id = %(i)s", {"e": erp, "i": item})
            if codes[item] is None:
                raise DomainError("not_found", "Item {id} has no code in the ERP system of the issue", id=item)

    cand = {k: [r.id for r in _candidates(c, *k)] for k in want}
    rows = lock_stock(c, [i for ids in cand.values() for i in ids])        # D3: all at once, by id
    if any([r.id for r in _candidates(c, *k)] != ids for k, ids in cand.items()):
        raise Retry()                                                       # the stock changed meanwhile
    takes = []
    for (loc, item, hold), q in want.items():
        free = [(sid, rows[sid].qty - rows[sid].allocated_qty) for sid in cand[(loc, item, hold)]]
        have = sum(f for _, f in free) - (open_writeoff(c, loc, item) if hold is None else 0)
        if have < q:
            if hold is None:
                tag_required(c, loc, item)
            allocated = c.scalar(f"SELECT COALESCE(SUM(allocated_qty), 0) FROM {S}.stock WHERE location_id = %(l)s "
                                 "AND item_id = %(i)s", {"l": loc, "i": item})
            raise DomainError("insufficient_stock", "Location {loc} has {have} free, not {q}", loc=loc, have=max(have, 0), q=q,
                              data={"location_id": loc, "item_id": item, "available": max(have, 0),
                                    "allocated": allocated})
        rest = q
        for sid, f in free:
            t = min(f, rest)
            if t > 0:
                takes.append((sid, loc, item, hold, t))
                rest -= t
            if rest == 0:
                break

    iid = insert(c, "stock_issue", dict(warehouse_id=warehouse_id, issue_no=uuid4().hex, reason_code=reason,
                                        owner_id=owner, erp_system_id=erp, recipient=_text(recipient, 200),
                                        note=_text(note, 500), created_by=ctx.user_id,
                                        project_id=proj.id if proj else None,
                                        **({"loan_id": loan_id} if loan_id else {})))
    no = f"VY{iid}"
    update(c, "stock_issue", iid, {"issue_no": no})
    for sid, loc, item, hold, t in takes:
        take_stock(c, sid, t)
        move(c, ctx, "issue", warehouse_id, item, rows[sid].lot_id, t, stock_from_id=sid, from_location_id=loc,
             from_hold=hold, reason_code=reason, issue_id=iid, **({"loan_id": loan_id} if loan_id else {}))
    out = [{"location_id": loc, "item_id": item, "hold": hold, "qty": q} for (loc, item, hold), q in want.items()]
    if erp is not None:
        per = {}
        for (_, item, _), q in want.items():
            per[codes[item]] = per.get(codes[item], 0) + q
        wh_code = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id})
        emit(c, erp, "stock.issued", "stock_issue", iid,         # without the internal item_id and the worker's name (K25)
             {"erp_doc_no": no, "warehouse": wh_code, "reason": {"code": reason, "name": reason_name},
              "recipient": _text(recipient, 200), "note": _text(note, 500),
              **({"project": proj.code} if proj else {}),
              "lines": [{"erp_item_code": k, "qty": v} for k, v in sorted(per.items())]},
             stock_effect=[(k, -v) for k, v in per.items()])
    return {"issue_id": iid, "issue_no": no, "erp_system_id": erp, "project": proj.code if proj else None,
            "lines": out}


def tag_required(c, loc, item, data=None):
    """If free stock of the item lies in tags under the scanned shelf, the piece is determined only by a tag scan (Z30, Z31)."""
    tags = c.column(f"""
SELECT DISTINCT t.code FROM {S}.location t JOIN {S}.stock st ON st.location_id = t.id
 WHERE t.parent_id = %(l)s AND t.kind = 'tag' AND st.item_id = %(i)s AND st.qty > st.allocated_qty
 ORDER BY t.code""", {"l": loc, "i": item})
    if tags:
        raise DomainError("tag_required", "The item is here in a tag — scan the tag ({tags})", tags=", ".join(tags),
                          data={**(data or {}), "location_id": loc, "item_id": item, "tags": tags})


def _text(v, n):
    return (str(v).strip()[:n] or None) if v is not None else None
