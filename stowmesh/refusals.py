"""Steps of the scanners the server refused (Z104, review v20 A9): goods may already lie elsewhere than the stock says.

A scanner without the network keeps its steps; one the server refuses later (the receipt was closed meanwhile) is seen
only by the worker, who may drop it, or the scanner is lost. So every refused step of a signed-in person is kept: who,
when, what and why. The office gets the late ones (sent more than LATE_S after the scan) on the page Not through and
settles them with a note. A step sent again and accepted is through by itself; one the office settled is never written
later (its record in client_command is final), so the goods are not booked twice. So is one its worker dropped on the
scanner (Z108, review v21 A10): it stays on the page as dropped, with what was written after it for the same goods.
"""
import json
import logging
import re
from dataclasses import replace
from datetime import timezone

from . import counting
from .core import DBNOW, NOW, S, DomainError, insert, lock, locked, locked_each, normalize_code, own_places, require_role, update
from .db import DatabaseError, IntegrityError
from .i18n import Msg, to_json

log = logging.getLogger("stowmesh.refusals")

COMMANDS = ("settle_refused_step", "drop_refused_step")
LATE_S = 60                     # an online refusal is seen by the worker at once; a later step came from the queue
ARGS_MAX = 4000
VALUE_MAX = 400                 # a photo is not kept
LINES, LINES_MAX = ("issue_lines", "receipt_lines"), 100
SETTLED = "settled"
DROPPED = "dropped"
WRITTEN = "written"
OFFICE = "0" * 64                # fingerprint of a record written by settling: no step came with it
# the office or the worker dealt with the step already
NOT_KEPT = {"step_settled", "step_dropped"}


def _args(kw):
    """The arguments that are kept, as JSON, without the lines (_lines)."""
    out = {}
    for k, v in kw.items():
        if k in LINES or v is None or len(json.dumps(v, default=str)) > VALUE_MAX:
            continue
        out[k] = v
        if len(json.dumps(out, default=str)) > ARGS_MAX:
            del out[k]
    return json.dumps(out, default=str)


def _lines(kw):
    """Every line of an issue or a receipt with what names its goods, as JSON; None = a step without lines. Their places
    are compared with the counts later, so none may be left out."""
    out = {k: [{x: line[x] for x in ("location_id", "item_id", "qty", "tag_code")
                if line.get(x) is not None and len(json.dumps(line[x], default=str)) <= VALUE_MAX}
               for line in kw[k][:LINES_MAX] if isinstance(line, dict)]
           for k in LINES if isinstance(kw.get(k), (list, tuple))}
    return json.dumps(out, default=str) if out else None


def _utc(t):
    return t if t is None or t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def keep(db, ctx, command, kw, code, msg, warehouse_id):
    """Records a refused step; a failure is only logged (the scanner gets its refusal in any case)."""
    if code in NOT_KEPT or command == "drop_refused_step" or ctx.device_id is None or ctx.client_step_id is None:
        return
    try:
        for last in (False, True):
            try:
                return _keep(db, ctx, command, kw, code, msg, warehouse_id)
            except (IntegrityError, DatabaseError):         # the same step twice at once: the second one updates the row
                if last:
                    raise
    except Exception:  # noqa: BLE001
        log.exception("a refused step was not recorded: %s %s", command, ctx.client_step_id)


def _keep(db, ctx, command, kw, code, msg, warehouse_id):
    with db.begin() as c:
        row = next(iter(locked_each(c, "refused_step", "client_step_id = %(s)s AND (device_id = %(d)s OR user_id = %(u)s)",
                                    {"s": ctx.client_step_id, "d": ctx.device_id, "u": ctx.user_id})), None)
        now = _utc(c.scalar(f"SELECT {NOW[c.dialect]}" + (" AS now_" if c.dialect != "mssql" else "")))
        scan = _utc(ctx.client_time)
        what = {"command": command, "args": _args(kw), "step_lines": _lines(kw), "code": code,
                "message": json.dumps(to_json(msg))[:ARGS_MAX], "warehouse_id": warehouse_id,
                "late": scan is not None and (now - scan).total_seconds() > LATE_S}
        if row is None:
            insert(c, "refused_step", dict(device_id=ctx.device_id, client_step_id=ctx.client_step_id,
                                           user_id=ctx.user_id, client_time=scan, **what), returning=False)
        elif row.settled_at is None:
            update(c, "refused_step", row.id, {**what, "device_id": ctx.device_id, "refused_at": DBNOW, "tries": row.tries + 1,
                                               "late": bool(row.late or what["late"])})


