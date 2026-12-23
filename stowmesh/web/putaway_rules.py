"""Putaway zones on the web (B1 variant 3): the putaway rules of a warehouse — which items (category, ABC class, volume,
weight) go to which zone — and the zones with their places. Every change goes through the domain commands
save_putaway_rule and delete_putaway_rule; the zone of a place is set with the locations."""
import uuid

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..core import S, setting
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, can, do, posted
from .reports import _int, warehouses

DONE = {"saved": Msg("The rule is saved."), "deleted": Msg("The rule is deleted.")}
FIELDS = ("seq", "category", "abc", "min_volume_l", "max_volume_l", "min_weight_kg", "max_weight_kg")


def _target(form):
    """(zone_code, space_code) from the form's target "zone:F" / "space:R1" (a rule goes to a zone or an area)."""
    kind, _, code = (form.get("target") or "").partition(":")
    return (code, None) if kind == "zone" else (None, code) if kind == "space" else (None, None)


def _page(request, me, status=200, errors=None, wh=None, form=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(q.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        rules, zones, spaces, new_item = [], [], [], None
        if wh is not None:
            p = {"w": wh}
            rules = c.all(f"""
SELECT r.*, z.code AS zone_code, z.name AS zone_name, a.code AS space_code, a.name AS space_name
  FROM {S}.putaway_zone_rule r LEFT JOIN {S}.zone z ON z.id = r.zone_id LEFT JOIN {S}.space a ON a.id = r.space_id
 WHERE r.warehouse_id = %(w)s ORDER BY r.seq""", p)
            spaces = c.all(f"SELECT code, name FROM {S}.space WHERE warehouse_id = %(w)s ORDER BY code", p)
            used = set(c.column(f"""
SELECT DISTINCT COALESCE(t.parent_id, t.id) FROM {S}.stock s JOIN {S}.location t ON t.id = s.location_id
 WHERE s.warehouse_id = %(w)s AND s.qty > 0""", p))
            count = {}
            for r in c.all(f"""
SELECT id, zone_id FROM {S}.location WHERE warehouse_id = %(w)s AND kind IN ('storage', 'pick') AND is_active = %(t)s""",
                           {"w": wh, "t": True}):
                n = count.setdefault(r.zone_id, [0, 0])
                n[0] += 1
                n[1] += r.id not in used
            zones = [dict(code=z.code, name=z.name, places=count.get(z.id, [0, 0])[0], empty=count.get(z.id, [0, 0])[1])
                     for z in c.all(f"SELECT id, code, name FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code", p)]
            new_item = setting(c, wh, "putaway_new_item")
    edit = next((r for r in rules if r.id == _int(q.get("edit"))), None)
    if form is None and edit is not None:
        form = {k: ("" if getattr(edit, k) is None else str(getattr(edit, k))) for k in FIELDS}
        form["is_active"], form["rule"] = ("1" if edit.is_active else ""), str(edit.id)
        form["target"] = f"zone:{edit.zone_code}" if edit.zone_code is not None else f"space:{edit.space_code}"
    if form is None:
        form = {"seq": str(max((r.seq for r in rules), default=0) + 10), "is_active": "1"}
    return render(request, "putaway_rules.html", status, me=me, whs=whs, wh=wh, rules=rules, zones=zones, spaces=spaces,
                  new_item=new_item, edit=edit, form=form, errors=errors or [], step=str(uuid.uuid4()),
                  can_rule=can(me, "save_putaway_rule"), done=DONE.get(q.get("done")))


@router.get("/putaway-rules")
def putaway_rules_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _save(request, me, form):
    wh = _int(form.get("warehouse"))
    rule_id = _int(form.get("rule"))
    if form.get("what") == "delete":
        _, err = do(request, me, "delete_putaway_rule", form.get("step"), rule_id=rule_id or 0)
        done = "deleted"
    else:
        vals = {k: (form.get(k) or "").strip() or None for k in FIELDS}
        zone_code, space_code = _target(form)
        _, err = do(request, me, "save_putaway_rule", form.get("step"), warehouse_id=wh, rule_id=rule_id,
                    is_active=form.get("is_active") == "1", zone_code=zone_code, space_code=space_code,
                    **{**vals, "seq": _int(vals["seq"]) or 0})
        done = "saved"
    if err is None:
        return RedirectResponse(f"/web/putaway-rules?warehouse={wh}&done={done}", status_code=303)
    return _page(request, me, 400, [err], wh, {k: form.get(k) or "" for k in (*FIELDS, "is_active", "rule", "target")})


@router.post("/putaway-rules")
async def putaway_rules_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_save, request, me, form)
