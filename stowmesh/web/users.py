"""Users on the web (review v19 #287, Z80): the administrator (role admin) sees the users with their roles, creates and
changes one (save_user — name, roles, warehouses, may work) and gives a new PIN. A PIN does not go through a command (a command keeps
a fingerprint of its arguments; a PIN only as a PBKDF2 hash) and logs the user out of all devices. Service accounts
(role integration) are changed only from the server command line."""
import logging
import uuid
from urllib.parse import quote

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..admin import ASSIGNABLE, check_manages, manages
from ..api import auth
from ..core import S, DomainError
from .reports import warehouses
from ..i18n import Msg
from . import csrf_ok, current_user, render, router, to_login
from .orders import EXPIRED, back, do, posted, say

log = logging.getLogger("stowmesh.web")

ROLE = {"picker": Msg("Picker"), "receiver": Msg("Receiving"), "counter": Msg("Counting"), "packer": Msg("Packing"),
        "supervisor": Msg("Supervisor"), "office": Msg("Office"), "lender": Msg("Loans"),
        "locations": Msg("Locations"), "admin": Msg("Administrator")}
DONE = {"saved": Msg("The user is saved."), "pin": Msg("The PIN is set — the user is signed out of all devices."),
        "badge_off": Msg("The card is cancelled — it no longer signs anybody in.")}
FORBIDDEN = Msg("Users are managed only by the role admin.")


def _admin(me):
    return "admin" in me.who.roles


def _page(request, me, status=200, errors=None, form=None, edit=None, badge=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT id, login, display_name, is_active, "
                     "CASE WHEN pin_hash IS NULL THEN 0 ELSE 1 END AS has_pin, "
                     f"CASE WHEN badge IS NULL THEN 0 ELSE 1 END AS has_badge FROM {S}.app_user "
                     "WHERE login <> 'scheduler' ORDER BY display_name, id")
        roles = {}
        for r in c.all(f"SELECT user_id, role FROM {S}.user_role ORDER BY role"):
            roles.setdefault(r.user_id, []).append(r.role)
        whs = warehouses(c, me)
        mine = {}                                           # B3.4: no row = every warehouse
        for r in c.all(f"SELECT user_id, warehouse_id FROM {S}.user_warehouse ORDER BY warehouse_id"):
            mine.setdefault(r.user_id, []).append(r.warehouse_id)
    edit = edit or (q.get("edit") if form is None else form.get("login"))
    own = mine.get(me.who.user_id, [])
    managed = {r.id for r in rows if manages(own, mine.get(r.id, []))}
    current = next((r for r in rows if r.login == edit and r.id in managed), None)
    if form is None:
        form = {"login": current.login, "name": current.display_name, "roles": roles.get(current.id, []),
                "warehouses": [str(w) for w in mine.get(current.id, [])],
                "active": "1" if current.is_active else ""} if current else {"active": "1", "roles": [], "warehouses": []}
    codes = {w.id: w.code for w in whs}
    return render(request, "users.html", status, me=me, rows=rows, roles=roles, role_names=ROLE, whs=whs,
                  user_whs={u: [codes.get(w, w) for w in ws] for u, ws in mine.items()},
                  managed=managed, limited=bool(own), assignable=ASSIGNABLE, form=form, editing=current is not None, errors=errors or [],
                  step=str(uuid.uuid4()), pin_min=auth.PIN_MIN_LEN, done=DONE.get(q.get("done")), badge=badge)


@router.get("/users")
def users_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    if not _admin(me):
        return render(request, "message.html", 403, me=me, title=Msg("Users"), errors=[FORBIDDEN], back="/web/")
    return _page(request, me)


def _save(request, me, form):
    roles, whs = form.get("roles") or [], form.get("warehouses") or []
    # the checkboxes are shown only with more than one warehouse; nothing ticked = every warehouse
    ids = [int(w) for w in whs if str(w).isdigit()] if form.get("warehouses_shown") else None
    _, err = do(request, me, "save_user", form.get("step"), login=(form.get("login") or "").strip(),
                name=form.get("name") or "", roles=[r for r in roles if r], is_active=bool(form.get("active")),
                warehouse_ids=ids)
    if err:
        return _page(request, me, 409, [err], {**form, "roles": roles, "warehouses": whs})
    return back(f"/web/users?edit={quote((form.get('login') or '').strip())}", "saved")


def _foreign(c, me, u):
    """Why the signed-in administrator may not change this person (one of another warehouse), or None."""
    try:
        if u is not None:
            check_manages(c, me.who.user_id, u.id)
    except DomainError as e:
        return say(e)


def _pin(request, me, form):
    login, pin = (form.get("login") or "").strip(), (form.get("pin") or "").strip()
    with request.app.state.db.connect() as c:
        u = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
        foreign = _foreign(c, me, u)
        service = u is not None and c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s "
                                             "AND role = 'integration'", {"u": u.id})
    err = (Msg("User {login} does not exist", login=login) if u is None else
           Msg("{login} is a service account — it has no PIN", login=login) if service else foreign if foreign else
           Msg("A PIN has {n} to 32 digits", n=auth.PIN_MIN_LEN)
           if not (pin.isdigit() and auth.PIN_MIN_LEN <= len(pin) <= 32) else None)
    if err:
        return _page(request, me, 400, [err], edit=login)
    auth.set_pin(request.app.state.db, login, pin)
    log.info("PIN set on the web: %s (administrator %s)", login, me.who.user_id)
    return back(f"/web/users?edit={quote(login)}", "pin")


def _badge(request, me, form):
    """A personal card (review v19 #2 B3.4): a scanned or typed code, or a new random one to print; a new card replaces
    the old one (a lost card stops). The code is shown on the page, not in the address."""
    login, code, off = (form.get("login") or "").strip(), (form.get("badge") or "").strip(), form.get("action") == "badge_off"
    with request.app.state.db.connect() as c:
        u = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
        foreign = _foreign(c, me, u)
        service = u is not None and c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s "
                                             "AND role = 'integration'", {"u": u.id})
    err = (Msg("User {login} does not exist", login=login) if u is None else
           Msg("{login} is a service account — it has no card", login=login) if service else foreign)
    if err:
        return _page(request, me, 400, [err], edit=login)
    try:
        badge = auth.set_badge(request.app.state.db, login, "" if off else (code or None))
    except ValueError as e:
        msg = str(e)
        return _page(request, me, 409, [Msg("Another user already has this card") if "Another" in msg else
                                        Msg("A card code can have at most 64 characters")], edit=login)
    log.info("card %s on the web: %s (administrator %s)", "cancelled" if off else "set", login, me.who.user_id)
    if off:
        return back(f"/web/users?edit={quote(login)}", "badge_off")
    return _page(request, me, edit=login, badge=badge)


@router.post("/users")
async def users_action(request: Request):
    me, form = await posted(request, multi=("roles", "warehouses"))
    if me is None:
        return to_login(request)
    if not _admin(me):
        return render(request, "message.html", 403, me=me, title=Msg("Users"), errors=[FORBIDDEN], back="/web/")
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED])
    fn = {"pin": _pin, "badge": _badge, "badge_off": _badge}.get(form.get("action") or "", _save)
    return await run_in_threadpool(fn, request, me, form)
