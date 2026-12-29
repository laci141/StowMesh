"""Devices on the web (review v19 #2 B3.4): the administrator sees every device (40 Zebras) with who works on it and
when it was last seen, registers a new one and shows its connection code as a QR for the scanner, gives an existing one
a new code (the old one stops) and disconnects a lost one (its tokens and its session end). A token does not go through
a command (a command keeps a fingerprint of its arguments) and is shown only once. Service accounts (kind integration)
are changed only from the server command line."""
import logging
import re

import segno
from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..admin import user_warehouses
from ..api import auth
from ..api.reads import LIMIT, TOP
from ..core import NOW, S
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, posted
from .reports import warehouses, zone_of

log = logging.getLogger("stowmesh.web")

KINDS = {"scanner": Msg("Scanner"), "printer": Msg("Printer"), "pc": Msg("Computer"), "scale": Msg("Scale"),
         "integration": Msg("Service account")}
CODE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
DONE = {"revoked": Msg("The device is disconnected — it signs in again only with a new connection code.")}
WEB_LOGIN = "d.kind = 'pc' AND d.code LIKE 'web-%%'"
# the newest connection code of a device: a form sent again (a reload of the page with the QR) names an older one
NEWEST_CODE = f"(SELECT COALESCE(MAX(t.id), 0) FROM {S}.api_token t WHERE t.device_id = d.id AND t.user_id IS NULL)"
FORBIDDEN = Msg("Devices are managed only by the role admin.")


