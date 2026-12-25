"""FastAPI application: composition of routers, errors, request log.

Endpoints are synchronous (def): FastAPI runs them in threads and each borrows a connection for a short transaction
from the Database pool. When all connections are taken longer than pool_timeout, the client gets 503 (errors.py).
API description: /docs (trying requests) and /openapi.json — only with docs=True (serve --docs).
"""
import logging
import math
import numbers
import os
import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .. import schema_state, web
from ..db import Unavailable
from ..i18n import DEFAULT_LANG, languages, pick_language
from ..scheduler import Scheduler
from ..server_commit import server_commit
from . import (app_update, auth, commands, documents, erp, errors, history, labels, loans, mcp, new_goods, reads, reports,
               scan, users, waves, work)
from . import ui_events as ui_log

log = logging.getLogger("stowmesh.api")
_PLAIN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def _env_number(name, value, default, kind=float, upper=None, least=0, zero=True):
    """The value of the parameter, otherwise of the environment variable (Y10: also with an ASGI runner other than serve), otherwise default.
    Infinity, a negative value, above upper or (Q7) a positive one below least, or 0 with zero=False = an error at startup,
    not a silent failure later. S4: the message names the source (variable or parameter), in English also for a non-numeric
    value; a whole number may have the form 30.0. T5: a text only of ASCII digits with an optional decimal part (not 1e3,
    1_000, spaces, a sign or other digits — 1e-400 would silently become 0), a parameter only a number (not bool)."""
    label = name[len("STOWMESH_"):].lower() if value is not None else name
    raw = os.environ.get(name, default) if value is None else value
    shown = raw if len(str(raw)) <= 40 else f"{str(raw)[:16]}…{str(raw)[-8:]} ({len(str(raw))} characters)"   # J3
    if isinstance(raw, bool) or not (isinstance(raw, numbers.Real) or (isinstance(raw, str) and _PLAIN.fullmatch(raw))):
        raise ValueError(f"{label} = {shown!r}: must be a number (e.g. 30 or 0.5)")
    try:
        value = float(raw)
    except OverflowError:
        raise ValueError(f"{label} = {shown}: the number is too large") from None
    # H4: 0.<400 zeros>1 or Fraction(1, 10**400) becomes 0 as a float — it would silently switch off a limit or the scheduler
    if value == 0 and (re.search(r"[1-9]", raw) if isinstance(raw, str) else raw != 0):
        raise ValueError(f"{label} = {shown}: the number is too small")
    if kind is int and math.isfinite(value):
        if not value.is_integer():
            raise ValueError(f"{label} = {shown}: must be a whole number")
        value = int(value)
    if (not math.isfinite(value) or value < 0 or (upper is not None and value > upper)
            or (value == 0 and not zero) or 0 < value < least):
        allowed = f"{'0 or ' if zero and least else ''}{least or 0:.4g} to {upper}"
        raise ValueError(f"{label} = {shown}: allowed is {allowed}")
    return value


def ui_events_days(days=None):
    """Days the record of the app's controls is kept (review v17 B3): days, otherwise STOWMESH_UI_EVENTS_DAYS, otherwise 30."""
    return _env_number("STOWMESH_UI_EVENTS_DAYS", days, ui_log.KEEP_DAYS, kind=int, upper=3650, least=1, zero=False)


def require_schema(db):
    """Review v20 A11: a server on a database older than its code does not start - printing or the move list would answer
    500 in the middle of a shift. A database that is not reachable now does not stop the start (/v1/health says it)."""
    try:
        lacks = schema_state.missing(db)
    except Unavailable:
        log.exception("the database is not reachable, its version was not checked")
        return
    if lacks:
        raise RuntimeError("The database is older than this code. Run: python -m stowmesh.api upgrade   (missing: "
                           + ", ".join(lacks[:20]) + (" ..." if len(lacks) > 20 else "") + ")")


