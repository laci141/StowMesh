"""Steps of the scanners the server refused (Z104, review v20 A9): goods may already lie elsewhere than the stock says.

A scanner without the network keeps its steps; one the server refuses later (the receipt was closed meanwhile) is seen
only by the worker, who may drop it, or the scanner is lost. So every refused step of a signed-in person is kept: who,
when, what and why. The office gets the late ones (sent more than LATE_S after the scan) on the page Not through and
settles them with a note. A step sent again and accepted is through by itself; one the office settled is never written
later (its record in client_command is final), so the goods are not booked twice.
"""
import json
import logging
from datetime import timezone

from .core import DBNOW, NOW, S, DomainError, insert, lock, locked, require_role, update
from .db import DatabaseError, IntegrityError
from .i18n import Msg, to_json

log = logging.getLogger("stowmesh.refusals")

COMMANDS = ("settle_refused_step",)
LATE_S = 60                     # an online refusal is seen by the worker at once; a later step came from the queue
ARGS_MAX = 4000
VALUE_MAX = 400                 # a photo is not kept
SETTLED = "settled"
OFFICE = "0" * 64                # fingerprint of a record written by settling: no step came with it
# the office dealt with the step already
NOT_KEPT = {"step_settled"}


def _args(kw):
    out = {}
    for k, v in kw.items():
        if v is None or len(json.dumps(v, default=str)) > VALUE_MAX:
            continue
        out[k] = v
        if len(json.dumps(out, default=str)) > ARGS_MAX:
            del out[k]
    return json.dumps(out, default=str)


def _utc(t):
    return t if t is None or t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def keep(db, ctx, command, kw, code, msg, warehouse_id):
    """Records a refused step; a failure is only logged (the scanner gets its refusal in any case)."""
    if code in NOT_KEPT or ctx.device_id is None or ctx.client_step_id is None:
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
        row = next(iter(locked(c, "refused_step", "client_step_id = %(s)s AND (device_id = %(d)s OR user_id = %(u)s)",
                               {"s": ctx.client_step_id, "d": ctx.device_id, "u": ctx.user_id})), None)
        now = _utc(c.scalar(f"SELECT {NOW[c.dialect]}" + (" AS now_" if c.dialect != "mssql" else "")))
        scan = _utc(ctx.client_time)
        what = {"command": command, "args": _args(kw), "code": code,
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
    key = "step_scope <> 0 AND client_step_id = %(s)s"            # Z107: under any device the scanner was connected as
    p = {"s": row.client_step_id}
    step = max(locked(c, "client_command", key, p), key=lambda r: r.final, default=None)
    if step is not None and step.final:
        raise DomainError("bad_state", "The scanner sent the step again meanwhile and it is written")
    stored = json.dumps({"status": SETTLED})
    if step is None:
        insert(c, "client_command", dict(step_scope=row.device_id, client_step_id=row.client_step_id,
                                         device_id=row.device_id, command=row.command, fingerprint=OFFICE,
                                         final=True, client_time=row.client_time, scan_time=row.client_time,
                                         result=stored), returning=False)
    else:
        c.execute(f"UPDATE {S}.client_command SET final = %(f)s, result = %(r)s WHERE {key}",
                  {**p, "f": True, "r": stored})
    update(c, "refused_step", row.id, {"settled_at": DBNOW, "settled_by": ctx.user_id, "note": note[:500]})
    return {"refused_step_id": row.id, "status": SETTLED}


# a step that was sent again and written is through: it is not in the list
WAITING = (f"r.settled_at IS NULL AND NOT EXISTS (SELECT 1 FROM {S}.client_command k WHERE k.step_scope <> 0 "
           "AND k.client_step_id = r.client_step_id AND k.final = %(final)s)")
