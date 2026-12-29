"""Logging in to the API: tokens of devices, service accounts and sessions; the user's PIN.

Three kinds of token (table api_token, only the SHA-256 fingerprint in the database):
  * device (scanner, PC) — permanent, without a user; may only log a person in (POST /v1/auth/login);
  * service account (ERP adapter, office) — permanent, with a fixed user and their roles;
  * session — created by logging in with login and PIN on a device, valid for session_hours; a new login on the same
    device ends the previous session (one open session per device, work_session_open).
Only the first 8 characters of a token go to the logs.
"""
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..core import (BATCH_MOVE, DBNOW, LOCAL_DOCS, NOW, S, Ctx, foreign_tag_patterns, insert, receipt_location_id, setting,
                    update)
from ..db import MY, PG, DatabaseError, is_unique_violation
from .errors import ApiError
from . import warehouse_scope

log = logging.getLogger("stowmesh.api")

PIN_ITERATIONS = 200_000
PIN_MIN_LEN = 6
PIN_MAX_FAILURES = 5        # wrong PINs in a row for one login …
PIN_DEVICE_FAILURES = 10    # … or for one device (guessing across logins) …
PIN_LOCK_MINUTES = 15       # … and logging in is blocked for this many minutes
EXPIRES = {PG: "now() + make_interval(mins => %(m)s)", "mssql": "DATEADD(minute, %(m)s, SYSDATETIMEOFFSET())",
           MY: "NOW(6) + INTERVAL %(m)s MINUTE"}


# ------------------------------------------------------------------ fingerprints

def new_token():
    return secrets.token_urlsafe(32)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hash_pin(pin):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_ITERATIONS)
    return f"pbkdf2_sha256${PIN_ITERATIONS}${salt.hex()}${dk.hex()}"


_DUMMY = f"pbkdf2_sha256${PIN_ITERATIONS}${'00' * 16}${'00' * 32}"


def verify_pin(pin, stored):
    """Checks a PIN; without a valid fingerprint (a non-existing login, PIN not set) computes PBKDF2 on nothing, so that the
    response time does not reveal whether the login exists (K13)."""
    try:
        algo, iterations, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            raise ValueError(algo)
        salt, iterations = bytes.fromhex(salt), int(iterations)
    except (AttributeError, ValueError):
        algo, iterations, salt, dk = _DUMMY.split("$")
        salt, iterations, dk = bytes.fromhex(salt), int(iterations), None
    got = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)
    return dk is not None and hmac.compare_digest(got.hex(), dk)


# ------------------------------------------------------------------ administration (CLI, tests)

def register_device(db, code, kind="scanner"):
    """Id of the device with the given code; if it does not exist, it is created."""
    with db.begin() as c:
        dev = c.scalar(f"SELECT id FROM {S}.device WHERE code = %(c)s", {"c": code})
        return dev if dev is not None else insert(c, "device", dict(code=code, kind=kind))


def issue_token(db, device_code, user_login=None, erp_code=None):
    """A new permanent token of a device (user_login=None) or of a service account; erp_code binds the account to an ERP system.
    Returns the token — it is shown only once."""
    token = new_token()
    with db.begin() as c:
        dev = c.scalar(f"SELECT id FROM {S}.device WHERE code = %(c)s", {"c": device_code})
        if dev is None:
            raise ValueError(f"Device {device_code} does not exist")
        user = erp = None
        if user_login is not None:
            user = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": user_login})
            if user is None:
                raise ValueError(f"User {user_login} does not exist")
        if erp_code is not None:
            if user is None:
                raise ValueError("An ERP system binds only to a service account (give the user too)")
            erp = c.scalar(f"SELECT id FROM {S}.erp_system WHERE code = %(c)s", {"c": erp_code})
            if erp is None:
                raise ValueError(f"ERP system {erp_code} does not exist")
        insert(c, "api_token", dict(token_hash=token_hash(token), device_id=dev, user_id=user, erp_system_id=erp))
    return token


def installation(db):
    """The number of this installation (Z107): the scanner keeps its queue for it, so the steps find the server also at a
    new address and never go to another database at the same address."""
    with db.connect() as c:
        found = c.scalar(f"SELECT installation FROM {S}.installation")
    return str(found).lower() if found is not None else None


