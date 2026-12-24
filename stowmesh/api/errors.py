"""API errors: every error response is {"error": code, "message": text, "lang": language of the text[, "data"|"fields"]}.

The code is machine-readable (the scanner shows its own text for it), the message is for a person. It is written in
the language of the caller: the logged-in user's language, else the first supported Accept-Language, else the
server's default (STOWMESH_LANG, English) — stowmesh/i18n.py. Domain codes map to HTTP statuses: forbidden 403,
not_found 404, bad input 422, everything else (document state, concurrency, not enough stock …) 409. A value the
database refuses (CHECK, length, range) = 422 invalid_value. Connection pool exhausted or the database not reachable =
503 with Retry-After (the scanner keeps the step and sends it again); an unexpected database error = 500 without details.
"""
import email.message
import json
import logging
import re
from decimal import Decimal

import anyio
import anyio.to_thread
from anyio.lowlevel import RunVar
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..core import MAX_DEPTH, DomainError, bad_text
from ..db import DatabaseError, Overloaded, Unavailable, is_data_error
from ..i18n import DEFAULT_LANG, Msg, accept_language, pick_language, tr

log = logging.getLogger("stowmesh.api")

# bad input from the client (the fix is on the client's side, not in the state of the warehouse)
INVALID = {"bad_qty", "bad_kind", "bad_mode", "bad_reason", "bad_scope", "bad_sscc", "bad_tag", "reason_required",
           "item_required", "tag_required", "device_required", "step_required", "bad_rules", "bad_setting",
           "bad_template", "bad_cart", "bad_space", "bad_payload", "bad_wave", "cart_required",
           "warehouse_required", "location_required", "invalid_request", "order_required", "invalid_value",
           "project_required", "bad_code", "bad_pin"}
STATUS = {"forbidden": 403, "not_found": 404}


class ApiError(Exception):
    """An error of the API layer; message is an English template with named fields, like DomainError."""

    def __init__(self, status, code, message, /, **fields):
        self.msg = message if isinstance(message, Msg) and not fields else Msg(message, **fields)
        super().__init__(str(self.msg))
        self.status, self.code = status, code


def domain_status(code):
    return STATUS.get(code) or (422 if code in INVALID else 409)


def _header(headers, name):
    """Value of a header from Starlette headers or from raw ASGI scope headers."""
    if hasattr(headers, "get") and not isinstance(headers, (list, tuple)):
        return headers.get(name)
    raw = name.encode("latin-1")
    return next((v.decode("latin-1") for k, v in headers or () if k == raw), None)


def scope_lang(scope, user_lang=None):
    """Language of the messages for one request: the user's language, Accept-Language, the server's default."""
    state = getattr(scope.get("app"), "state", None)
    return (pick_language(user_lang, *accept_language(_header(scope.get("headers"), "accept-language")),
                          getattr(state, "lang", None)) or DEFAULT_LANG)


def request_lang(request: Request):
    return scope_lang(request.scope, getattr(request.state, "lang", None))


def _body(code, message, lang, **extra):
    return {"error": code, "message": tr(message, lang), "lang": lang, **{k: v for k, v in extra.items() if v}}


MAX_BODY = 16 * 1024 * 1024        # M22: request body at most 16 MB (the largest is the import of the space model)
OPEN_BODY = 64 * 1024              # U17: a larger body is read only after the token is verified (flooding without login)
MAX_QUERY_PARAMS = 210            # scanners up to 0.2.0+50 ask for 200 codes and two more parameters (review v20 A18)
# \u0000 and \uD800–\uDFFF in JSON and raw bytes of half a pair (CESU-8; json.loads lets them through surrogatepass) —
# Y13: both forms get the same code invalid_value. S6: two expressions without alternation — each uses the fast
# search by the first byte (with an alternation it went through the whole body char by char in the event loop)
_ESCAPE = re.compile(rb"\\u(?:0000|[dD][89a-fA-F][0-9a-fA-F]{2})")
_CESU = re.compile(rb"\xed[\xa0-\xbf]")
UNREADABLE = Msg("The request body cannot be read: it must be JSON in UTF-8 nested at most {depth} levels",
                 depth=MAX_DEPTH)
