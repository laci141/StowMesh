"""Picking setup on the web (review v19 #2 B3.8): the picking rules of a warehouse (the valid set, a new set with a reason,
older sets), wave templates with the departure plans of carriers, and where each picker takes runs (work scope).
Every change goes through the domain commands set_pick_rules, upsert_wave_template, set_carrier_departures and
set_work_scope; the rules are checked by the same pickrules.normalize first, so the page lists every error at once."""
import json
import uuid

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from .. import pickrules
from ..core import S, DomainError, in_list
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, can, do, posted
from .reports import _int, warehouses

DONE = {"rules": Msg("The rules are saved — new runs follow them, runs that exist finish by theirs."),
        "template": Msg("The wave template is saved."), "departures": Msg("The departures of the carrier are saved."),
        "scope": Msg("The scope of the picker is saved.")}
MODES = {"manual": Msg("by hand"), "scheduled": Msg("at times"), "count": Msg("at a number of orders or a wait"),
         "continuous": Msg("continuously (a run at Next work)"), "carrier": Msg("by the departure of a carrier")}
TEMPLATE_FIELDS = ("code", "name", "release_mode", "times", "days", "min_orders", "max_wait_min", "lead_min",
                   "carrier_code")
HISTORY_MAX = 20


def _wh(request, c, me, wh):
    whs = warehouses(c, me)
    ids = [w.id for w in whs]
    wh = wh if wh in ids else _int(request.query_params.get("warehouse"))
    return whs, (wh if wh in ids else next(iter(ids), None))


def _short(d):
    """A condition or parameters as one line: key=value, a list joined by commas."""
    def v(x):
        if isinstance(x, list):
            return ", ".join(str(i) for i in x)
        if isinstance(x, dict):
            return "; ".join(f"{k}={v(i)}" for k, i in x.items())
        return str(x)
    return " · ".join(f"{k}={v(x)}" for k, x in d.items())


def _as_input(rows):
    """The valid rules in the form set_pick_rules takes (name, when, pick and the parameters)."""
    return json.dumps([{"name": r["name"], **({"when": r["conditions"]} if r["conditions"] else {}),
                        "pick": r["method"], **r["params"]} for r in rows], ensure_ascii=False, indent=2)


# ------------------------------------------------------------------ picking rules

def _rules_page(request, me, status=200, errors=None, wh=None, form=None):
    with request.app.state.db.connect() as c:
        whs, wh = _wh(request, c, me, wh)
        rules, history = [], []
        if wh is not None:
            rules = pickrules.active(c, wh)
            history = c.all(f"""
SELECT r.rule_set, MIN(r.valid_from) AS valid_from, MAX(r.valid_to) AS valid_to, MAX(r.reason) AS reason,
       COUNT(*) AS rules, MAX(u.display_name) AS created_name
  FROM {S}.pick_rule r LEFT JOIN {S}.app_user u ON u.id = r.created_by
 WHERE r.warehouse_id = %(w)s GROUP BY r.rule_set ORDER BY r.rule_set DESC""", {"w": wh})[:HISTORY_MAX]
    form = form or {"rules": _as_input(rules), "reason": ""}
    return render(request, "pick_rules.html", status, me=me, whs=whs, wh=wh, rules=rules, history=history, form=form,
                  short=_short, conditions=sorted(pickrules.CONDITIONS), params=sorted(pickrules.PARAMS),
                  methods=pickrules.METHODS, errors=errors or [], step=str(uuid.uuid4()),
                  can_rules=can(me, "set_pick_rules"), done=DONE.get(request.query_params.get("done")))


@router.get("/pick-rules")
def pick_rules_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _rules_page(request, me)


def _rules_save(request, me, form):
    wh = _int(form.get("warehouse"))
    keep = {"rules": form.get("rules") or "", "reason": form.get("reason") or ""}
    try:
        rules = json.loads(keep["rules"] or "[]")
    except ValueError as e:
        return _rules_page(request, me, 400, [Msg("The rules are not valid JSON: {e}", e=str(e))], wh, keep)
    if wh is not None and can(me, "set_pick_rules") and wh in {w.id for w in _mine(request, me)}:
        with request.app.state.db.connect() as c:            # every error at once, not only the first one
            try:
                pickrules.normalize(c, wh, rules)
            except DomainError as e:
                return _rules_page(request, me, 400, list((e.data or {}).get("errors") or [e.msg]), wh, keep)
    _, err = do(request, me, "set_pick_rules", form.get("step"), warehouse_id=wh, rules=rules,
                reason=keep["reason"])
    if err:
        return _rules_page(request, me, 409, [err], wh, keep)
    return RedirectResponse(f"/web/pick-rules?warehouse={wh}&done=rules", status_code=303)


def _mine(request, me):
    with request.app.state.db.connect() as c:
        return warehouses(c, me)


@router.post("/pick-rules")
async def pick_rules_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_rules_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_rules_save, request, me, form)


# ------------------------------------------------------------------ wave templates and departures