def new_installation(db):
    """A copy or a restored database gets its own number: the steps scanned for the original do not go to it, nor the other
    way. Every login ends too (review v22 A9): a session is in the copy as well, and a scanner still signed in would send
    its queue without asking whose database it is."""
    number = uuid.uuid4()
    with db.begin() as c:
        now = NOW[c.dialect]
        c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE session_id IS NOT NULL AND revoked_at IS NULL")
        c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE ended_at IS NULL")
        if not c.execute(f"UPDATE {S}.installation SET installation = %(n)s, created_at = {NOW[c.dialect]}", {"n": number}):
            insert(c, "installation", dict(id=1, installation=number), returning=False)
    return str(number)


def connect_link(server, token):
    """Connection code for a scanner (QR): server address + device token; the app app/ reads it by a scan."""
    return "stowmesh://connect?" + urllib.parse.urlencode({"server": server, "token": token})


def revoke_device(db, device_code):
    """Invalidates all tokens of a device (a lost scanner) and ends its session."""
    with db.begin() as c:
        p = {"c": device_code}
        dev = f"(SELECT id FROM {S}.device WHERE code = %(c)s)"
        c.execute(f"UPDATE {S}.work_session SET ended_at = {NOW[c.dialect]} WHERE device_id = {dev} "
                  "AND ended_at IS NULL", p)
        return c.execute(f"UPDATE {S}.api_token SET revoked_at = {NOW[c.dialect]} WHERE device_id = {dev} "
                         "AND revoked_at IS NULL", p)


BADGE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # without 0/O and 1/I — the code can also be read from the card


def set_badge(db, login, badge=None):
    """Code of a personal card: scanned on a device instead of typing the login, the PIN stays. Without a code it generates
    a random one (12 characters); an empty string cancels the card. A new card replaces the old one (a lost card stops being valid).
    Returns the card code or None."""
    if badge is None:
        badge = "".join(secrets.choice(BADGE_ALPHABET) for _ in range(12))
    badge = badge.strip() or None
    if badge is not None and len(badge) > 64:
        raise ValueError("A card code can have at most 64 characters")
    with db.begin() as c:
        try:
            if not c.execute(f"UPDATE {S}.app_user SET badge = %(b)s WHERE login = %(l)s", {"b": badge, "l": login}):
                raise ValueError(f"User {login} does not exist")
        except DatabaseError as e:
            if is_unique_violation(e):
                raise ValueError("Another user already has this card") from None
            raise
    return badge


def set_email(db, login, email=None):
    """E-mail of the user (lower case), by which single sign-on to the web finds the person
    (docs/web-sso.md). None or an empty string cancels the e-mail. Returns the stored e-mail or None."""
    email = (email or "").strip().lower() or None
    if email is not None and (len(email) > 254 or email.count("@") != 1 or any(ch.isspace() for ch in email)):
        raise ValueError(f"Invalid e-mail: {email}")
    with db.begin() as c:
        try:
            if not c.execute(f"UPDATE {S}.app_user SET email = %(e)s WHERE login = %(l)s", {"e": email, "l": login}):
                raise ValueError(f"User {login} does not exist")
        except DatabaseError as e:
            if is_unique_violation(e):
                raise ValueError("Another user already has this e-mail") from None
            raise
    return email


def set_pin(db, login, pin):
    if not (PIN_MIN_LEN <= len(pin) <= 32):
        raise ValueError(f"A PIN must have {PIN_MIN_LEN} to 32 characters")
    with db.begin() as c:
        if not c.execute(f"UPDATE {S}.app_user SET pin_hash = %(h)s WHERE login = %(l)s",
                         {"h": hash_pin(pin), "l": login}):
            raise ValueError(f"User {login} does not exist")
        c.execute(f"DELETE FROM {S}.pin_throttle WHERE subject IN (%(s)s, %(w)s)",
                  {"s": _login_subject(c, login), "w": _login_subject(c, login, "web")})
        # a new PIN logs the user out of all devices — whoever knew the old PIN does not work on (K24)
        now, p = NOW[c.dialect], {"l": login}
        mine = f"SELECT s.id FROM {S}.work_session s JOIN {S}.app_user u ON u.id = s.user_id " \
               "WHERE u.login = %(l)s AND s.ended_at IS NULL"
        c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE revoked_at IS NULL AND session_id IN ({mine})", p)
        c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id IN ({mine})", p)