TOO_DEEP = Msg("The data is nested deeper than {depth} levels", depth=MAX_DEPTH)
OVERLOADED = "The server is overloaded, try again in a moment"
UNAVAILABLE = "The database is not available, try again in a moment"
INVALID_TOKEN = "Invalid or expired token"
INTERNAL = "Internal server error"
BAD_VALUE = "A value in the request is out of the allowed range"
BAD_TEXT = "The text contains an invalid character"
BAD_REQUEST = "Invalid data in the request"


def answer_of(e):
    """(status, code, message) of an exception that is neither a domain nor an API error."""
    if isinstance(e, DatabaseError) and is_data_error(e):
        return 422, "invalid_value", BAD_VALUE
    if isinstance(e, UnicodeEncodeError):
        return 422, "invalid_value", BAD_TEXT
    return 500, "internal", INTERNAL


def _needs_check(body):
    """What must be checked in the body: (text, depth). Text = escaped NUL or half of a pair, a raw half of a pair;
    depth (S4) = more brackets than the allowed depth — a deep body thus gets invalid_value with or without escapes."""
    text = (b"\\u" in body and _ESCAPE.search(body) is not None) or (b"\xed" in body and _CESU.search(body) is not None)
    return text, body.count(b"{") + body.count(b"[") > MAX_DEPTH + 1


# T1: exact depth test in C. Brackets outside strings nested at most MAX_DEPTH + 1 levels (as _body_problem counts from
# the root). The kind of bracket is not checked: an unpaired body is not JSON and the endpoint refuses it the same way.
_STRUCTURE_ONLY = bytes(b for b in range(256) if b not in b'{}[]"')
_nested = b""
for _ in range(MAX_DEPTH + 1):
    _nested = rb"(?:[\[{]" + _nested + rb"[\]}])*+"
_SHALLOW = re.compile(_nested)
INLINE_CHECK = 1024 * 1024           # T1: a larger body (only with login) is measured outside the event loop


def _structure(body):
    """Brackets of the body outside strings; None = odd quotes (not JSON). Escapes \\\\ and \\" removed, only
    brackets and quotes kept, contents of strings dropped. Two adjacent quotes are an empty string or two strings
    without a bracket between them — dropping them does not change the structure and the split is then cheap."""
    t = body.replace(b"\\\\", b"").replace(b'\\"', b"").translate(None, _STRUCTURE_ONLY).replace(b'""', b"")
    if b'"' in t:
        parts = t.split(b'"')
        if len(parts) % 2 == 0:
            return None
        t = b"".join(parts[::2])
    return t


def _depth_ok(body):
    """True = the body is not nested deeper than _body_problem allows (exact for valid JSON; for invalid JSON it does
    not matter — json.loads refuses it). Without parsing: _structure, then one possessive regular expression."""
    t = _structure(body)
    return t is not None and _SHALLOW.fullmatch(t) is not None


def _json_body(scope):
    """T6: the body is checked only when FastAPI reads it as JSON — no Content-Type, application/json or
    application/*+json (otherwise the endpoint refuses it itself, the same for a shallow and a deep body). H3: the
    header is read as in FastAPI — latin-1 and email.message (str.strip also removes \\xa0 and \\x85 that h11 lets in)."""
    head = next((v for k, v in scope.get("headers") or () if k == b"content-type"), None)   # the first, as Starlette
    if not head:
        return True
    message = email.message.Message()
    message["content-type"] = head.decode("latin-1")
    if message.get_content_maintype() != "application":
        return False
    sub = message.get_content_subtype()
    return sub == "json" or sub.endswith("+json")