def _templates_page(request, me, status=200, errors=None, wh=None, form=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs, wh = _wh(request, c, me, wh)
        templates, departures = [], []
        if wh is not None:
            templates = c.all(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s ORDER BY code", {"w": wh})
            departures = c.all(f"SELECT carrier_code, days, depart_time, lead_min FROM {S}.carrier_departure "
                               "WHERE warehouse_id = %(w)s ORDER BY carrier_code, depart_time", {"w": wh})
    edit = next((t for t in templates if t.code == q.get("edit")), None)
    if form is None and edit is not None:
        form = {k: "" if getattr(edit, k) is None else str(getattr(edit, k)) for k in TEMPLATE_FIELDS}
        form["is_active"] = "1" if edit.is_active else ""
    carriers = {}
    for d in departures:
        carriers.setdefault(d.carrier_code, []).append(d)
    return render(request, "wave_templates.html", status, me=me, whs=whs, wh=wh, templates=templates,
                  carriers=carriers, modes=MODES, edit=edit, form=form or {"release_mode": "manual", "is_active": "1"},
                  errors=errors or [], step=str(uuid.uuid4()), can_template=can(me, "upsert_wave_template"),
                  can_departures=can(me, "set_carrier_departures"), done=DONE.get(q.get("done")))


@router.get("/wave-templates")
def wave_templates_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _templates_page(request, me)


def _templates_save(request, me, form):
    wh = _int(form.get("warehouse"))
    text = {k: (form.get(k) or "").strip() for k in (*TEMPLATE_FIELDS, "departure_times", "departure_days",
                                                       "departure_lead", "departure_carrier")}
    if form.get("what") == "departures":
        _, err = do(request, me, "set_carrier_departures", form.get("step"), warehouse_id=wh,
                    carrier_code=text["departure_carrier"], times=text["departure_times"],
                    days=text["departure_days"] or None, lead_min=_int(text["departure_lead"]) or 0)
        done = "departures"
    else:
        num = {k: _int(text[k]) for k in ("min_orders", "max_wait_min", "lead_min")}
        bad = [k for k, v in num.items() if text[k] and (v is None or v < (0 if k == "lead_min" else 1))]
        if bad:
            return _templates_page(request, me, 400, [Msg("A whole number is expected: {fields}", fields=", ".join(bad))],
                                   wh, {**text, "is_active": form.get("is_active") or ""})
        _, err = do(request, me, "upsert_wave_template", form.get("step"), warehouse_id=wh, code=text["code"],
                    name=text["name"] or text["code"], release_mode=text["release_mode"], times=text["times"] or None,
                    days=text["days"] or None, carrier_code=text["carrier_code"] or None,
                    is_active=form.get("is_active") == "1", **num)
        done = "template"
    if err:
        return _templates_page(request, me, 409, [err], wh, {**text, "is_active": form.get("is_active") or ""})
    return RedirectResponse(f"/web/wave-templates?warehouse={wh}&done={done}", status_code=303)


@router.post("/wave-templates")
async def wave_templates_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_templates_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_templates_save, request, me, form)


# ------------------------------------------------------------------ work scope of pickers

def _scope_page(request, me, status=200, errors=None, wh=None):
    with request.app.state.db.connect() as c:
        whs, wh = _wh(request, c, me, wh)
        pickers, zones, spaces, scope = [], [], [], {}
        if wh is not None:
            p = {"w": wh, "t": True}
            pickers = c.all(f"""
SELECT u.id, u.login, u.display_name FROM {S}.app_user u
 WHERE u.is_active = %(t)s AND EXISTS (SELECT 1 FROM {S}.user_role r WHERE r.user_id = u.id AND r.role = 'picker')
   AND (NOT EXISTS (SELECT 1 FROM {S}.user_warehouse x WHERE x.user_id = u.id)
        OR EXISTS (SELECT 1 FROM {S}.user_warehouse x WHERE x.user_id = u.id AND x.warehouse_id = %(w)s))
 ORDER BY u.display_name, u.login""", p)
            zones = c.all(f"SELECT id, code, name FROM {S}.zone WHERE warehouse_id = %(w)s ORDER BY code", p)
            spaces = c.all(f"SELECT id, code, name FROM {S}.space WHERE warehouse_id = %(w)s ORDER BY code", p)
            if pickers:
                q = {"w": wh}
                for r in c.all(f"SELECT user_id, zone_id, space_id FROM {S}.work_scope WHERE warehouse_id = %(w)s "
                               f"AND user_id IN ({in_list('u', [u.id for u in pickers], q)})", q):
                    s = scope.setdefault(r.user_id, {"zones": set(), "spaces": set()})
                    if r.zone_id is not None:
                        s["zones"].add(r.zone_id)
                    if r.space_id is not None:
                        s["spaces"].add(r.space_id)
    return render(request, "work_scope.html", status, me=me, whs=whs, wh=wh, pickers=pickers, zones=zones,
                  spaces=spaces, scope=scope, errors=errors or [], step=str(uuid.uuid4()),
                  can_scope=can(me, "set_work_scope"), done=DONE.get(request.query_params.get("done")))


@router.get("/work-scope")
def work_scope_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _scope_page(request, me)


@router.post("/work-scope")
async def work_scope_submit(request: Request):
    me, form = await posted(request, multi=("zone", "space"))
    if me is None:
        return to_login(request)
    wh = _int(form.get("warehouse"))
    if not csrf_ok(request, form):
        return await run_in_threadpool(_scope_page, request, me, 400, [EXPIRED], wh)

    def save():
        _, err = do(request, me, "set_work_scope", form.get("step"), warehouse_id=wh, user_id=_int(form.get("user")) or 0,
                    zone_codes=list(form.get("zone") or []), space_codes=list(form.get("space") or []))
        if err:
            return _scope_page(request, me, 409, [err], wh)
        return RedirectResponse(f"/web/work-scope?warehouse={wh}&done=scope#picker-{_int(form.get('user'))}", 303)
    return await run_in_threadpool(save)