# ------------------------------------------------------------------ checking a request

@dataclass(frozen=True)
class Principal:
    """Who calls: a device, or a user and their session."""
    token_id: int
    device_id: int
    user_id: int | None
    session_id: int | None
    roles: frozenset
    erp_system_id: int | None = None
    lang: str | None = None           # language of the user (messages of the server are written in it)
    warehouses: frozenset | None = None   # B3.4: the warehouses the user works in, None = every warehouse
    queue_steps: int | None = None        # Z102: the steps waiting on the device as last written
    installation: str | None = None       # Z107
    app_version: str | None = None        # the version of the app as last written with the device

    def ctx(self, step_id, client_time=None, item_id=None):
        return Ctx(user_id=self.user_id, device_id=self.device_id, session_id=self.session_id,
                   client_step_id=step_id, client_time=client_time, item_id=item_id)


IDLE_EXTEND = {   # M15: a session token is valid idle minutes from the last request, at most hours from the login
    PG: "CASE WHEN created_at + make_interval(mins => %(h)s) < now() + make_interval(mins => %(i)s) "
        "THEN created_at + make_interval(mins => %(h)s) ELSE now() + make_interval(mins => %(i)s) END",
    "mssql": "CASE WHEN DATEADD(minute, %(h)s, created_at) < DATEADD(minute, %(i)s, SYSDATETIMEOFFSET()) "
             "THEN DATEADD(minute, %(h)s, created_at) ELSE DATEADD(minute, %(i)s, SYSDATETIMEOFFSET()) END",
    MY: "CASE WHEN created_at + INTERVAL %(h)s MINUTE < NOW(6) + INTERVAL %(i)s MINUTE "
        "THEN created_at + INTERVAL %(h)s MINUTE ELSE NOW(6) + INTERVAL %(i)s MINUTE END"}
SOON = {PG: "now() + make_interval(mins => %(s)s)", "mssql": "DATEADD(minute, %(s)s, SYSDATETIMEOFFSET())",
        MY: "NOW(6) + INTERVAL %(s)s MINUTE"}


def _touch_session(db, token_id, idle_minutes, session_hours):
    """Extends the validity of a session token after a request (writes at most once a minute). Y10: after every request
    it is valid at least idle minutes (as the app counts) — the extension is to idle + 1 min when less than idle is left."""
    with db.begin() as c:
        c.execute(f"UPDATE {S}.api_token SET expires_at = {IDLE_EXTEND[c.dialect]} "
                  f"WHERE id = %(t)s AND expires_at < {SOON[c.dialect]}",
                  {"t": token_id, "h": int(session_hours * 60), "i": idle_minutes + 1, "s": idle_minutes})


def authenticate(db, token, idle_minutes=0, session_hours=24):
    """Principal for a valid token, otherwise None (unknown, invalidated, expired, inactive user, ended session).
    idle_minutes > 0: a session token without a request for longer than idle_minutes expires (M15, shared scanners)."""
    with db.connect() as c:
        t = c.one(f"""
SELECT t.id, t.device_id, t.user_id, t.session_id, t.erp_system_id, u.lang, d.queue_steps, d.app_version,
       (SELECT n.installation FROM {S}.installation n WHERE n.id = 1) AS installation
  FROM {S}.api_token t
  LEFT JOIN {S}.device d ON d.id = t.device_id
  LEFT JOIN {S}.app_user u ON u.id = t.user_id
  LEFT JOIN {S}.work_session s ON s.id = t.session_id
 WHERE t.token_hash = %(h)s AND t.revoked_at IS NULL
   AND (t.expires_at IS NULL OR t.expires_at > {NOW[c.dialect]})
   AND (t.user_id IS NULL OR u.is_active = %(yes)s)
   AND (t.session_id IS NULL OR s.ended_at IS NULL)""", {"h": token_hash(token), "yes": True})
        if t is None:
            return None
        roles = frozenset(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": t.user_id})
                          if t.user_id is not None else ())
        whs = warehouse_scope.allowed(c, t.user_id)                  # in the same connection: no second one per request
    if idle_minutes > 0 and t.session_id is not None:
        _touch_session(db, t.id, idle_minutes, session_hours)
    return Principal(t.id, t.device_id, t.user_id, t.session_id, roles, t.erp_system_id, t.lang, whs, t.queue_steps,
                     None if t.installation is None else str(t.installation).lower(), t.app_version)


