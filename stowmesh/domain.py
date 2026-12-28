"""Domain layer — the only place through which data is written (docs/data-model.md; decisions Z…: docs/decisions.md).

run() executes a command in one short transaction (B1):
  * Z8 — a step from a scanner (client_step_id) carries a fingerprint of the command and its business arguments; a
    repeat with the same fingerprint returns the stored result, with another one it fails with step_conflict;
  * Z38 — the result "waiting for a replan" is not final (final = false): a repeat with the same ID runs the step again;
  * Z14 — a unique key violation (concurrent creation of a row), a deadlock and a serialization failure repeat the
    whole transaction (the pooled connection is rolled back after the error), at most MAX_TRIES times;
  * Z30 — signals and replan requests of a refused step are written in a separate transaction.

Commands live in modules by area (orders, receipt, returns, issues, stockops, outbound, dispatch, counting, signals, waves, space).
SQL is written directly (no ORM); STOWMESH_SQL_LOG=1 prints every statement sent.
"""
import hashlib
import inspect
import json
import logging
import random
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from . import (admin, carriers, carts, counting, differences, dispatch, free_receipt, holds, issues, items, loans, new_goods, orders, outbound, parcel_checks, printing, putaway, receipt, refusals, returns, runs,
               shipments, signals, space, stockops, tagreturn, waves)
from .core import NOW, S, Ctx, DomainError, Retry, add_replan, bad_text, find_tag, insert, j, normalize_code, own_places, same_replan, signal
from .db import DatabaseError, IntegrityError, Overloaded, is_retryable, is_unique_violation
from .i18n import to_json

__all__ = ["run", "Ctx", "DomainError", "COMMANDS", "fingerprint", "_insert"]

MAX_TRIES = 10
log = logging.getLogger("stowmesh.domain")

COMMANDS = {}
for _mod in (items, orders, receipt, free_receipt, returns, issues, holds, loans, stockops, putaway, tagreturn, outbound, carts, dispatch,
             shipments, parcel_checks, new_goods, counting, differences, signals, waves, space, admin, printing, carriers, refusals):
    for _name in _mod.COMMANDS:
        COMMANDS[_name] = getattr(_mod, _name)

INTERNAL = {_name: getattr(_mod, _name) for _mod in (waves, dispatch, outbound)   # parts of other steps, not in the API
            for _name in _mod.INTERNAL}

_insert = insert      # tests and tools create master data directly


def _allowed(db, c):
    """Allowed state transitions; read through the already borrowed connection c — a second pooled connection would,
    with a full pool, wait on each other (all threads hold one and wait for another)."""
    if getattr(db, "_allowed", None) is None:
        db._allowed = {(r.entity, r.from_status, r.to_status) for r in c.all(
            f"SELECT entity, from_status, to_status FROM {S}.status_transition")}
    return db._allowed


def _canon(key, v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, Decimal)) or (isinstance(v, str) and "qty" in key):
        try:
            return str(Decimal(str(v)).quantize(Decimal("0.001")))
        except Exception:  # noqa: BLE001 — non-numeric text stays text; a huge number (M12) as the text of the number
            return v.strip() if isinstance(v, str) else str(v)
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (list, tuple)):
        return [_canon(key, x) for x in v]
    if isinstance(v, dict):
        return {str(k): _canon(str(k), x) for k, x in v.items()}
    if isinstance(v, (date, datetime, UUID)):
        return str(v)
    return str(v)


def fingerprint(command, kw):
    """Z8 (N9): SHA-256 of the canonical JSON of the command name and business arguments (quantities with 3 decimals)."""
    body = json.dumps({"command": command, "args": {k: _canon(k, v) for k, v in kw.items()}},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode()).hexdigest()


