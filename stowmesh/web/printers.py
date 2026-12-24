"""Z88 on the web: label printers of a warehouse, parcel labels at release, the warehouse's own label templates (JSON of
blocks) with a PDF preview, and the last print jobs with a reprint and a PDF of a parcel job.

Every change goes through the domain commands (upsert_printer, set_setting, set_label_template, reprint_job); the
preview of a template from the editor is a read — nothing is saved until the office presses Save.
"""
import json
import uuid
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import printing as PR
from ..api.reads import LIMIT, TOP
from ..core import S, DomainError, setting
from ..i18n import Msg
from ..label_layout import KINDS
from . import csrf_ok, current_user, render, router, say, to_login
from .master import SHEETS
from .orders import EXPIRED, can, do, posted
from .reports import _int, own, warehouses, zone_of

JOBS = 50
NEW = "new"                                   # ?tpl=new: the editor of a new template of the warehouse
KIND_TEXT = {"parcel": Msg("Parcel"), "item": Msg("Item"), "location": Msg("Location"), "tag": Msg("Tag")}
JOB_STATUS = {"queued": Msg("waiting"), "sending": Msg("sending"), "sent": Msg("printed"), "failed": Msg("failed")}
DONE = {"printer": Msg("The printer is saved."), "settings": Msg("Saved."), "template": Msg("The template is saved."),
        "builtin": Msg("The warehouse prints with the built-in template again."),
        "deleted": Msg("The template is deleted."),
        "reprint": Msg("The job is sent to the printer again.")}


def _wh(c, me, raw):
    whs = warehouses(c, me)
    ids = [w.id for w in whs]
    wh = raw if raw in ids else None
    return whs, (wh if wh is not None else next(iter(ids), None))


def _page(request, me, status=200, errors=None, wh=None, code=None, body=None, new_code=""):
    q = request.query_params
    code = (code or q.get("tpl") or "parcel").strip().lower()
    with request.app.state.db.connect() as c:
        whs, wh = _wh(c, me, wh if wh is not None else _int(q.get("warehouse")))
        printers, jobs, own, settings, templates = [], [], False, {}, []
        if wh is not None:
            p = {"w": wh, "limit": JOBS}
            printers = c.all(f"SELECT * FROM {S}.printer WHERE warehouse_id = %(w)s ORDER BY code", p)
            jobs = c.all(f"""
SELECT {TOP[c.dialect]} j.id, j.kind, j.template_code, j.label_count, j.status, j.error, j.tries, j.created_at, j.sent_at,
       p.code AS printer, o.erp_doc_no AS doc_no, o.id AS order_id
  FROM {S}.print_job j LEFT JOIN {S}.printer p ON p.id = j.printer_id
  LEFT JOIN {S}.outbound_order o ON o.id = j.outbound_order_id
 WHERE j.warehouse_id = %(w)s ORDER BY j.id DESC {LIMIT[c.dialect]}""", p)
            mine = PR.own_templates(c, wh)
            templates = [(k, KIND_TEXT[k]) for k in KINDS] + \
                [(k, f"{t.get('name') or k} ({k})") for k, t in mine.items() if k not in KINDS]
            if code != NEW and code not in KINDS and code not in mine:
                code = "parcel"
            if code == NEW:
                templ = {**PR.builtin_template("parcel"), "name": "", "match": {"order.carrier": "DPD"}}
            else:
                templ, own = mine.get(code) or PR.builtin_template(code), code in mine
            if body is None:
                body = json.dumps(templ, ensure_ascii=False, indent=1)
            settings = {n: setting(c, wh, n) for n in ("label_printer", "release_labels", "sscc_prefix", "label_sheet")}
        tz = zone_of(whs, wh)
    edit = next((p for p in printers if p.code == (q.get("edit") or "").upper()), None)
    return render(request, "printers.html", status, me=me, whs=whs, wh=wh, printers=printers, jobs=jobs, tz=tz,
                  code=code, new=code == NEW, new_code=new_code, templates=templates, kinds=KIND_TEXT, own=own,
                  body=body or "", settings=settings, edit=edit, sheets=SHEETS,
                  job_status=JOB_STATUS, errors=errors or [], step=str(uuid.uuid4()),
                  can_printer=can(me, "upsert_printer"), can_setting=can(me, "set_setting"),
                  can_template=can(me, "set_label_template"), can_reprint=can(me, "reprint_job"),
                  done=DONE.get(q.get("done")))