def settle_refused_step(c, ctx, *, refused_step_id, note):
    """The office dealt with a step a scanner could not write (counted the place, received the goods by hand …). The
    step is not written any more, also when the scanner sends it again."""
    require_role(c, ctx, "office", "supervisor")
    note = str(note or "").strip()
    if not note:
        raise DomainError("reason_required", "Write how the step was settled")
    row = lock(c, "refused_step", refused_step_id, Msg("Refused step"))
    if row.settled_at is not None:
        return {"refused_step_id": row.id, "status": SETTLED, "already": True}
    status = _end(c, replace(ctx, device_id=row.device_id, client_step_id=row.client_step_id, user_id=row.user_id or ctx.user_id),
                  SETTLED, row.client_step_id, row.command, _utc(row.client_time), counting.goods_of(c, counting.kept_args(row)),
                  who=ctx.user_id)
    if status == WRITTEN:
        raise DomainError("bad_state", "The scanner sent the step again meanwhile and it is written")
    update(c, "refused_step", row.id, {"settled_at": DBNOW, "settled_by": ctx.user_id, "note": note[:500]})
    return {"refused_step_id": row.id, "status": SETTLED}


def _end(c, ctx, status, step_id, command, scan, goods, *, who, asked=False):
    """The one way a step ends without being written, dropped by its worker (ctx) or settled by the office: it is made final
    and its places are compared with the counts since its scan (review v22 A1) - its goods were off their place, or go
    back only now, so a difference counted there meanwhile waits for a check, as after a refused step; also when it was
    refused before the count. who = whose warehouses may be touched. asked: the same end told again asks no more."""
    status = _close(c, step_id, status, ctx.device_id, command, scan)
    if status != WRITTEN and not asked and scan is not None and command not in counting.COMMANDS:
        now = _utc(c.scalar(f"SELECT {NOW[c.dialect]}" + (" AS now_" if c.dialect != "mssql" else "")))
        counting.late_moves(c, replace(ctx, client_time=min(scan, now), scan_time=None), own_places(c, who, goods, scan))
    return status


def _close(c, step_id, status, device_id, command, scanned):
    """Makes a step that is not written final, so it never is. Returns its status: the new one, the one it was closed
    with before, or WRITTEN."""
    key, p = "step_scope <> 0 AND client_step_id = %(s)s", {"s": step_id}      # Z107: under any device it was connected as
    step = max(locked(c, "client_command", key, p), key=lambda r: r.final, default=None)
    if step is not None and step.final:
        was = json.loads(step.result or "{}").get("status")
        return was if was in (SETTLED, DROPPED) else WRITTEN
    stored = json.dumps({"status": status})
    if step is None:
        insert(c, "client_command", dict(step_scope=device_id, client_step_id=step_id, device_id=device_id,
                                         command=command, fingerprint=OFFICE, final=True, client_time=scanned,
                                         scan_time=scanned, result=stored), returning=False)
    else:
        c.execute(f"UPDATE {S}.client_command SET final = %(f)s, result = %(r)s WHERE {key}", {**p, "f": True, "r": stored})
    return status


def _checked(args):
    """The arguments of a dropped step as the scanner tells them: only numbers of rows, the quantity, the tag and the
    lines with these."""
    out = {k: v for k, v in args.items()
           if (k.endswith("_id") and type(v) is int and 0 < v < 2 ** 31)
           or (k == "qty" and re.fullmatch(r"\d{1,9}([.]\d{1,3})?", str(v)))
           or (k == "tag_code" and isinstance(v, str) and len(v) <= 40)}
    for k in LINES:
        if isinstance(args.get(k), list):
            out[k] = [_checked({x: v for x, v in line.items() if x not in LINES})
                      for line in args[k][:LINES_MAX] if isinstance(line, dict)]
    return out