def _server(request):
    """The address the scanners reach the server at, as the browser sees it (behind a proxy too); the form may change it."""
    h = request.headers
    proto = (h.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (h.get("x-forwarded-host") or h.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}{request.app.state.web.prefix}"


def _page(request, me, status=200, errors=None, form=None, issued=None):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT d.id, d.code, d.kind, d.last_seen, d.queue_steps, d.queue_since, d.app_version, (SELECT COUNT(*) FROM {S}.api_token t "
                     "WHERE t.device_id = d.id AND t.revoked_at IS NULL AND t.user_id IS NULL) AS tokens, "
                     f"{NEWEST_CODE} AS newest_code FROM {S}.device d WHERE NOT ({WEB_LOGIN}) "
                     "ORDER BY CASE WHEN d.kind = 'scanner' THEN 0 ELSE 1 END, d.kind, d.code")
        # every sign-in to the web is a device of its own (web-…): only those signed in now, apart from the scanners
        web = c.all(f"SELECT d.id, d.code, d.last_seen, s.started_at, u.display_name FROM {S}.device d "
                    f"JOIN {S}.work_session s ON s.device_id = d.id AND s.ended_at IS NULL JOIN {S}.app_user u ON u.id = s.user_id "
                    f"WHERE {WEB_LOGIN} AND EXISTS (SELECT 1 FROM {S}.api_token t WHERE t.session_id = s.id "
                    f"AND t.revoked_at IS NULL AND (t.expires_at IS NULL OR t.expires_at > {NOW[c.dialect]})) "
                    "ORDER BY u.display_name, s.started_at DESC")
        working = {}
        for s in c.all(f"SELECT s.device_id, s.started_at, u.display_name FROM {S}.work_session s "
                       f"JOIN {S}.app_user u ON u.id = s.user_id WHERE s.ended_at IS NULL ORDER BY s.started_at"):
            working[s.device_id] = s           # the newest open session of the device
        tz = zone_of(warehouses(c, me), None)
    return render(request, "devices.html", status, me=me, rows=rows, web=web, working=working, device_kinds=KINDS, tz=tz,
                  form=form or {"kind": "scanner", "server": _server(request)}, errors=errors or [],
                  issued=issued, done=DONE.get(request.query_params.get("done")))


def _admin(me):
    return "admin" in me.who.roles


@router.get("/devices")
def devices_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    if not _admin(me):
        return render(request, "message.html", 403, me=me, title=Msg("Devices"), errors=[FORBIDDEN], back="/web/")
    return _page(request, me)


def _device(c, code):
    return c.one(f"SELECT id, code, kind FROM {S}.device WHERE code = %(c)s", {"c": code})


def _issue(request, me, form, code, server):
    """A new connection code of [code] (the old ones stop): shown once, as a QR and as text."""
    auth.revoke_device(request.app.state.db, code)
    token = auth.issue_token(request.app.state.db, code)
    link = auth.connect_link(server, token)
    log.info("device connection code issued on the web: %s (administrator %s)", code, me.who.user_id)
    issued = {"code": code, "link": link,
              "qr": segno.make_qr(link, error="m").png_data_uri(scale=5, border=2)}
    page = _page(request, me, form={**form, "code": ""}, issued=issued)
    page.headers["Cache-Control"] = "no-store"     # the code connects a device: not kept by the browser
    return page


def _server_ok(server):
    return re.match(r"^https?://[^\s/]+(/\S*)?$", server or "") is not None


def _add(request, me, form):
    code, kind, server = (form.get("code") or "").strip(), form.get("kind") or "scanner", (form.get("server") or "").strip()
    with request.app.state.db.connect() as c:
        exists = _device(c, code) is not None
    err = (Msg("A device code has 1 to 40 letters, digits, dots, dashes or underscores") if not CODE.match(code) else
           Msg("Device {code} exists already — give it a new connection code in the list", code=code) if exists else
           Msg("Unknown kind of device") if kind not in KINDS or kind == "integration" else
           Msg("The server address starts with http:// or https://") if not _server_ok(server) else None)
    if err:
        return _page(request, me, 400, [err], form)
    auth.register_device(request.app.state.db, code, kind)
    return _issue(request, me, form, code, server)


def _elsewhere(c, me, device_id):
    """A device belongs to no warehouse: for an administrator of some warehouses it is that of the last person on it."""
    mine = me.who.warehouses
    if mine is None:
        return False
    last = c.scalar(f"SELECT {TOP[c.dialect]} user_id FROM {S}.work_session WHERE device_id = %(d)s "
                    f"ORDER BY id DESC {LIMIT[c.dialect]}", {"d": device_id, "limit": 1})
    theirs = [] if last is None else user_warehouses(c, last)
    return bool(theirs) and not set(theirs) & set(mine)


def _existing(request, me, form):
    code = (form.get("code") or "").strip()
    with request.app.state.db.connect() as c:
        d = _device(c, code)
        elsewhere = d is not None and _elsewhere(c, me, d.id)
    err = (Msg("Device {code} does not exist", code=code) if d is None else
           Msg("{code} is a service account — it is changed on the server", code=code) if d.kind == "integration" else
           Msg("The last person on {code} works in a warehouse you do not manage", code=code) if elsewhere else None)
    return code, err


def _reconnect(request, me, form):
    code, err = _existing(request, me, form)
    server = (form.get("server") or "").strip()
    if err is None and not _server_ok(server):
        err = Msg("The server address starts with http:// or https://")
    if err:
        return _page(request, me, 400, [err])
    with request.app.state.db.connect() as c:
        newest = c.scalar(f"SELECT {NEWEST_CODE} FROM {S}.device d WHERE d.code = %(c)s", {"c": code})
    if form.get("newest") != str(newest):         # the scanner may already work with the code shown before
        return _page(request, me, 409, [Msg("A connection code of {code} was issued meanwhile and stays valid. If no scanner "
                                            "scanned it, press New connection code once more.", code=code)])
    return _issue(request, me, {"kind": "scanner", "server": server}, code, server)


def _revoke(request, me, form):
    code, err = _existing(request, me, form)
    if err:
        return _page(request, me, 400, [err])
    n = auth.revoke_device(request.app.state.db, code)
    log.info("device disconnected on the web: %s, %s tokens (administrator %s)", code, n, me.who.user_id)
    return back("/web/devices", "revoked")


@router.post("/devices")
async def devices_action(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not _admin(me):
        return render(request, "message.html", 403, me=me, title=Msg("Devices"), errors=[FORBIDDEN], back="/web/")
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED])
    fn = {"reconnect": _reconnect, "revoke": _revoke}.get(form.get("action") or "", _add)
    return await run_in_threadpool(fn, request, me, form)