@router.get("/printers")
def printers_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _save(request, me, form):
    wh, what, step = _int(form.get("warehouse")), form.get("what"), form.get("step")
    tpl = (form.get("tpl") or "parcel").strip().lower()
    code = (form.get("code") or "").strip().lower()
    if what == "printer":
        _, err = do(request, me, "upsert_printer", step, warehouse_id=wh, code=form.get("code") or "",
                    name=form.get("name") or "", address=form.get("address") or "",
                    dpi=_int(form.get("dpi")) or 0, is_active=form.get("is_active") == "1")
    elif what == "settings":
        err = None
        for name in ("label_printer", "release_labels", "sscc_prefix"):     # each its own step (one form, three values)
            _, err = do(request, me, "set_setting", _sub_step(step, name), warehouse_id=wh, name=name,
                        value=(form.get(name) or "").strip())
            if err:
                break
    elif what == "sheet":
        _, err = do(request, me, "set_setting", step, warehouse_id=wh, name="label_sheet",
                    value=form.get("label_sheet") or "")
        what = "settings"
    elif what in ("template", "builtin"):
        if what == "template" and tpl == NEW and code in KINDS:      # a new one must not replace a kind's template
            err = Msg("Template code {code} is the built-in template of kind {code}", code=code)
        else:
            _, err = do(request, me, "set_label_template", step, warehouse_id=wh, code=code or tpl,
                        body=form.get("body") if what == "template" else None)
            if err is None and what == "template":
                tpl = code or tpl
            elif err is None and tpl not in KINDS:
                what, tpl = "deleted", "parcel"
    elif what == "reprint":
        _, err = do(request, me, "reprint_job", step, job_id=_int(form.get("job")) or 0,
                    printer_code=form.get("printer") or None)
    else:
        err = Msg("The form is not valid, load the page again.")
    if err is None:
        return RedirectResponse(f"/web/printers?warehouse={wh}&tpl={quote(tpl)}&done={what}", status_code=303)
    return _page(request, me, 400, [err], wh, tpl, form.get("body") if what == "template" else None, code)


def _sub_step(step, name):
    """One step id per value of a form with more values (a resent form repeats each of them, not just the first)."""
    try:
        return str(uuid.uuid5(uuid.UUID(step), name))
    except (TypeError, ValueError):
        return step


@router.post("/printers")
async def printers_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")),
                                       form.get("tpl"), form.get("body"), form.get("code") or "")
    return await run_in_threadpool(_save, request, me, form)


def _preview(request, me, form):
    """(PDF, None) or (None, error) — the template from the editor with sample data, nothing saved."""
    try:
        kind = json.loads(form.get("body") or "").get("kind")
    except (ValueError, AttributeError):
        kind = None
    kind = kind if kind in KINDS else "parcel"          # a wrong one: the check of the template says why
    try:
        with request.app.state.db.connect() as c:
            _, wh = _wh(c, me, _int(form.get("warehouse")))
            return PR.preview_pdf(c, wh, kind, templ=form.get("body") or ""), None
    except DomainError as e:
        return None, say(e)


@router.post("/printers/preview")
async def printers_preview(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    tpl, code = form.get("tpl"), form.get("code") or ""
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")), tpl,
                                       form.get("body"), code)
    pdf, err = await run_in_threadpool(_preview, request, me, form)
    if err is not None:
        return await run_in_threadpool(_page, request, me, 400, [err], _int(form.get("warehouse")), tpl,
                                       form.get("body"), code)
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="stitok-nahlad.pdf"', "Cache-Control": "no-store"})


def _job_pdf(request, me, job_id):
    try:
        with request.app.state.db.connect() as c:
            if not own(me, c.scalar(f"SELECT warehouse_id FROM {S}.print_job WHERE id = %(j)s", {"j": job_id})):
                job_id = 0                          # B3.4: a job of another warehouse does not exist for the person
            return PR.job_preview_pdf(c, job_id), None
    except DomainError as e:
        return None, e


@router.get("/printers/jobs/{job_id}/pdf")
async def printers_job_pdf(request: Request, job_id: int):
    me = await run_in_threadpool(current_user, request)
    if me is None:
        return to_login(request)
    pdf, err = await run_in_threadpool(_job_pdf, request, me, job_id)
    if err is not None:
        return await run_in_threadpool(_page, request, me, 404, [say(err)])
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="stitky-uloha-{job_id}.pdf"', "Cache-Control": "no-store"})