# Parameters added to commands since 13a3bd8 (review v20 A5): a server before them wrote the fingerprint without them.
ADDED_PARAMS = {"receive": ("adopt",), "receive_return": ("adopt",), "putaway": ("adopt",),
                "capture_new_goods": ("adopt",), "receive_unexpected": ("adopt",),
                "create_count": ("zone_code", "code_prefix"), "confirm_difference_batch": ("version", "categories"),
                "set_setting": ("keep",), "save_user": ("warehouse_ids",), "opening": ("fifo_date",),
                "drop_refused_step": ("told_settled",)}


def step_fingerprints(command, fn, kw):
    """Review v20 A5: (the fingerprint written today, those a server of an older version wrote for the same step).
    Today's leaves out arguments equal to their default, so a parameter added later does not change it; the older
    ones carried every argument, before ADDED_PARAMS without these. A step written before an update of the server
    whose answer was lost is thus recognized by the new server and not refused as step_conflict."""
    defaults = {p.name: p.default for p in inspect.signature(fn).parameters.values()
                if p.default is not inspect.Parameter.empty}
    plain = {k for k, v in kw.items() if k in defaults and _canon(k, v) == _canon(k, defaults[k])}
    added = plain & set(ADDED_PARAMS.get(command, ()))
    return (fingerprint(command, {k: v for k, v in kw.items() if k not in plain}),
            {fingerprint(command, kw), fingerprint(command, {k: v for k, v in kw.items() if k not in added})})


STEP_KEY = "step_scope = %(sc)s AND client_step_id = %(s)s"   # Z57 (K11): a step belongs to a scanner or the inbox


def _utc(t):
    return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def _clamped(c, ctx):
    """B2 offline (design 20, 4.3): a step from the queue of a device carries the time of its scan; the server keeps it
    within (start of the session, now] — a wrong clock of a device never writes a time from the future or before the
    person signed in. scan_time keeps the time before the session (the person signed in again with steps waiting): what
    others wrote since the scan is found by it."""
    if ctx.client_time is None:
        return ctx
    r = c.one(f"SELECT {NOW[c.dialect]} AS now_, (SELECT started_at FROM {S}.work_session WHERE id = %(s)s) AS started",
              {"s": ctx.session_id})
    scan = t = min(_utc(ctx.client_time), _utc(r.now_))
    if r.started is not None:
        t = max(t, _utc(r.started))
    return replace(ctx, client_time=t, scan_time=scan)


def _elsewhere(c, ctx):
    """The other device under which the step of this person is recorded, None = under no other. Z107: the queue of a
    scanner outlives its connection as another device, so its steps come again under the new one. Only the person's own
    ones: nobody gets a result of someone else (K11); a record written by settling a refused step has no session."""
    if ctx.inbox:
        return None
    return c.scalar(f"SELECT k.step_scope FROM {S}.client_command k LEFT JOIN {S}.work_session w ON w.id = k.session_id "
                    "WHERE k.client_step_id = %(s)s AND k.step_scope <> 0 AND k.step_scope <> %(sc)s "
                    "AND (w.user_id = %(u)s OR k.fingerprint = %(o)s) ORDER BY k.final DESC",
                    {"s": ctx.client_step_id, "sc": ctx.step_scope, "u": ctx.user_id, "o": refusals.OFFICE})


def _step_record(c, ctx):
    """The record of the step, locked, or None. One not written yet passes to the device that sends the step now: its
    movements are found by the device and the step."""
    from .core import locked
    s, sc = ctx.client_step_id, ctx.step_scope
    rows = locked(c, "client_command", STEP_KEY, {"s": s, "sc": sc})
    if rows:
        return rows[0]
    other = _elsewhere(c, ctx)
    if other is None:
        return None
    rows = locked(c, "client_command", STEP_KEY, {"s": s, "sc": other})
    if not rows:
        raise Retry()
    if not rows[0].final:
        c.execute(f"UPDATE {S}.client_command SET step_scope = %(d)s, device_id = %(d)s, session_id = %(w)s "
                  f"WHERE {STEP_KEY}", {"d": ctx.device_id, "w": ctx.session_id, "s": s, "sc": other})
    return rows[0]