INSTALLATION_HEADER = "X-Stowmesh-Installation"    # whose data the screens and the queue of the scanner hold
QUEUE_HEADER = "X-Stowmesh-Queue"      # "steps;seconds": how many steps wait on the device and how old the oldest one is
QUEUE_EVERY_S = 10                    # a queue being sent changes with each step: written at most this often
_queue_written = {}


def _note_queue(request, who):
    """Z102: a device says with each call how many steps wait on it; the office sees them on the page Devices. Written
    only when the number changed; the first and the last waiting step at once."""
    m = re.fullmatch(r"(\d{1,6});(\d{1,8})", request.headers.get(QUEUE_HEADER, ""))
    if m is None or who.device_id is None:
        return
    steps, age = int(m.group(1)), int(m.group(2))
    if steps == who.queue_steps:
        return
    now = time.monotonic()
    if steps and who.queue_steps and now - _queue_written.get(who.device_id, -QUEUE_EVERY_S) < QUEUE_EVERY_S:
        return
    _queue_written[who.device_id] = now
    with request.app.state.db.begin() as c:
        update(c, "device", who.device_id, {
            "queue_steps": steps, "last_seen": DBNOW,
            "queue_since": datetime.now(timezone.utc) - timedelta(seconds=age) if steps else None})


def _note_app(request, who):
    """The version of the app on the device (User-Agent), written when it changes: before a restore the office must know
    which scanners have an old one (docs/deployment.md, review v23 A15)."""
    m = re.match(r"Stowmesh/(\S{1,40})(?:\s|$)", request.headers.get("user-agent", ""))
    if m is None or who.device_id is None or m.group(1) == who.app_version:
        return
    with request.app.state.db.begin() as c:
        update(c, "device", who.device_id, {"app_version": m.group(1)})


_bearer = HTTPBearer(auto_error=False)


