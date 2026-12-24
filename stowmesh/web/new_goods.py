"""Web: queue of new goods (Z86) — what the pickers captured in the app (photos, maker's code, our label, count,
place). The office handles a row: assigns an existing item (SKU or barcode, or one of the similar ones by the
text from the photo), creates a new item of the master data without ERP, or rejects the row with a reason. A row
with a place is received at once when handled; without a place it is stocked later by an ordinary receipt without
a document. Goods not on a receipt (Z90): a known item of a warehouse with an ERP waits until the office pairs it with
a line of a receipt from the ERP (received on it like every receipt) or rejects it.
"""
import uuid

from fastapi import Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..api import new_goods as NG
from ..core import S, setting
from ..i18n import Msg
from ..new_goods import known_item
from . import csrf_ok, current_user, render, router, to_login
from .master import UOMS, own_systems
from .orders import EXPIRED, back, can, do, posted
from .reports import _int, _text, api, own, warehouses, zone_of

STATUS = {"waiting": Msg("Waiting"), "done": Msg("Processed"), "rejected": Msg("Rejected")}
DONE = {"resolved": Msg("Processed — the item has a code and photos, with a place the goods are received."),
        "identified": Msg("The item is assigned — it is an item of the ERP: add the maker's code in the ERP; the goods wait "
                         "for its receipt from the ERP."),
        "paired": Msg("Paired — the goods are received on the line of the receipt from the ERP."),
        "rejected": Msg("The line is rejected.")}


def _page(request, me, status=200, error=None, form=None):
    q = request.query_params
    view = q.get("status") if q.get("status") in STATUS else "waiting"
    rows = api(NG.new_goods, request, status=view)["rows"]
    find_for, find_q = _int(q.get("for")), _text(q.get("q"), 200)
    similar = api(NG.similar, request, q=find_q)["rows"] if find_for and find_q else []
    with request.app.state.db.connect() as c:
        tz = zone_of(warehouses(c, me), None)
        systems = own_systems(c)
        cats = c.column(f"SELECT DISTINCT category FROM {S}.item WHERE category IS NOT NULL ORDER BY category")
        receipt_places = {w.id: setting(c, w.id, "receipt_location") for w in warehouses(c, me)}
    return render(request, "new_goods.html", status, me=me, rows=rows, view=view, views=STATUS, tz=tz, error=error,
                  form=form or {}, error_for=_int((form or {}).get("new_goods_id")), find_for=find_for,
                  find_q=find_q or "", similar=similar, systems=systems, cats=cats, uoms=UOMS,
                  steps={r["new_goods_id"]: str(uuid.uuid4()) for r in rows},
                  receipt_places=receipt_places, done=DONE.get(q.get("done")), can_resolve=can(me, "resolve_new_goods"),
                  can_reject=can(me, "reject_new_goods"))


@router.get("/new-goods")
def new_goods_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


@router.get("/new-goods/{new_goods_id}/photos/{seq}")
def new_goods_photo(request: Request, new_goods_id: int, seq: int):
    me = current_user(request)
    if me is None:
        return to_login(request)
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT content_type, data FROM {S}.new_goods_photo WHERE new_goods_id = %(g)s AND seq = %(q)s",
                  {"g": new_goods_id, "q": seq})
        wh = c.scalar(f"SELECT warehouse_id FROM {S}.new_goods WHERE id = %(g)s", {"g": new_goods_id})
    if r is None or not own(me, wh):
        return Response(status_code=404)
    return Response(content=bytes(r.data), media_type=r.content_type, headers={"Cache-Control": "private, max-age=86400"})


def _act(request, me, form):
    gid, action, step = _int(form.get("new_goods_id")), form.get("action"), form.get("step")
    if gid is None:
        return (None, Msg("The form is not valid, load the page again.")), None
    if action == "assign":
        item_id = _int(form.get("item_id"))
        if item_id is None:
            code = (form.get("code") or "").strip()
            if not code:
                return (None, Msg("Enter the SKU or a barcode of an existing item.")), None
            with request.app.state.db.connect() as c:
                hit = known_item(c, code)
            if hit is None:
                return (None, Msg("I do not know the item “{code}” — try Search similar or create a new one.",
                                  code=code[:60])), None
            item_id = hit.id
        result, err = do(request, me, "resolve_new_goods", step, new_goods_id=gid, item_id=item_id,
                         note=_text(form.get("note"), 500))
        waits = result is not None and any(r.get("waiting") for r in result.get("rows", []))
        return (result, err), "identified" if waits else "resolved"
    if action == "pair":
        line_id = _int(form.get("inbound_line_id"))
        if line_id is None:
            return (None, Msg("Choose the line of the receipt from the ERP.")), None
        return do(request, me, "resolve_new_goods", step, new_goods_id=gid, inbound_line_id=line_id,
                  note=_text(form.get("note"), 500)), "paired"
    if action == "create":
        return do(request, me, "resolve_new_goods", step, new_goods_id=gid, sku=(form.get("sku") or "").strip(),
                  name=(form.get("name") or "").strip(), uom=_text(form.get("uom"), 10) or "ks",
                  category=_text(form.get("category"), 40), tag_tracked=form.get("tag_tracked") == "1",
                  erp_system_id=_int(form.get("erp")), note=_text(form.get("note"), 500)), "resolved"
    if action == "reject":
        return do(request, me, "reject_new_goods", step, new_goods_id=gid,
                  note=(form.get("note") or "").strip()[:500]), "rejected"
    return (None, Msg("Unknown step.")), None


@router.post("/new-goods")
async def new_goods_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, EXPIRED, form)
    (result, err), done = await run_in_threadpool(_act, request, me, form)
    if err:
        return await run_in_threadpool(_page, request, me, 409, err, form)
    return back("/web/new-goods", done)