ITEM_OF = {"stock_id": "stock", "task_id": "task", "inbound_line_id": "inbound_line", "loan_id": "loan"}


def _same_item(c, ctx, kw):
    """Review v22 A5: after a restore of an older backup the numbers of rows are given out again, so a step waiting on a
    scanner would move other goods. It says which item it was done with; a row of another item refuses it. The codes of
    printed tags are given out again as well: checked where the tag alone names the goods (tag_move, count_scan,
    tag_return); a command with a row or an item compares its tag itself."""
    if ctx.item_id is None:
        return
    items = [c.scalar(f"SELECT item_id FROM {S}.{table} WHERE id = %(i)s", {"i": kw[k]})
             for k, table in ITEM_OF.items() if kw.get(k) is not None]
    if not items and kw.get("item_id") is None and kw.get("tag_code"):
        tag = find_tag(c, normalize_code(kw["tag_code"]))
        items = [tag and tag.tag_item_id]
    for item in items:
        if item is not None and item != ctx.item_id:
            raise DomainError("wrong_item", "The step was done with other goods than its record says now (the database was "
                              "restored from a backup?) — check where the goods are and do it again")


def _from_queue(ctx):
    return ctx.scanned is not None and _utc(ctx.scanned) < datetime.now(timezone.utc) - timedelta(seconds=counting.LATE_S)


def _attempt(db, ctx, command, fn, fp, older, kw, follow, in_step=None):
    with db.begin(snapshot=getattr(fn, "snapshot", False)) as c:
        ctx = _clamped(c, ctx)
        c.allowed = _allowed(db, c)
        c.new_replans = follow["replans"] = []
        c.refills = follow["refills"] = {}
        c.print_jobs = follow["prints"] = []
        c.carrier_requests = follow["carriers"] = []
        c.moved = set()
        runs.reset(c)
        step = ctx.client_step_id
        if step is not None:
            if ctx.device_id is None:
                raise DomainError("device_required", "A step from a scanner must carry the device")
            key = {"s": step, "sc": ctx.step_scope}
            row = _step_record(c, ctx)
            if row is not None:
                closed = json.loads(row.result).get("status") if row.final else None
                if closed == refusals.SETTLED:                                                            # Z104
                    raise DomainError("step_settled", "The office already settled this step — it is not written again")
                if closed == refusals.DROPPED and command != "drop_refused_step":                         # Z108
                    raise DomainError("step_dropped", "The step was dropped on the scanner — it is not written")
                if (row.command != command or row.fingerprint not in {fp, *older}) and row.final:
                    raise DomainError("step_conflict", "Step {step} was already used with other data ({command})",
                                      step=step, command=row.command)
                if not row.final:           # a step refused or waiting for a replan may come again with corrected data
                    c.execute(f"UPDATE {S}.client_command SET command = %(c)s, fingerprint = %(fp)s "
                              f"WHERE {STEP_KEY}", {"c": command, "fp": fp, **key})
                if row.final:
                    return {**json.loads(row.result), "replayed": True}
            else:
                insert(c, "client_command", dict(step_scope=ctx.step_scope, client_step_id=step,
                                                 device_id=ctx.device_id, session_id=ctx.session_id, command=command,
                                                 fingerprint=fp, final=True, client_time=ctx.client_time,
                                                 scan_time=ctx.scan_time,
                                                 result="{}"), returning=False)
        _same_item(c, ctx, kw)
        if step is not None and command not in counting.COMMANDS and _from_queue(ctx):
            counting.hold_rounds(c, counting.goods_of(c, kw))
        result = j(fn(c, ctx, **kw))
        if in_step is not None:
            result = j(in_step(c, result))
        counting.late_moves(c, ctx, c.moved)
        runs.flush(c, ctx)
        if step is not None:
            if _from_queue(ctx) and _elsewhere(c, ctx) is not None:
                raise Retry()               # Z107: written under the former device while this one waited for its rows
            c.execute(f"UPDATE {S}.client_command SET result = %(r)s, final = %(f)s WHERE {STEP_KEY}",
                      {"r": json.dumps(result), "f": True, **key})
        return result