def principal(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if cred is None:
        raise ApiError(401, "unauthorized", "The token is missing (Authorization: Bearer …)")
    request.state.token_prefix = cred.credentials[:8]
    st = request.app.state
    who = authenticate(st.db, cred.credentials, st.idle_minutes, st.session_hours)
    if who is None:
        raise ApiError(401, "invalid_token", "Invalid or expired token")
    request.state.lang = who.lang
    told = request.headers.get(INSTALLATION_HEADER)
    if told and who.installation and told.lower() != who.installation:
        # review v22 A9: another database answers at this address and the session is in it too (a copy)
        raise ApiError(401, "other_installation", "The server works with another database now — sign in again")
    request.state.who = who
    _note_queue(request, who)
    _note_app(request, who)
    _asked_warehouse(request, who)
    return who


def _asked_warehouse(request, who):
    """B3.4: a warehouse named in the path or query of a request must be one the person works in (one place for every
    read; lists without it and documents by their ID are limited by warehouse_scope)."""
    asked = request.path_params.get("warehouse_id", request.query_params.get("warehouse_id"))
    if asked is None or who.user_id is None:
        return
    from .warehouse_scope import check_asked
    try:
        asked = int(asked)
    except (TypeError, ValueError):
        return                                   # the endpoint refuses it as an invalid value
    check_asked(request, who, asked)


def user(who: Principal = Depends(principal)) -> Principal:
    """A Principal with a user — a device token alone is not enough, one has to log in first."""
    if who.user_id is None:
        raise ApiError(403, "login_required", "A device token may only log a user in")
    return who


def staff(who: Principal = Depends(user)) -> Principal:
    """Warehouse reads: an ERP adapter token (bound to an ERP system) must not do them — it sees only the message exchange and the
    documents of its ERP system (K12)."""
    if who.erp_system_id is not None:
        raise ApiError(403, "erp_adapter", "An ERP adapter token sees only messages and documents of its ERP system")
    return who


def erp_scope(who, erp_system_id):
    """The ERP system document reads are limited to: an adapter token always its own, the others an optional filter."""
    if who.erp_system_id is None:
        return erp_system_id
    if erp_system_id is not None and erp_system_id != who.erp_system_id:
        raise ApiError(403, "forbidden", "An ERP adapter sees only documents of its ERP system")
    return who.erp_system_id


# ------------------------------------------------------------------ login and logout

class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str | None = Field(None, min_length=1, max_length=64)
    badge: str | None = Field(None, min_length=1, max_length=64)    # a scanned personal card instead of the login
    pin: str = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _login_or_badge(self):
        if (self.login is None) == (self.badge is None):
            raise ValueError("give a login or scan a personal card (only one)")
        return self


router = APIRouter(prefix="/v1/auth", tags=["auth"])


def _login_subject(c, login, kind="login"):
    """PIN counter for a login, regardless of case (M22). U17: for an existing user their login
    from the database — it finds it by its collation (with a collation *_CI_AI "Jano", "JANO" and "Jáno" are the same),
    so the spelling variants the database lets through to one user do not each have their own limit.
    kind 'web' = the counter of the web sign-in: wrong PINs on the web do not lock the scanner."""
    found = c.scalar(f"SELECT login FROM {S}.app_user WHERE login = %(l)s", {"l": login})
    return f"{kind}:{(found or login).casefold()}"


def _device_subject(device_id):
    return f"device:{device_id}"


class _Locked(Exception):
    pass


def _ensure_throttle(db, subjects):
    """Creates missing counter rows. M22: no new row is created from a locked device (returns False)
    and rows whose window and lock have both expired are deleted on creation (the same as no row)."""
    with db.connect() as c:
        now = NOW[c.dialect]
        rows = {r.subject: r.locked for r in c.all(
            f"SELECT subject, CASE WHEN locked_until > {now} THEN 1 ELSE 0 END AS locked FROM {S}.pin_throttle "
            "WHERE subject IN (%(a)s, %(b)s)", {"a": subjects[0], "b": subjects[1]})}
    if rows.get(subjects[0]):
        return False
    missing = [s for s in subjects if s not in rows]
    if missing:
        with db.begin() as c:
            now = NOW[c.dialect]
            c.execute(f"DELETE FROM {S}.pin_throttle WHERE (window_until <= {now} AND locked_until IS NULL) "
                      f"OR (locked_until <= {now} AND window_until IS NULL)")
    for s in missing:
        try:
            with db.begin() as c:
                insert(c, "pin_throttle", dict(subject=s), returning=False)
        except DatabaseError as e:
            if not is_unique_violation(e):               # a concurrent attempt just created the row
                raise
    return True


def _take_attempt(db, login, device_id, subject=None, source=None, kind="login"):
    """Takes a PIN attempt before it is checked — for the device and for the login (a non-existing one too, so that 429 does not reveal
    whether the login exists). Every conditional UPDATE locks its row, so even concurrent requests do not check more than
    PIN_MAX_FAILURES PINs per login and PIN_DEVICE_FAILURES per device; then logging in is blocked for
    PIN_LOCK_MINUTES. Counted in a window of PIN_LOCK_MINUTES from the first error (old typos do not add up across changes).
    subject = an own counter instead of the login (an unknown card: 'badge:…'); source = an own counter instead of the
    device (web: 'ip:…', a browser has no permanent device).
    A successful login resets the counter of its login, returns to the device only its own attempt — otherwise a warehouse worker
    would erase the limit of guessing other logins with their own PIN between attempts. Returns None (attempt taken), "device" or "login"."""
    with db.connect() as c:
        subjects = (source or _device_subject(device_id), subject or _login_subject(c, login, kind))
    if not _ensure_throttle(db, subjects):
        return "device"
    try:
        with db.begin() as c:
            now, exp = NOW[c.dialect], EXPIRES[c.dialect]
            fresh = f"(window_until IS NULL OR window_until <= {now})"     # the window expired → counted from zero
            count = f"CASE WHEN {fresh} THEN 1 ELSE failures + 1 END"
            for what, subject, n in (("device", subjects[0], PIN_DEVICE_FAILURES),
                                     ("login", subjects[1], PIN_MAX_FAILURES)):
                if not c.execute(f"""UPDATE {S}.pin_throttle
   SET locked_until = CASE WHEN {count} >= %(n)s THEN {exp} ELSE NULL END,
       window_until = CASE WHEN {count} >= %(n)s THEN NULL WHEN {fresh} THEN {exp} ELSE window_until END,
       failures = CASE WHEN {count} >= %(n)s THEN 0 ELSE {count} END
 WHERE subject = %(s)s AND (locked_until IS NULL OR locked_until <= {now})""",
                                 {"n": n, "m": PIN_LOCK_MINUTES, "s": subject}):
                    if c.scalar(f"SELECT 1 FROM {S}.pin_throttle WHERE subject = %(s)s", {"s": subject}) is None:
                        continue                      # a concurrent attempt just deleted the expired row — it is not a lock
                    raise _Locked(what)
    except _Locked as e:
        return e.args[0]
    return None


def forgive_attempt(c, login_name, source, kind="login", subject=None):
    """A correct PIN: resets the counter of the login (or of an own subject); returns to the source (device, IP) only this
    attempt, errors before it stay (K13: an own PIN does not erase the limit of guessing other logins)."""
    if subject is None and login_name is not None:
        subject = _login_subject(c, login_name, kind)
    if subject is not None:
        c.execute(f"UPDATE {S}.pin_throttle SET failures = 0, locked_until = NULL, window_until = NULL "
                  "WHERE subject = %(b)s AND (failures > 0 OR locked_until IS NOT NULL)", {"b": subject})
    if source is not None:
        c.execute(f"UPDATE {S}.pin_throttle SET failures = failures - 1 "
                  "WHERE subject = %(a)s AND failures > 0 AND locked_until IS NULL", {"a": source})


def open_session(c, *, user_id, login_name, device_id, hours, idle, source, kind="login"):
    """After a checked PIN (or a web pass): ends the session of the device, resets the counter of the login, returns to the source
    (device, IP) only this attempt and opens a new session with a token. Returns (token, session_id)."""
    token = new_token()
    now, p = NOW[c.dialect], {"d": device_id}
    c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE session_id IN "
              f"(SELECT id FROM {S}.work_session WHERE device_id = %(d)s AND ended_at IS NULL)", p)
    c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE device_id = %(d)s AND ended_at IS NULL", p)
    c.execute(f"UPDATE {S}.device SET last_seen = {now} WHERE id = %(d)s", p)
    forgive_attempt(c, login_name, source, kind)
    sid = insert(c, "work_session", dict(user_id=user_id, device_id=device_id))
    tid = insert(c, "api_token", dict(token_hash=token_hash(token), device_id=device_id, user_id=user_id,
                                      session_id=sid))
    minutes = min(int(hours * 60), idle) if idle > 0 else int(hours * 60)     # M15: then it moves by requests
    c.execute(f"UPDATE {S}.api_token SET expires_at = {EXPIRES[c.dialect]} WHERE id = %(id)s",
              {"m": minutes, "id": tid})
    return token, sid


