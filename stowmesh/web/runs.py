"""Picking runs on the web (review v19 #287): the runs still to be picked of a warehouse — who has them, how far they
are, since when nobody worked on them — and for the supervisor giving a run to a picker by name (assign_run, also a
run in progress: its started orders go along) or taking it back to the pool (unassign_run). With pick_assign = push
this is how the work is handed out; with pull the supervisor uses it for a stale run."""
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..core import S, setting
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, can, do, posted
from .reports import _int, warehouses, zone_of

DONE = {"assigned": Msg("The run is given to the picker — he sees it on the scanner."),
        "unassigned": Msg("The run is back in the pool.")}


def _aware(v):
    return v if v is None or v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def _page(request, me, status=200, errors=None, wh=None):
    q = request.query_params
    now = datetime.now(timezone.utc)
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(q.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        runs, pickers, mode, idle = [], [], None, 0
        if wh is not None:
            mode, idle = setting(c, wh, "pick_assign"), int(setting(c, wh, "pick_abandon_min"))
            runs = c.all(f"""
SELECT r.id, r.method, r.status, r.part_no, r.priority, r.started_at, r.last_seen_at, r.cart_dropped_at, r.assigned_to,
       w.id AS wave_id, w.wave_no, u.display_name AS assigned_name,
       (SELECT COUNT(*) FROM {S}.task t WHERE t.pick_run_id = r.id) AS tasks,
       (SELECT COUNT(*) FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('done', 'cancelled')) AS tasks_done
  FROM {S}.pick_run r LEFT JOIN {S}.wave w ON w.id = r.wave_id LEFT JOIN {S}.app_user u ON u.id = r.assigned_to
 WHERE r.warehouse_id = %(w)s AND r.status IN ('open', 'assigned', 'in_progress')
 ORDER BY r.priority DESC, r.id""", {"w": wh})
            pickers = c.all(f"""
SELECT u.id, u.display_name FROM {S}.app_user u
 WHERE u.is_active = %(a)s AND EXISTS (SELECT 1 FROM {S}.user_role ur WHERE ur.user_id = u.id
                                       AND ur.role IN ('picker', 'supervisor'))
   AND (NOT EXISTS (SELECT 1 FROM {S}.user_warehouse x WHERE x.user_id = u.id)
        OR EXISTS (SELECT 1 FROM {S}.user_warehouse x WHERE x.user_id = u.id AND x.warehouse_id = %(w)s))
 ORDER BY u.display_name""", {"a": True, "w": wh})
        tz = zone_of(whs, wh)
    limit = now - timedelta(minutes=idle)
    stale = {r.id for r in runs if r.status != "open" and (_aware(r.last_seen_at) or now) < limit}
    return render(request, "runs.html", status, me=me, whs=whs, wh=wh, runs=runs, pickers=pickers, mode=mode,
                  idle=idle, stale=stale, tz=tz, errors=errors or [], step=str(uuid.uuid4()),
                  can_assign=can(me, "assign_run"), can_unassign=can(me, "unassign_run"),
                  done=DONE.get(q.get("done")))


@router.get("/runs")
def runs_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _act(request, me, form):
    wh, run_id, step = _int(form.get("warehouse")), _int(form.get("run")) or 0, form.get("step")
    if form.get("action") == "assign":
        user_id = _int(form.get("user"))
        if user_id is None:
            return _page(request, me, 400, [Msg("Choose the picker.")], wh)
        _, err = do(request, me, "assign_run", step, run_id=run_id, user_id=user_id)
        done = "assigned"
    elif form.get("action") == "unassign":
        _, err = do(request, me, "unassign_run", step, run_id=run_id)
        done = "unassigned"
    else:
        err, done = Msg("Unknown step."), None
    if err:
        return _page(request, me, 409, [err], wh)
    return back(f"/web/runs?warehouse={wh}", done)


@router.post("/runs")
async def runs_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_act, request, me, form)
