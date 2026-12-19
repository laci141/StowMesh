"""Web for the office (/web/): overviews and work with the warehouse in a browser.

Sign-in with login and PIN — the same accounts and the same PIN guessing limit as the scanner app (counter per login
and per IP address instead of per device). Every sign-in creates its own device of kind 'pc' (web-…) with a
session and a token like on a scanner; the cookie sm_web carries the session token (HttpOnly, SameSite=Lax). Only
the roles office, supervisor and admin may enter. Forms are protected by a double CSRF cookie (sm_csrf + hidden field).
Optional single sign-on from another system: sso.py and docs/web-sso.md.
"""
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool

from ..core import S, insert
from ..i18n import tr
from ..api import auth as A
from .icons import icon
from .prefix import WebPrefix, clean_prefix

log = logging.getLogger("stowmesh.web")

HERE = Path(__file__).parent
WEB_ROLES = frozenset({"office", "supervisor", "admin"})
SESSION_COOKIE, CSRF_COOKIE = "sm_web", "sm_csrf"
MAX_FORM = 64 * 1024
WEB_LANG = "sk"     # the templates are in Slovak; messages of the domain are shown in the same language


def say(text):
    """A message of the domain (Msg, DomainError, ApiError, ValueError(Msg)) in the language of the web."""
    if isinstance(text, Exception):
        text = getattr(text, "msg", None) or (text.args[0] if text.args else str(text))
    return tr(text, WEB_LANG)

env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]),
                  trim_blocks=True, lstrip_blocks=True)
env.globals.update(icon=icon, app_name="Stowmesh")

NAV = [   # (sekcia, [(cesta, text, ikona)])
    ("Prehľad", [("/web/", "Domov", "home"), ("/web/search", "Hľadať", "search")]),
    ("Sklad", [("/web/stock", "Stav skladu", "bar-chart"), ("/web/to-order", "Treba doobjednať", "alert-triangle"),
               ("/web/movements", "Pohyby", "clock"), ("/web/issues", "Výdaje", "file-text"),
               ("/web/tag-returns", "Naskladnené späť", "rotate-ccw"), ("/web/new-goods", "Nový tovar", "folder")]),
    ("Vychystávanie", [("/web/picking", "Tabuľa", "bar-chart"), ("/web/orders", "Výdajky", "inbox"),
                       ("/web/waves", "Vlny", "truck"), ("/web/pick-areas", "Celky", "map-pin")]),
    ("Kmeň", [("/web/items", "Artikle", "package"), ("/web/locations", "Lokácie", "map-pin"),
              ("/web/labels", "Štítky", "tag"), ("/web/short-reasons", "Dôvody manka", "alert-triangle")]),
]


@dataclass(frozen=True)
class WebConfig:
    cookie_secure: bool = True
    sso_secret: str | None = None
    sso_issuer: str | None = None
    sso_button: str | None = None
    sso_login_url: str | None = None
    prefix: str = ""        # podcesta reverznej proxy (STOWMESH_WEB_PREFIX, prefix.py)


def config_from_env(cookie_secure=None):
    secure = cookie_secure if cookie_secure is not None else os.environ.get("STOWMESH_WEB_COOKIE_SECURE", "1") != "0"
    get = lambda k: (os.environ.get(k) or "").strip() or None   # noqa: E731
    return WebConfig(cookie_secure=secure, sso_secret=get("STOWMESH_SSO_SECRET"), sso_issuer=get("STOWMESH_SSO_ISSUER"),
                     sso_button=get("STOWMESH_SSO_BUTTON"), sso_login_url=get("STOWMESH_SSO_LOGIN_URL"),
                     prefix=clean_prefix(get("STOWMESH_WEB_PREFIX")))


@dataclass(frozen=True)
class WebUser:
    who: A.Principal
    login: str
    name: str


# ------------------------------------------------------------------ helpers

def client_ip(request):
    """IP of the browser; behind a reverse proxy on the same machine the last address of X-Forwarded-For."""
    host = request.client.host if request.client else "-"
    if host in ("127.0.0.1", "::1"):
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            host = fwd.split(",")[-1].strip()
    return host[:64]


def safe_next(value, prefix=""):
    """Where to go after sign-in: only a path inside the web (nothing foreign), without the proxy prefix."""
    if value and prefix and value.startswith(prefix + "/web/"):
        value = value[len(prefix):]
    if value and value.startswith("/web/") and "//" not in value and "\\" not in value:
        return value
    return "/web/"


async def read_form(request, multi=()):
    """Form field -> first value; fields in multi -> list of all values (checkboxes)."""
    body = await request.body()
    if len(body) > MAX_FORM:
        return {}
    form = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {k: (v if k in multi else v[0]) for k, v in form.items()}


def csrf_ok(request, form):
    cookie, sent = request.cookies.get(CSRF_COOKIE), form.get("csrf")
    return bool(cookie and sent) and hmac.compare_digest(cookie, sent)


def render(request, template, status=200, **ctx):
    csrf = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(24)
    path = request.url.path
    nav = [(label, [dict(href=h, label=t, icon=i, active=(path == h)) for h, t, i in items]) for label, items in NAV]
    html = env.get_template(template).render(request=request, csrf=csrf, nav=nav, **ctx)
    resp = HTMLResponse(html, status_code=status)
    if CSRF_COOKIE not in request.cookies:
        resp.set_cookie(CSRF_COOKIE, csrf, httponly=True, samesite="strict", path="/web",
                        secure=request.app.state.web.cookie_secure)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