def end_session(c, session_id):
    now, p = NOW[c.dialect], {"s": session_id}
    c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE session_id = %(s)s AND revoked_at IS NULL", p)
    c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id = %(s)s AND ended_at IS NULL", p)


def _app_agent(request):
    """App version from User-Agent (e.g. Stowmesh/0.1.0+9) — shortened, into the log through %r."""
    return (request.headers.get("user-agent") or "-")[:100]


@router.post("/login", summary="Logging a person in on a device (device token + login and PIN)")
def login(body: LoginRequest, request: Request, who: Principal = Depends(principal)):
    if who.user_id is not None:
        raise ApiError(403, "device_token_required", "Only a device token can log in")
    db = request.app.state.db
    subject = None
    if body.badge is not None:
        # a card replaces only the login: a known card shares the PIN limit with its login, an unknown one has its own
        badge = body.badge.strip()
        with db.connect() as c:
            login_name = c.scalar(f"SELECT login FROM {S}.app_user WHERE badge = %(b)s", {"b": badge})
        if login_name is None:
            subject = f"badge:{badge.casefold()}"
        shown = f"card→{login_name}"                   # the card code does not go to the log
    else:
        login_name = shown = body.login.strip()
    locked = _take_attempt(db, login_name, who.device_id, subject)
    if locked is not None:
        log.warning("login blocked (%s): login=%r device=%s", locked, shown, who.device_id)
        if locked == "device":
            raise ApiError(429, "device_locked", "Too many wrong PINs on this device — try again in {n} minutes",
                           n=PIN_LOCK_MINUTES)
        raise ApiError(429, "pin_locked", "Too many wrong PINs — try again in {n} minutes or ask the supervisor for a new PIN",
                       n=PIN_LOCK_MINUTES)
    u = None
    if login_name is not None:
        with db.connect() as c:
            u = c.one(f"SELECT id, login, display_name, lang, pin_hash, is_active FROM {S}.app_user "
                      "WHERE login = %(l)s", {"l": login_name})
    ok = verify_pin(body.pin, u.pin_hash if u is not None else None)    # PBKDF2 even without a login (the same time)
    if u is None or not u.is_active or not ok:
        log.warning("login refused: login=%r device=%s", shown, who.device_id)  # %r: without CR/LF (M22)
        raise ApiError(401, "bad_login", "Wrong name or PIN")
    hours, idle = request.app.state.session_hours, request.app.state.idle_minutes
    with db.begin() as c:
        token, sid = open_session(c, user_id=u.id, login_name=login_name, device_id=who.device_id, hours=hours,
                                  idle=idle, source=_device_subject(who.device_id))
        roles = sorted(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": u.id}))
        agent = _app_agent(request)
        insert(c, "event_log", dict(event_type="login", user_id=u.id, device_id=who.device_id, session_id=sid,
                                    payload=json.dumps({"app": agent})), returning=False)
    log.info("login: login=%r device=%s app=%r", u.login, who.device_id, agent)
    return {"token": token, "session_id": sid, "expires_in_hours": hours, "idle_minutes": idle,   # U17: for the app
            "user": {"id": u.id, "login": u.login, "display_name": u.display_name, "lang": u.lang}, "roles": roles}


@router.post("/logout", summary="Logout — ends the session and invalidates its token")
def logout(request: Request, who: Principal = Depends(principal)):
    if who.session_id is None:
        raise ApiError(403, "session_required", "Only a session token can log out")
    with request.app.state.db.begin() as c:
        end_session(c, who.session_id)
    return {"session_id": who.session_id, "ended": True}


@router.get("/me", summary="Who I am and which commands I may call")
def me(request: Request, who: Principal = Depends(principal)):
    from ..pickrules import uses_runs
    from . import warehouse_scope
    from .commands import allowed_commands
    out = {"device_id": who.device_id, "user_id": who.user_id, "session_id": who.session_id,
           "erp_system_id": who.erp_system_id,
           "roles": sorted(who.roles), "commands": allowed_commands(who.roles) if who.user_id else [],
           "ui_events": bool(getattr(request.app.state, "ui_events", False)),   # the app records its controls
           "server_commit": getattr(request.app.state, "commit", None),         # review v19 #2 A15
           "installation": installation(request.app.state.db),                  # Z107
           "step_item": True,           # review v22 A5: a step may say its item (step_item_id); an older server refuses it
           "told_settled": True}        # so does a drop (told_settled of drop_refused_step, capability review 419)
    if who.erp_system_id is not None:           # an ERP adapter checks its map of warehouses before it starts
        with request.app.state.db.connect() as c:
            out["warehouses"] = c.column(f"SELECT code FROM {S}.warehouse ORDER BY code")
    if who.user_id is not None:
        with request.app.state.db.connect() as c:
            u = dict(c.one(f"SELECT login, display_name, lang, prefs FROM {S}.app_user WHERE id = %(u)s",
                           {"u": who.user_id}))
            out["prefs"] = json.loads(u.pop("prefs") or "{}")   # own settings of the app (sounds, V-Z5)
            # receiving without a document makes sense only with a system whose documents are created in the warehouse: otherwise the tile does not hang
            if "receive_free" in out["commands"] and not c.scalar(
                    f"SELECT COUNT(*) FROM {S}.erp_system e WHERE {LOCAL_DOCS}"):
                out["commands"].remove("receive_free")
            # Z92: where goods received without a scanned place go (the app preselects it; another place can be scanned)
            out["receipt_locations"] = []
            # review v19 V11: a receipt location is preselected only when it is the only warehouse
            # B3.4: only the warehouses the person works in
            mine = warehouse_scope.allowed(c, who.user_id)
            out["warehouse_ids"] = [w for w in c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
                                    if mine is None or w in mine]
            if "receive_free" in out["commands"]:
                for wh in out["warehouse_ids"]:
                    loc = receipt_location_id(c, wh)
                    if loc is not None:
                        out["receipt_locations"].append({"warehouse_id": wh, "location_id": loc, "code": c.scalar(
                            f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": loc})})
            # Z93: shapes of labels printed outside Stowmesh — the scanner takes such a code as a tag, like TG…
            out["tag_patterns"] = [p.pattern for p in foreign_tag_patterns(c)]
            # B2 offline: limits of the queue of steps on the scanner — the strictest warehouse of the server
            whs = out["warehouse_ids"] or [None]
            out["offline"] = {"max_steps": min(int(setting(c, w, "offline_max_steps")) for w in whs),
                              "max_hours": min(int(setting(c, w, "offline_max_hours")) for w in whs)}
            # B4: Batch move as the strictest warehouse allows it; lending only where a warehouse lends (a loan made
            # before is still returned)
            out["batch_move"] = min((setting(c, w, "batch_move") for w in whs), key=BATCH_MOVE.index)
            if not any(setting(c, w, "loans_enabled") == "1" for w in whs):
                out["commands"] = [x for x in out["commands"] if x not in ("lend", "upsert_borrower")]
            # a run and a merge place make sense only in a warehouse that really builds runs; otherwise a run is just another
            # view of the same order and the tiles confuse (paper test 16.12.: "a run is just another way of picking")
            if not uses_runs(c):
                out["commands"] = [x for x in out["commands"] if x not in ("take_next_run", "merge_order")]
        out["user"] = u
    log.info("app: device=%s user=%s app=%r", who.device_id, who.user_id or "-",
             _app_agent(request))
    return out


class LangRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lang: str | None = Field(pattern=r"^[a-z]{2,3}$")      # ISO 639; null = language of the device


@router.put("/me/lang", summary="Language of the logged-in person (the app shows it on every device)")
def set_my_lang(body: LangRequest, request: Request, who: Principal = Depends(principal)):
    if who.session_id is None:
        raise ApiError(403, "session_required", "Only a logged-in person sets their language")
    with request.app.state.db.begin() as c:
        c.execute(f"UPDATE {S}.app_user SET lang = %(l)s WHERE id = %(u)s", {"l": body.lang, "u": who.user_id})
    return {"lang": body.lang}


SOUND_ID = r"^[a-z0-9_]{1,40}$"   # name of a sound from the app's catalogue; the server does not know the catalogue (sounds are in the app)


class SoundPrefs(BaseModel):
    """V-Z1…V-Z4: the error sound cannot be switched off; the others null = off."""
    model_config = ConfigDict(extra="forbid")
    error: str = Field(pattern=SOUND_ID)
    ok: str | None = Field(default=None, pattern=SOUND_ID)
    done: str | None = Field(default=None, pattern=SOUND_ID)
    attention: str | None = Field(default=None, pattern=SOUND_ID)
    vibrate: bool = True


class PrefsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sound: SoundPrefs | None = None


@router.put("/me/prefs", summary="Own settings of the app of the logged-in person (sounds; valid on every device)")
def set_my_prefs(body: PrefsRequest, request: Request, who: Principal = Depends(principal)):
    if who.session_id is None:
        raise ApiError(403, "session_required", "Only a logged-in person saves their settings")
    prefs = {"sound": body.sound.model_dump()} if body.sound else {}
    with request.app.state.db.begin() as c:
        c.execute(f"UPDATE {S}.app_user SET prefs = %(p)s WHERE id = %(u)s",
                  {"p": json.dumps(prefs, separators=(",", ":")), "u": who.user_id})
    return {"prefs": prefs}