def _after_reject(db, ctx, command, fp, err):
    """Writes the signals and replans of a refused step (the step itself was rolled back). Z38: with a replan it
    stores the result pending_replan with final = false, so that a repeat with the same ID runs it.
    K26: a refused step is recorded (final = false, status rejected) — its repeat with the same ID and data does not
    write the signals again and returns the same open replan requests."""
    step = ctx.client_step_id
    with db.begin() as c:
        ctx = _clamped(c, ctx)
        c.allowed = _allowed(db, c)
        key = {"s": step, "sc": ctx.step_scope}
        prev = _step_record(c, ctx) if step is not None else None
        again = (prev is not None and prev.command == command and prev.fingerprint == fp and not prev.final
                 and json.loads(prev.result or "{}").get("code") == err.code)     # M23: a new reason = new signals
        if not again:
            for s in err.signals:
                signal(c, ctx, s.wh, s.location_id, s.item_id, s.kind, note=s.note)
        ids = []
        for r in err.replans:
            rid = add_replan(c, ctx, r) or same_replan(c, r)
            if rid:
                ids.append(rid)
        result = j({"status": "pending_replan", "code": err.code, "message": str(err),
                    "message_i18n": to_json(err.msg), "replan_ids": ids, **err.data}) if err.replans else None
        if step is not None:
            stored = json.dumps(result if result is not None else {"status": "rejected", "code": err.code})
            if prev is None:
                insert(c, "client_command", dict(step_scope=ctx.step_scope, client_step_id=step,
                                                 device_id=ctx.device_id, session_id=ctx.session_id, command=command,
                                                 fingerprint=fp, final=False, client_time=ctx.client_time,
                                                 scan_time=ctx.scan_time,
                                                 result=stored), returning=False)
            elif not prev.final:
                c.execute(f"UPDATE {S}.client_command SET command = %(c)s, fingerprint = %(fp)s, result = %(r)s "
                          f"WHERE {STEP_KEY}", {"c": command, "fp": fp, "r": stored, **key})
        return result


def _recorded_reject(db, ctx, command, fp, err):
    """_after_reject; the same refused step sent twice at once writes the same record — the second attempt sees it."""
    for attempt in range(MAX_TRIES):
        try:
            return _after_reject(db, ctx, command, fp, err)
        except (Retry, IntegrityError, DatabaseError) as e:
            if attempt + 1 == MAX_TRIES or not (isinstance(e, Retry) or is_retryable(e)):
                raise
            _pause(attempt)


def late_refused(db, ctx, command, kw):
    """A refused step does not mean the goods were not carried: when its places were counted after the scan, their
    differences wait for a check as after a step that went through (counting.late_moves). Once for each place: a step
    sent again and refused again does not ask for another count of a place counted since. One refused before the count
    has not asked yet. Only places in the warehouses of the person at the scan: a step refused for naming a foreign one
    (403) must change nothing there (review v22 A15)."""
    if ctx.device_id is None or ctx.scanned is None or command in counting.COMMANDS:
        return
    for attempt in range(MAX_TRIES):
        try:
            with db.begin() as c:
                c.allowed = _allowed(db, c)
                counting.late_moves(c, _clamped(c, ctx), own_places(c, ctx.user_id, counting.goods_of(c, ctx.named(kw)), ctx.scanned),
                                    refused=True)
            return
        except Exception as e:  # noqa: BLE001 — the scanner gets its refusal in any case
            if attempt + 1 == MAX_TRIES or not (isinstance(e, (IntegrityError, DatabaseError)) and is_retryable(e)):
                log.exception("a late refused step %s: its places were not checked", command)
                return
            _pause(attempt)


def _pause(attempt):
    """Before a repeat: transactions that met in a deadlock do not start again at the same moment."""
    time.sleep(random.uniform(0, min(0.02 * 2 ** attempt, 0.3)))


