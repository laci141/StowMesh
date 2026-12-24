"""The queue to the ERP on the web (review v19 #2 B3.3): messages the ERP rejected or that were given up after their
attempts. Such a message holds the later messages of its document (they go in order), so the office decides it: back
into the queue with new attempts (the ERP did not get it, e.g. it was down), or resolved manually with a note of what
was done in the ERP (the message is not sent any more and releases the next ones). A receipt part is decided on its
receipt (sent again or booked in the ERP manually) — the same message twice would book the goods twice.

Only the office and the supervisor decide (api/erp.py WATCH); both steps are the same functions as the API.
"""
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from .. import outbox
from ..api.erp import WATCH
from ..api.reads import LIMIT, TOP
from ..core import S, DomainError
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, say, to_login
from .orders import EXPIRED, back, posted
from . import receipts  # noqa: F401  (message_status of the page)
from ..api.warehouse_scope import MESSAGE_WAREHOUSE
from .reports import scope, warehouses, wh_where, zone_of

ROWS_MAX = 500
VIEWS = {"problem": Msg("Rejected and given up"), "waiting": Msg("Waiting to be sent"),
         "resolved": Msg("Resolved manually")}
STATES = {"problem": ("rejected", "dead"), "waiting": ("pending", "sent"), "resolved": ("resolved",)}
DONE = {"requeued": Msg("The message is back in the queue — the ERP gets it again."),
        "resolved": Msg("The message is resolved — it is not sent any more and the next messages of its document go.")}


def _mine(c, me, message_id):
    mine = scope(me)
    return mine is None or c.scalar(f"SELECT {MESSAGE_WAREHOUSE} FROM {S}.outbox_message m WHERE m.id = %(id)s",
                                    {"id": message_id}) in mine


def _rows(c, me, view):
    a, b = (STATES[view] * 2)[:2]
    p = {"a": a, "b": b, "limit": ROWS_MAX}
    mine = wh_where(me, f"({MESSAGE_WAREHOUSE})", None, p)
    return c.all(f"""
SELECT {TOP[c.dialect]} m.id, m.message_type, m.status, m.attempts, m.last_error, m.created_at, m.handed_at,
       m.aggregate_kind, m.aggregate_id, m.resolved_note, e.code AS erp_code, u.display_name AS resolved_name,
       io.erp_doc_no AS receipt_no, oo.erp_doc_no AS order_no,
       (SELECT COUNT(*) FROM {S}.outbox_message n WHERE n.erp_system_id = m.erp_system_id
           AND n.aggregate_kind = m.aggregate_kind AND n.aggregate_id = m.aggregate_id AND n.seq > m.seq
           AND n.status IN ('pending', 'sent')) AS held_back
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
  LEFT JOIN {S}.app_user u ON u.id = m.resolved_by
  LEFT JOIN {S}.inbound_order io ON io.id = m.aggregate_id AND m.aggregate_kind = 'inbound_order'
  LEFT JOIN {S}.outbound_order oo ON oo.id = m.aggregate_id AND m.aggregate_kind = 'outbound_order'
 WHERE m.status IN (%(a)s, %(b)s) {'AND ' + mine if mine else ''}
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", p)


def _page(request, me, status=200, errors=None, view=None):
    view = view if view in VIEWS else request.query_params.get("view")
    view = view if view in VIEWS else "problem"
    with request.app.state.db.connect() as c:
        rows = _rows(c, me, view)
        whs = warehouses(c, me)
    return render(request, "erp_queue.html", status, me=me, rows=rows, view=view, views=VIEWS,
                  tz=zone_of(whs, None), errors=errors or [],
                  step=str(uuid.uuid4()), can_decide=bool(me.who.roles & WATCH),
                  cut=ROWS_MAX if len(rows) == ROWS_MAX else 0, done=DONE.get(request.query_params.get("done")))


@router.get("/erp-queue")
def erp_queue_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _act(request, me, form):
    if not me.who.roles & WATCH:
        return _page(request, me, 403, [Msg("You are not allowed to do this step.")])
    try:
        message_id = int(form.get("message") or "")
    except ValueError:
        return _page(request, me, 400, [Msg("Unknown step.")])
    db = request.app.state.db
    with db.connect() as c:
        if not _mine(c, me, message_id):
            return _page(request, me, 403, [Msg("You do not work in this warehouse.")])
    try:
        if form.get("action") == "requeue":
            outbox.requeue(db, None, message_id)
            done = "requeued"
        elif form.get("action") == "resolve":
            outbox.resolve(db, message_id, form.get("note"), user_id=me.who.user_id)
            done = "resolved"
        else:
            return _page(request, me, 400, [Msg("Unknown step.")])
    except DomainError as e:
        with db.connect() as c:          # the same form sent twice (a reload, a double click): the step is done already
            now = c.scalar(f"SELECT status FROM {S}.outbox_message WHERE id = %(id)s", {"id": message_id})
        if (form.get("action"), now) not in (("requeue", "pending"), ("requeue", "sent"), ("resolve", "resolved")):
            return _page(request, me, 409, [say(e)])
        done = "requeued" if form.get("action") == "requeue" else "resolved"
    return back("/web/erp-queue", done)


@router.post("/erp-queue")
async def erp_queue_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED])
    return await run_in_threadpool(_act, request, me, form)