class InputGuard:
    """M12/M22 in one place, before every endpoint: a NUL character in the path, query or body (JSON \\u0000)
    = 422 (PostgreSQL does not accept it in text and the driver would raise → 500); a body over MAX_BODY = 413."""

    def __init__(self, app, max_body=MAX_BODY):
        self.app, self.max_body = app, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        query = scope.get("query_string") or b""
        raw = (scope.get("raw_path") or b"") + b"?" + query
        if b"%00" in raw or "\x00" in scope.get("path", ""):
            return await self._reject(scope, receive, send, 422, "invalid_value", "The request contains a NUL character")
        if query.count(b"&") >= MAX_QUERY_PARAMS:     # M22: repeated ?status=…; SQL Server at most 2 100 parameters
            return await self._reject(scope, receive, send, 422, "invalid_value",
                                      Msg("The query has more than {n} parameters", n=MAX_QUERY_PARAMS))
        messages, size, verified = [], 0, False
        while True:
            m = await receive()
            messages.append(m)
            if m["type"] != "http.request":
                break
            size += len(m.get("body", b""))
            if size > self.max_body:
                return await self._reject(scope, receive, send, 413, "too_large",
                                          Msg("The request body is larger than {n} B", n=self.max_body))
            if size > OPEN_BODY and not verified:
                try:
                    who = await run_in_threadpool(_token_ok, scope)
                except Overloaded:                     # Y8: as in the endpoints — 503 with Retry-After, not 500
                    log.warning("overloaded: %s %s", scope.get("method"), scope.get("path"))
                    return await self._reject(scope, receive, send, 503, "overloaded", OVERLOADED,
                                              {"Retry-After": "1"})
                except Unavailable as e:
                    log.error("database not available: %s %s: %s", scope.get("method"), scope.get("path"), e)
                    return await self._reject(scope, receive, send, 503, "unavailable", UNAVAILABLE,
                                              {"Retry-After": "1"})
                if not who:
                    return await self._reject(scope, receive, send, 401, "invalid_token", INVALID_TOKEN)
                if who == "device":                    # Q8: a large body only with a logged-in user or the ERP
                    return await self._reject(scope, receive, send, 403, "login_required", "Log in first (PIN)")
                verified = True
            if not m.get("more_body"):
                break
        body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.request")
        if b"\x00" in body:          # S4: a raw NUL is not in JSON (e.g. UTF-16) — like every unreadable body
            return await self._reject(scope, receive, send, 422, "invalid_request", UNREADABLE)
        # U3: \u0000 or \uD800–\uDFFF in JSON — the text is checked; S4: also the depth (T1: cheaply in C first)
        text, deep = _needs_check(body) if _json_body(scope) else (False, False)
        if text or (deep and (len(body) > INLINE_CHECK or not _depth_ok(body))):
            problem = await _off_loop(_body_problem, body, text)    # Y7: a large body does not block the event loop
            if problem:
                return await self._reject(scope, receive, send, 422, "invalid_value", problem)

        async def replay():
            return messages.pop(0) if messages else await receive()
        return await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send, status, code, message, headers=None):
        await JSONResponse(_body(code, message, scope_lang(scope)), status_code=status,
                           headers=headers)(scope, receive, send)


# Q8: checking the body does not take the threads of synchronous endpoints. S2: a limiter for each event loop — a
# shared limiter would not wake up waiters of another loop and hang for good (tests with several clients, nested server)
_BODY_CHECKS = RunVar("stowmesh_body_checks")
BODY_CHECK_THREADS = 2


def _body_limiter():
    try:
        return _BODY_CHECKS.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(BODY_CHECK_THREADS)
        _BODY_CHECKS.set(limiter)
        return limiter


async def _off_loop(fn, *args):
    return await anyio.to_thread.run_sync(fn, *args, limiter=_body_limiter())


def _body_problem(body, text=True):
    """Text error in the body. Q6: the depth is counted from the root of the body — one level looser than the domain
    and the inbox, which count it from the arguments of the command and from the payload (same input = same answer
    with and without escapes). T1: without suspicious text only the depth can be wrong — it is measured in C and the
    slow pass of bad_text is skipped. The depth is measured on the text of the body, so the value of a duplicate key,
    which json.loads drops, counts too. H2: without suspicious text the body is not parsed even when it is deep — it
    is enough that quotes and bracket counts match (otherwise it is not JSON and parsing decides the endpoint answers)."""
    t = _structure(body)
    shallow = t is not None and _SHALLOW.fullmatch(t) is not None
    if not text:
        if shallow:
            return None
        if t is not None and t.count(b"{") + t.count(b"[") == t.count(b"}") + t.count(b"]"):
            return TOO_DEEP
    try:
        data = json.loads(body)
    except ValueError:                                 # not JSON: the endpoint answers
        return None
    except RecursionError:
        return TOO_DEEP
    return (bad_text(data, MAX_DEPTH + 1) or (None if shallow else TOO_DEEP)) if text else TOO_DEEP