def _follow_up(db, ctx, follow, result):
    """Side effects of a committed step, each in its own transaction (the step itself is committed; an error is only
    logged):
      * M1 — replan requests created in the step (other allocations on "Not found", a moved tag, a count shortage)
        are processed at once; the failed ones stay open and the scheduler takes them (wave_tick);
      * Z88 — print jobs made in the step go to the printers (a failed one stays failed for a reprint);
      * M7 — re-allocation of short orders after a step that added usable stock; the result goes to "refilled"
        (the stored result of the step for repeats does not have it — re-allocation is not repeated; U1: what fails
        is re-allocated by the scheduler)."""
    side = Ctx(user_id=ctx.user_id)
    if follow["prints"] and not getattr(db, "defer_prints", False):     # Z88: labels after the commit
        try:
            printing.send_jobs(db, follow["prints"])
        except Exception:  # noqa: BLE001 — a printer must not bring down a committed step
            log.exception("sending print jobs %s failed — the scheduler sends them again", follow["prints"])
    if follow["carriers"] and not getattr(db, "defer_carriers", False):     # Z89: calls to carriers after the commit
        try:
            carriers.process(db, follow["carriers"])
        except Exception:  # noqa: BLE001 — a carrier must not bring down a committed step
            log.exception("carrier requests %s failed — the scheduler tries again", follow["carriers"])
    if not getattr(db, "defer_replans", False):
        for rid in follow["replans"]:
            try:
                run(db, side, "process_replan", request_id=rid)
            except Exception:  # noqa: BLE001 — a side effect must not bring down a committed step
                log.exception("process_replan %s after the step failed — stays open for the scheduler", rid)
    refilled = []
    for wh, items in sorted(follow["refills"].items()):
        refilled += refill_items(db, side, wh, items)
    if follow["refills"] and isinstance(result, dict) and "refilled" in result:
        result = {**result, "refilled": refilled}
    return result


def _contesting_replans(db, ctx, wh, items, errors):
    """S1: open replan requests of items that compete for free goods are processed before re-allocation regardless
    of age — otherwise a steady stream of young requests (the scheduler takes only those older than 2 min) would stop
    re-allocation of the item. process_replan reads the state again after the lock; a race with the step that created
    the request is safe. An unprocessed one stays open (re-allocation of the item waits, 12_replan_stale)."""
    from .core import CONTESTING_REPLAN, in_list
    from .outbound import _candidates
    items = sorted(items)
    try:
        rows = []
        with db.connect() as c:
            for k in range(0, len(items), 1000):          # SQL Server: at most 2 100 parameters in a statement
                p = {"w": wh}
                rows += c.all(f"SELECT r.id, r.item_id FROM {S}.replan_request r WHERE r.warehouse_id = %(w)s "
                              f"AND r.item_id IN ({in_list('i', items[k:k + 1000], p)}) AND {CONTESTING_REPLAN}", p)
            # only items with allocatable stock — without it re-allocation hands out nothing and the request is
            # processed by whoever created it (the step after commit, the scheduler); early processing would short the order
            asked, free = sorted({r.item_id for r in rows}), set()
            for k in range(0, len(asked), 1000):
                free |= set(_candidates(c, wh, asked[k:k + 1000]))
        rids = [r.id for r in rows if r.item_id in free]
    except Exception as e:  # noqa: BLE001 — the selection does not bring down a committed step or the scheduler
        log.exception("re-allocation: selecting the requests of warehouse %s failed", wh)
        if errors is not None:
            errors.append({"step": "process_replan", "id": wh, "code": getattr(e, "code", "internal"),
                           "message": str(e)})
        return
    for rid in sorted(rids):
        try:
            run(db, ctx, "process_replan", request_id=rid)
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, DomainError):
                log.exception("process_replan %s before re-allocation failed", rid)
            # T6: in the scheduler the pass over requests already tried the same request — the error is reported once
            if errors is not None and not any(x.get("step") == "process_replan" and x.get("id") == rid
                                              for x in errors):
                errors.append({"step": "process_replan", "id": rid, "code": getattr(e, "code", "internal"),
                               "message": str(e)})