def _warehouse_told(c, user_id, command, out):
    """The warehouse of a step the server never got: of the first thing it names, else the only one of its person."""
    from .api.warehouse_scope import allowed, target
    from .domain import COMMANDS as every
    module = every[command].__module__.rsplit(".", 1)[-1] if command in every else ""
    whs = c.column(f"SELECT id FROM {S}.warehouse")
    if out.get("warehouse_id") in whs:
        return out["warehouse_id"]
    for k, v in out.items():
        sql = None if isinstance(v, list) else target(module, k)
        wh = None if sql is None else c.scalar(sql, {"v": normalize_code(v) if k == "tag_code" else v})
        if wh in whs:
            return wh
    mine = allowed(c, user_id) or whs
    return next(iter(mine)) if len(mine) == 1 else None


def drop_refused_step(c, ctx, *, dropped_step, dropped_command, dropped_time=None, dropped_args=None, told_settled=False):
    """The worker dropped a step on the scanner that the server refused or gave no answer to (Z108): it is never written,
    and the office sees that the worker gave it up, however soon after the scan (late). Returns status "written" when the
    server has written it after all. told_settled: the scanner told the worker nothing about the goods but that the office
    settled the step, so they did not go back."""
    if not re.fullmatch(r"[a-z_]{1,40}", dropped_command):
        raise DomainError("invalid_value", "The command does not exist")
    scan = None if dropped_time is None else _utc(dropped_time)
    kept = locked_each(c, "refused_step", "client_step_id = %(s)s", {"s": dropped_step})
    row = next((r for r in kept if r.user_id == ctx.user_id), None)
    if row is None and (kept or c.scalar(
            f"SELECT COUNT(*) FROM {S}.client_command k LEFT JOIN {S}.work_session w ON w.id = k.session_id "
            "WHERE k.step_scope <> 0 AND k.client_step_id = %(s)s AND (w.user_id IS NULL OR w.user_id <> %(u)s)",
            {"s": dropped_step, "u": ctx.user_id})):                 # somebody else's (K11)
        raise DomainError("not_found", "{what} does not exist", what=Msg("Refused step"))
    if told_settled and row is not None and row.settled_at is not None:
        # only cleared from the list of the scanner: no goods go back, so it is no work for the office (capability review
        # 419) and the counts since the settling hold, also one still in a queue - no dropped_at (420)
        return {"status": SETTLED}
    told = _checked(dropped_args or {})
    goods, again = counting.goods_of(c, told), row is not None and row.dropped_at is not None
    if row is not None:
        goods |= counting.goods_of(c, counting.kept_args(row))
    status = _end(c, ctx, DROPPED, dropped_step, dropped_command if row is None else row.command,
                  scan or (None if row is None else _utc(row.client_time)), goods, who=ctx.user_id, asked=again)
    if status == WRITTEN or again:
        return {"status": status}
    when = ctx.scanned or DBNOW                   # when the worker dropped it, not when the scanner got the network back
    if row is None:                                                  # no answer: the server knows it only from the worker
        insert(c, "refused_step", dict(
            device_id=ctx.device_id, client_step_id=dropped_step, user_id=ctx.user_id, client_time=scan,
            command=dropped_command, args=_args(told), step_lines=_lines(told), code="no_answer", dropped_at=when, late=True,
            warehouse_id=_warehouse_told(c, ctx.user_id, dropped_command, told),
            message=json.dumps(to_json(Msg("The scanner got no answer to this step")))), returning=False)
    else:
        # also one the office settled before: the goods may go back only now (A1), so it waits for the office again (review
        # v23 B1). settled_by and note stay: the office must see what it already put right, not book it twice
        update(c, "refused_step", row.id, {"dropped_at": when, "late": True, "settled_at": None})
    return {"status": status}


# a step that was sent again and written is through: it is not in the list; one the worker dropped waits for the office
WAITING = (f"r.settled_at IS NULL AND (r.dropped_at IS NOT NULL OR NOT EXISTS (SELECT 1 FROM {S}.client_command k "
           "WHERE k.step_scope <> 0 AND k.client_step_id = r.client_step_id AND k.final = %(final)s))")