def create_app(db, *, session_hours=None, idle_minutes=None, docs=False, tick_seconds=None, ui_events=None,
               web_cookie_secure=None, lang=None):
    """docs=True: /docs, /redoc and /openapi.json (M22: off by default — the server is usually reachable from outside).
    idle_minutes > 0: a session without a request expires after longer (M15: a shared scanner); session_hours = the longest session.
    tick_seconds > 0: the scheduler (wave_tick for every warehouse) runs in the API process with this interval; without it off —
    with a warning in the log. Parameter None = the environment variable STOWMESH_SESSION_HOURS (24), STOWMESH_IDLE_MINUTES
    (30), STOWMESH_TICK_SECONDS (0) (U14, Y10: also with an ASGI runner other than serve).
    ui_events = 1: the server records the controls of the app (ui_events.py); None = STOWMESH_UI_EVENTS (0).
    The web for the office (/web/, stowmesh/web): web_cookie_secure None = STOWMESH_WEB_COOKIE_SECURE (1; 0 only without HTTPS
    in development); single sign-on STOWMESH_SSO_* (docs/web-sso.md).
    lang: language of messages for a caller without a language of their own (no Accept-Language, user without one);
    None = STOWMESH_LANG (en). It must be English or a catalog in stowmesh/locale."""
    off = {} if docs else dict(docs_url=None, redoc_url=None, openapi_url=None)
    # Q7: a session at least 1 min (a shorter one would expire right after login), the scheduler 0 (off) or at least 1 s
    session_hours = _env_number("STOWMESH_SESSION_HOURS", session_hours, 24, upper=24 * 366, least=1 / 60, zero=False)
    idle_minutes = _env_number("STOWMESH_IDLE_MINUTES", idle_minutes, 30, kind=int, upper=60 * 24 * 366)
    tick_source = "STOWMESH_TICK_SECONDS" if tick_seconds is None else "tick_seconds"     # H4: varovanie menuje zdroj
    tick_seconds = _env_number("STOWMESH_TICK_SECONDS", tick_seconds, 0, upper=86400, least=1)
    ui_events = _env_number("STOWMESH_UI_EVENTS", None if ui_events is None else int(ui_events), 0, kind=int, upper=1)
    keep_days = ui_events_days()
    lang_raw = os.environ.get("STOWMESH_LANG", DEFAULT_LANG) if lang is None else lang
    lang = pick_language(lang_raw)
    if lang is None:
        raise ValueError(f"STOWMESH_LANG = {lang_raw!r}: supported languages are {', '.join(languages())}")

    @asynccontextmanager
    async def lifespan(app):
        try:
            ui_log.purge(db, keep_days)       # the record also expires when it is switched off (review v17 B3)
        except Exception:
            log.exception("deleting the old record of the app's controls failed")
        sch = Scheduler(db, tick_seconds) if tick_seconds > 0 else None
        if sch:
            sch.start()
        else:
            log.warning(f"the scheduler in the API process is not running ({tick_source} = 0): abandoned runs, template waves, "
                        "replanning and re-allocation must be started by something else (wave_tick for every warehouse)")
        try:
            yield
        finally:
            if sch:
                sch.stop()

    app = FastAPI(title="Stowmesh API", version="0.1", lifespan=lifespan,
                  description="Stowmesh warehouse system: warehouse commands, logging in of devices and people.", **off)
    app.state.db = db
    app.state.session_hours = session_hours
    app.state.idle_minutes = idle_minutes
    app.state.ui_events = ui_events == 1
    app.state.ui_events_days = keep_days
    app.state.lang = lang
    app.state.schema_ok = False
    app.state.commit = server_commit()                 # review v19 #2 A15: which code answers
    errors.install(app)
    app.add_middleware(errors.InputGuard)
    app.include_router(auth.router)
    app.include_router(commands.router)
    app.include_router(reads.router)
    app.include_router(scan.router)
    app.include_router(documents.router)
    app.include_router(loans.router)
    app.include_router(work.router)
    app.include_router(waves.router)
    app.include_router(history.router)
    app.include_router(labels.router)
    app.include_router(labels.jobs)
    app.include_router(reports.router)
    app.include_router(erp.router)
    app.include_router(ui_log.router)
    app.include_router(users.router)
    app.include_router(app_update.router)
    app.include_router(new_goods.router)
    app.include_router(mcp.router)
    web.install(app, web_cookie_secure)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        who = getattr(request.state, "who", None)
        log.info("%s %s %s %.0fms token=%s device=%s user=%s", request.method, request.url.path,
                 response.status_code, (time.perf_counter() - t0) * 1000,
                 getattr(request.state, "token_prefix", "-"), who.device_id if who else "-",
                 who.user_id if who and who.user_id else "-")
        return response

    @app.get("/v1/health", tags=["auth"], summary="Are the server and the database running?")
    def health():
        with db.connect() as c:
            c.scalar("SELECT 1")
        if not app.state.schema_ok:                    # asked until the database is up to date, then never again
            lacks = schema_state.missing(db)
            if lacks:
                log.error("the database is older than this code, run python -m stowmesh.api upgrade: %s", ", ".join(lacks))
                return JSONResponse({"status": "upgrade_needed", "commit": app.state.commit}, status_code=503)
            app.state.schema_ok = True
        return {"status": "ok", "commit": app.state.commit}

    # review v19 #2 A4: FastAPI builds the routes of the included routers on the first request that walks them (~0.1 s
    # of CPU) — built now, so the first readers after a start do not wait for it one after another
    warm = {"type": "http", "path": "/", "method": "GET", "root_path": "", "headers": [], "query_string": b""}
    for route in app.router.routes:
        route.matches(dict(warm))
    return app


def from_env():
    """The app built from the environment (STOWMESH_DB_*, STOWMESH_POOL_SIZE, STOWMESH_TICK_SECONDS …) for another ASGI
    runner, e.g. several server processes: gunicorn -w 4 -k uvicorn.workers.UvicornWorker 'stowmesh.api.app:from_env()'
    (review v19 #2 A4, docs/deployment.md)."""
    from .__main__ import database
    db = database()
    require_schema(db)
    return create_app(db)