def current_user(request):
    """The signed-in person of the web, else None (no cookie, expired session, missing role)."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    st = request.app.state
    who = A.authenticate(st.db, token, st.idle_minutes, st.session_hours)
    if who is None or who.session_id is None or not (who.roles & WEB_ROLES):
        return None
    request.state.who, request.state.token_prefix = who, token[:8]
    with st.db.connect() as c:
        u = c.one(f"SELECT login, display_name FROM {S}.app_user WHERE id = %(u)s", {"u": who.user_id})
    return WebUser(who, u.login, u.display_name)


def to_login(request):
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/web/login?next={quote(nxt)}", status_code=303)


def open_web_session(request, user_id, login_name, via, source=None, extra=None):
    """Creates the browser device and a session; writes web_login. Returns the session token."""
    st = request.app.state
    with st.db.begin() as c:
        dev = insert(c, "device", dict(code=f"web-{secrets.token_hex(8)}", kind="pc"))
        token, sid = A.open_session(c, user_id=user_id, login_name=login_name, device_id=dev,
                                    hours=st.session_hours, idle=st.idle_minutes, source=source)
        payload = {"via": via, "ip": client_ip(request), "app": A._app_agent(request)} | (extra or {})
        insert(c, "event_log", dict(event_type="web_login", user_id=user_id, device_id=dev, session_id=sid,
                                    payload=json.dumps(payload, ensure_ascii=False)), returning=False)
    log.info("web prihlásenie (%s): login=%r ip=%s", via, login_name, payload["ip"])
    return token


def refuse(request, user_id, reason, extra=None):
    payload = {"reason": reason, "ip": client_ip(request)} | (extra or {})
    with request.app.state.db.begin() as c:
        insert(c, "event_log", dict(event_type="web_login_refused", user_id=user_id,
                                    payload=json.dumps(payload, ensure_ascii=False)), returning=False)
    log.warning("web prihlásenie zamietnuté: %s", payload)


def logged_in(request, token, nxt):
    resp = RedirectResponse(safe_next(nxt), status_code=303)
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", path="/web",
                    secure=request.app.state.web.cookie_secure)
    return resp


# ------------------------------------------------------------------ PIN sign-in

def _pin_login(request, login_name, pin):
    """(token, None) alebo (None, text chyby)."""
    db = request.app.state.db
    source = f"ip:{client_ip(request)}"
    locked = A._take_attempt(db, login_name, None, source=source)
    if locked is not None:
        log.warning("web prihlásenie zablokované (%s): login=%r %s", locked, login_name, source)
        return None, f"Priveľa chybných PIN — skúste o {A.PIN_LOCK_MINUTES} minút."
    with db.connect() as c:
        u = c.one(f"SELECT id, login, pin_hash, is_active FROM {S}.app_user WHERE login = %(l)s", {"l": login_name})
    ok = A.verify_pin(pin, u.pin_hash if u is not None else None)
    if u is None or not u.is_active or not ok:
        log.warning("web prihlásenie zamietnuté: login=%r %s", login_name, source)
        return None, "Nesprávne meno alebo PIN."
    with db.connect() as c:
        roles = set(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": u.id}))
    if not roles & WEB_ROLES:
        with db.begin() as c:                        # the PIN was right: it does not count against the guessing limit
            A.forgive_attempt(c, u.login, source)
        refuse(request, u.id, "no_role", {"via": "pin"})
        return None, "Do webu skladu má prístup iba kancelária a vedúci skladu."
    return open_web_session(request, u.id, u.login, "pin", source=source), None


router = APIRouter(prefix="/web", include_in_schema=False)


@router.get("/login")
def login_page(request: Request, next: str = "/web/"):
    if current_user(request) is not None:
        return RedirectResponse(safe_next(next), status_code=303)
    return render(request, "login.html", next=safe_next(next), sso=request.app.state.web)


@router.post("/login")
async def login_submit(request: Request):
    form = await read_form(request)
    nxt = safe_next(form.get("next"), request.app.state.web.prefix)
    if not csrf_ok(request, form):
        return render(request, "login.html", 400, next=nxt, sso=request.app.state.web,
                      error="Formulár vypršal, skúste to znova.")
    login_name, pin = form.get("login", "").strip(), form.get("pin", "")
    if not (1 <= len(login_name) <= 64 and 1 <= len(pin) <= 32):
        return render(request, "login.html", 400, next=nxt, sso=request.app.state.web, login=login_name,
                      error="Zadajte meno aj PIN.")
    token, error = await run_in_threadpool(_pin_login, request, login_name, pin)
    if error:
        return render(request, "login.html", 401, next=nxt, sso=request.app.state.web, login=login_name, error=error)
    return logged_in(request, token, nxt)


@router.post("/logout")
async def logout(request: Request):
    form = await read_form(request)
    me = await run_in_threadpool(current_user, request)
    if me is not None and csrf_ok(request, form):
        def end():
            with request.app.state.db.begin() as c:
                A.end_session(c, me.who.session_id)
        await run_in_threadpool(end)
    resp = RedirectResponse("/web/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE, path="/web")
    return resp


# ------------------------------------------------------------------ pages

@router.get("/")
def home(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    with request.app.state.db.connect() as c:
        stats = dict(
            items=c.scalar(f"SELECT COUNT(DISTINCT item_id) FROM {S}.stock WHERE qty > 0"),
            locations=c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE kind NOT IN ('tag', 'cart', 'loan')"),
            tags=c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE kind = 'tag'"),
        )
    return render(request, "home.html", me=me, stats=stats)


def install(app, cookie_secure=None):
    app.state.web = config_from_env(cookie_secure)
    from . import master, new_goods, orders, picking, reports, sso, tag_returns   # noqa: F401 — register their pages
    app.include_router(router)
    app.add_middleware(WebPrefix)
    app.mount("/web/static", StaticFiles(directory=HERE / "static"), name="web-static")