def refill_items(db, ctx, wh, items, errors=None):
    """Re-allocation of short orders for items, each order in its own transaction (U1, U8). An error of one order does
    not stop the others — it is logged (and put in errors); what is not re-allocated is taken by the scheduler (wave_tick)."""
    from .outbound import refill_candidates
    items = set(items)
    if not items:
        return []
    if not getattr(db, "defer_replans", False):
        _contesting_replans(db, ctx, wh, items, errors)
    try:
        with db.connect() as c:
            cands = refill_candidates(c, wh, items)
    except Exception as e:  # noqa: BLE001 — Y3: not even the selection of candidates brings down a committed step (run would repeat it)
        log.exception("re-allocation: selecting the orders of warehouse %s failed", wh)
        if errors is not None:
            errors.append({"step": "refill", "id": wh, "code": getattr(e, "code", "internal"), "message": str(e)})
        return []
    done = []
    for oid, its in cands:
        its = items & its
        if not its:
            continue
        try:
            res = run(db, ctx, "refill_order", order_id=oid, item_ids=sorted(its))
        except Exception as e:  # noqa: BLE001 — a side effect must not bring down a committed step or the scheduler
            log.exception("re-allocation of order %s failed", oid)
            if errors is not None:
                errors.append({"step": "refill_order", "id": oid, "code": getattr(e, "code", "error"),
                               "message": str(e)})
            continue
        items -= set(res["exhausted"])
        if res["refilled"]:
            done.append(res["refilled"])
    return done


def run(db, ctx, command, *, in_step=None, **kw):
    """Runs a command. A repeated client_step_id with the same fingerprint returns the stored result.
    in_step(c, result) -> result runs in the transaction of the step after the command and its result is the stored one
    (the inbox writes order.ack of exactly this version there; review v17 V2)."""
    fn = COMMANDS.get(command) or INTERNAL[command]
    if ctx.device_id is not None and ctx.client_step_id is None:
        raise DomainError("step_required", "A step from a device must carry a step ID (Z8)")
    problem = bad_text(kw)           # Y6: also too deep nesting (the step fingerprint and JSON in the database are recursive)
    if problem:
        raise DomainError("invalid_value", problem)
    if getattr(fn, "outer", False):          # a command of several transactions (scheduler) — each part through run()
        return j(fn(db, ctx, **kw))
    fp, older = step_fingerprints(command, fn, kw) if ctx.client_step_id is not None else (None, ())
    unique_retried = False
    follow = {"replans": [], "refills": {}, "prints": [], "carriers": []}
    for attempt in range(MAX_TRIES):
        try:
            result = _attempt(db, ctx, command, fn, fp, older, kw, follow, in_step)
            return _follow_up(db, ctx, follow, result)
        except DomainError as e:
            if e.code not in refusals.NOT_KEPT:
                late_refused(db, ctx, command, kw)
            if e.signals or e.replans:
                res = _recorded_reject(db, ctx, command, fp, e)
                if res is not None:
                    return res
            raise
        except Retry:
            if attempt + 1 < MAX_TRIES:
                continue
            late_refused(db, ctx, command, kw)
            raise DomainError("concurrent_change", "The data kept changing during the step") from None
        except (IntegrityError, DatabaseError) as e:
            unique = is_unique_violation(e)
            if attempt + 1 < MAX_TRIES and is_retryable(e) and not (unique and unique_retried):
                unique_retried = unique_retried or unique      # concurrent creation: the second attempt sees the row
                _pause(attempt)
                continue
            if unique:                                         # even after the repeat = duplicate data, not a race (K2)
                late_refused(db, ctx, command, kw)
                raise DomainError("duplicate", "A record with the same key already exists") from e
            if is_retryable(e):            # A31: still a deadlock - nothing was decided, the scanner sends the step again
                raise Overloaded(f"{command}: {e}") from e
            raise
