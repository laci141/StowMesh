"""Pick tasks: stable IDs of work that the scanner sees.

A task kind='pick' = pick an order line. All open allocations of the line belong to it (allocation.task_id).
Replanning (Z25), tag swap (Z31), moving the own allocation (Z17) and "Not found" (Z22) change
allocations, the task stays the same. A task is closed when it has no open allocation: done if something was
picked from it, otherwise cancelled. When the line gets an allocation again later (a new version of the order), a new task is created.

A task is changed only by whoever holds the lock of its order line (order -> line -> task -> allocation …).
The exception is "Later" (later_at), which locks nothing after the task is written.
"""
from . import runs
from .core import DBNOW, S, DomainError, Msg, Retry, effective, find_tag, insert, new_status, one, parse_tag, set_status

LIVE = ("open", "assigned", "in_progress")
_LIVE_SQL = "('open', 'assigned', 'in_progress')"


def line_task(c, ctx, order, line):
    """The live task of a line (locked by the caller); if there is none, it is created. A new task of a released order gets
    jazdu (runs.attach_task)."""
    tid = c.scalar(f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s AND kind = 'pick' "
                   f"AND status IN {_LIVE_SQL}", {"l": line.id})
    if tid is None:
        tid = insert(c, "task", dict(warehouse_id=order.warehouse_id, kind="pick", item_id=line.item_id,
                                     outbound_order_id=order.id, outbound_line_id=line.id))
        new_status(c, ctx, "task", tid, "open")
        runs.attach_task(c, ctx, order, tid)
    return tid


def picked(c, ctx, task_id, q):
    """Picking q from a task: the first pick assigns it to the picker and starts it."""
    t = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s", {"t": task_id}, Msg("Task"))
    c.execute(f"UPDATE {S}.task SET qty_done = qty_done + %(q)s WHERE id = %(t)s", {"q": q, "t": t.id})
    if t.status in ("open", "assigned"):
        set_status(c, ctx, "task", t.id, t.status, "in_progress", extra={"assigned_to": ctx.user_id})
    runs.task_picked(c, ctx, t)


def settle(c, ctx, line_id, reason):
    """Closes the live task of a line if it no longer has an open allocation. Returns the state of the task (None = the line has no task)."""
    t = c.one(f"SELECT * FROM {S}.task WHERE outbound_line_id = %(l)s AND kind = 'pick' AND status IN {_LIVE_SQL}",
              {"l": line_id})
    if t is None:
        return None
    if c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s AND status = 'open'", {"t": t.id}):
        return t.status
    runs.task_closed(c, t)
    if t.qty_done > 0:
        if t.status != "in_progress":
            set_status(c, ctx, "task", t.id, t.status, "in_progress")
        set_status(c, ctx, "task", t.id, "in_progress", "done", extra={"done_at": DBNOW})
        return "done"
    set_status(c, ctx, "task", t.id, t.status, "cancelled", reason, extra={"done_at": DBNOW})
    return "cancelled"


def task_allocation(c, task_id, *, qty=None, location_id=None, tag_code=None, skip_location_id=None, exact=False):
    """A task and its open allocation that is taken from: on the scanned tag, then on the scanned
    location (a tag in it too), otherwise the first in route order (exact=True: otherwise the error not_at_location).
    An allocation whose rest covers qty is preferred.
    skip_location_id = allocations on this location do not count (the goods are on the cart of the run already)."""
    t = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s AND kind = 'pick'", {"t": task_id}, Msg("Task {id}", id=task_id))
    if t.status not in LIVE:
        raise DomainError("task_closed", "Task {id} is already done" if t.status == "done" else "Task {id} was cancelled",
                          id=t.id, data={"task_id": t.id, "status": t.status})
    rows = c.all(f"""
SELECT a.*, s.location_id, le.effective_id, a.qty - a.picked_qty - a.short_qty AS rest
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE a.task_id = %(t)s AND a.status = 'open'
 ORDER BY CASE WHEN le.walk_seq IS NULL THEN 1 ELSE 0 END, le.walk_seq, a.id""", {"t": t.id})
    if not rows:
        raise Retry()                   # the task was closed between two reads — again, then task_closed
    if skip_location_id is not None:
        rows = [r for r in rows if r.location_id != skip_location_id]
        if not rows:
            raise DomainError("nothing_to_move", "Task {id} has all its goods on the cart already", id=t.id)
    want_loc = want_eff = None
    if tag_code:
        tag = find_tag(c, parse_tag(c, tag_code, wh=t.warehouse_id, lookup=True))
        if tag is not None and tag.warehouse_id != t.warehouse_id:      # U6: a tag of another warehouse as with M20
            raise DomainError("wrong_location", "The scanned tag belongs to another warehouse",
                              data={"task_id": t.id, "location_id": rows[0].location_id})
        if tag is not None:
            want_loc, want_eff = tag.id, effective(c, tag.id).effective_id
    elif location_id is not None:
        eff = effective(c, location_id)
        if eff.warehouse_id != t.warehouse_id:      # M20: a location of another warehouse — understandable, not a DB error
            raise DomainError("wrong_location", "The scanned location belongs to another warehouse",
                              data={"task_id": t.id, "location_id": rows[0].location_id})
        want_loc, want_eff = location_id, eff.effective_id
    fits = (lambda r: qty is None or r.rest >= qty)
    exact = exact and want_eff is not None  # K15: "Not found" / "Later" applies only to the place where the picker stands
    for match in (lambda r: r.location_id == want_loc and fits(r), lambda r: r.location_id == want_loc,
                  lambda r: r.effective_id == want_eff and fits(r), lambda r: r.effective_id == want_eff,
                  *(() if exact else (fits,))):
        for r in rows:
            if match(r):
                return t, r
    if exact:
        raise DomainError("not_at_location", "The task has nothing left at this place — continue to the next place",
                          data={"task_id": t.id, "location_id": rows[0].location_id})
    return t, rows[0]


def task_state(c, task_id):
    """State of a task after a step: what is still left to pick from it."""
    t = c.one(f"SELECT status, qty_done FROM {S}.task WHERE id = %(t)s", {"t": task_id})
    left = c.scalar(f"SELECT COALESCE(SUM(qty - picked_qty - short_qty), 0) FROM {S}.allocation "
                    "WHERE task_id = %(t)s AND status = 'open'", {"t": task_id})
    return {"task_id": task_id, "task_status": t.status, "task_done": t.qty_done, "task_left": left}