def _token_ok(scope):
    """Token in the Authorization header (without extending the session — the endpoint does that): None = invalid,
    "device" = a device token without login, else True."""
    from .auth import authenticate
    state = getattr(scope.get("app"), "state", None)
    db = getattr(state, "db", None)
    if db is None:
        return True                                    # an application without a database (nothing to protect)
    head = dict(scope.get("headers") or ()).get(b"authorization", b"").decode("latin-1")
    scheme, _, token = head.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    who = authenticate(db, token.strip())
    if who is None:
        return None
    return True if who.user_id is not None or who.erp_system_id is not None else "device"


def install(app: FastAPI):
    def reply(request, code, message, status, headers=None, **extra):
        return JSONResponse(_body(code, message, request_lang(request), **extra), status_code=status, headers=headers)

    @app.exception_handler(ApiError)
    def api_error(request: Request, e: ApiError):
        return reply(request, e.code, e.msg, e.status)

    @app.exception_handler(DomainError)
    def domain_error(request: Request, e: DomainError):
        # quantities in the data as text, like in every answer (Decimal in JSONResponse = 500, pilot test 20.12.)
        return reply(request, e.code, e.msg, domain_status(e.code),
                     data=jsonable_encoder(e.data, custom_encoder={Decimal: str}))

    @app.exception_handler(Overloaded)
    def overloaded(request: Request, e: Overloaded):
        log.warning("overloaded: %s %s", request.method, request.url.path)
        return reply(request, "overloaded", OVERLOADED, 503, headers={"Retry-After": "1"})

    @app.exception_handler(Unavailable)
    def unavailable(request: Request, e: Unavailable):          # review v20 A6: not a refusal of the step
        log.error("database not available: %s %s: %s", request.method, request.url.path, e)
        return reply(request, "unavailable", UNAVAILABLE, 503, headers={"Retry-After": "1"})

    @app.exception_handler(DatabaseError)
    def database_error(request: Request, e: DatabaseError):
        status, code, message = answer_of(e)
        if status == 422:             # a value outside the column or constraint (CHECK, length, range, foreign key) — K24
            log.info("refused value %s %s: %s", request.method, request.url.path, e)
        else:
            log.error("database error: %s %s", request.method, request.url.path, exc_info=e)
        return reply(request, code, message, status)

    @app.exception_handler(UnicodeEncodeError)
    def unencodable(request: Request, e: UnicodeEncodeError):     # U3: a safety net behind InputGuard (e.g. text in a query)
        log.info("unencodable text %s %s", request.method, request.url.path)
        return reply(request, "invalid_value", BAD_TEXT, 422)

    @app.exception_handler(Exception)
    def unexpected(request: Request, e: Exception):
        # exc_info=e: there is no active exception in the handler any more, log.exception would write "NoneType: None"
        log.error("unexpected error: %s %s", request.method, request.url.path, exc_info=e)
        return reply(request, "internal", INTERNAL, 500)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, e: StarletteHTTPException):
        # U17: errors of the framework too (unknown path, wrong method, unreadable body — e.g. deeply nested JSON)
        if e.status_code == 404:
            return reply(request, "not_found", "Unknown path", 404)
        if e.status_code == 400:   # Q6: the body cannot be parsed (not UTF-8, extreme nesting) = bad input
            log.info("unreadable body %s %s: %s", request.method, request.url.path, e.detail)
            return reply(request, "invalid_request", UNREADABLE, 422)
        return reply(request, "invalid_request", str(e.detail), e.status_code, headers=getattr(e, "headers", None))

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, e: RequestValidationError):
        fields = [{"field": ".".join(str(x) for x in err["loc"] if x != "body"), "message": err["msg"]}
                  for err in e.errors()]
        log.info("invalid request %s: %s", request.url.path, ", ".join(f["field"] for f in fields))
        from .commands import keep_invalid
        keep_invalid(request, e)
        return reply(request, "invalid_request", BAD_REQUEST, 422, fields=fields)
