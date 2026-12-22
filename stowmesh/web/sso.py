"""Single sign-on to the web from another system (docs/web-sso.md): a one-time JWT HS256 pass.

Without STOWMESH_SSO_SECRET and STOWMESH_SSO_ISSUER it is off (/web/sso returns the sign-in form with an explanation).
"""
import base64
import binascii
import hashlib
import hmac
import json
import re
import time

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..core import S, insert
from ..db import MS, MY, PG, DatabaseError, is_unique_violation
from ..i18n import Msg
from ..api import auth as A
from . import WEB_ROLES, client_ip, logged_in, open_web_session, refuse, render, router, safe_next

AUDIENCE = "stowmesh"
SKEW = 30           # s — clock difference between the servers
MAX_LIFE = 120      # s — exp − iat
KEEP_HOURS = 24     # used jti are deleted after a day (the pass expired long before)
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}")
_JTI = re.compile(r"[A-Za-z0-9_-]{16,128}")


class PassError(Exception):
    """The pass is not valid; args[0] = the reason for event_log (bad_format, bad_signature, expired …)."""


def _b64(part):
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError):
        raise PassError("bad_format") from None


def _json(part):
    try:
        value = json.loads(_b64(part))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PassError("bad_format") from None
    if not isinstance(value, dict):
        raise PassError("bad_format")
    return value


def _int(claims, name):
    v = claims.get(name)
    if isinstance(v, bool) or not isinstance(v, int):
        raise PassError(f"bad_{name}")
    return v


def verify_pass(token, secret, issuer, now=None):
    """Claims of the pass after checking the signature, iss, aud, iat/exp, sub and the form of jti; else PassError."""
    parts = token.split(".") if isinstance(token, str) and len(token) <= 4096 else []
    if len(parts) != 3 or not all(parts):
        raise PassError("bad_format")
    if _json(parts[0]).get("alg") != "HS256":
        raise PassError("bad_alg")
    want = hmac.new(secret.encode(), f"{parts[0]}.{parts[1]}".encode("ascii", "replace"), hashlib.sha256).digest()
    if not hmac.compare_digest(want, _b64(parts[2])):
        raise PassError("bad_signature")
    claims = _json(parts[1])
    if claims.get("iss") != issuer:
        raise PassError("bad_issuer")
    aud = claims.get("aud")
    if not (aud == AUDIENCE or (isinstance(aud, list) and AUDIENCE in aud)):
        raise PassError("bad_audience")
    now = time.time() if now is None else now
    iat, exp = _int(claims, "iat"), _int(claims, "exp")
    if exp <= iat or exp - iat > MAX_LIFE:
        raise PassError("bad_lifetime")
    if iat > now + SKEW:
        raise PassError("not_yet_valid")
    if exp + SKEW < now:
        raise PassError("expired")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not _EMAIL.fullmatch(sub.strip()):
        raise PassError("bad_subject")
    if not isinstance(claims.get("jti"), str) or not _JTI.fullmatch(claims["jti"]):
        raise PassError("bad_jti")
    return claims


KEEP = {PG: "now() - make_interval(hours => %(h)s)", MS: "DATEADD(hour, -%(h)s, SYSDATETIMEOFFSET())",
        MY: "NOW(6) - INTERVAL %(h)s HOUR"}


def _use_jti(db, jti, issuer):
    """Writes the jti; False = the pass was already used once."""
    try:
        with db.begin() as c:
            c.execute(f"DELETE FROM {S}.sso_pass WHERE used_at < {KEEP[c.dialect]}",
                      {"h": KEEP_HOURS})
            insert(c, "sso_pass", dict(jti=jti, issuer=issuer), returning=False)
    except DatabaseError as e:
        if is_unique_violation(e):
            return False
        raise
    return True


def _sso_login(request, token):
    """(session token, None) or (None, error text)."""
    cfg, db = request.app.state.web, request.app.state.db
    if not (cfg.sso_secret and cfg.sso_issuer):
        return None, Msg("Single sign-on is not switched on on this server. Sign in with your name and PIN.")
    ip = client_ip(request)
    source, subject = f"ip:{ip}", f"sso:{ip}"
    if A._take_attempt(db, None, None, subject=subject, source=source, kind="web") is not None:
        return None, Msg("Too many failed sign-ins — try again in {n} minutes.", n=A.PIN_LOCK_MINUTES)
    try:
        claims = verify_pass(token, cfg.sso_secret, cfg.sso_issuer)
    except PassError as e:
        refuse(request, None, e.args[0], {"via": "sso", "issuer": cfg.sso_issuer})
        return None, Msg("Sign-in failed (the link is not valid or it expired). Try again.")
    email = claims["sub"].strip().lower()
    extra = {"via": "sso", "issuer": cfg.sso_issuer, "sub": email}
    if not _use_jti(db, claims["jti"], cfg.sso_issuer):
        refuse(request, None, "reused", extra)
        return None, Msg("This sign-in link was already used. Try again.")
    with db.connect() as c:
        u = c.one(f"SELECT id, login FROM {S}.app_user WHERE email = %(e)s AND is_active = %(y)s",
                  {"e": email, "y": True})
        roles = set(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": u.id})) if u else set()
    if u is None:
        refuse(request, None, "no_user", extra)
        return None, Msg("There is no active user for {email} in the warehouse. Ask the warehouse administrator "
                         "for access.", email=email)
    if not roles & WEB_ROLES:
        refuse(request, u.id, "no_role", extra)
        return None, Msg("Only the office and the warehouse supervisor may use the warehouse web.")
    with db.begin() as c:
        A.forgive_attempt(c, None, source, subject=subject)
    return open_web_session(request, u.id, u.login, "sso", extra={"issuer": cfg.sso_issuer}), None


@router.get("/sso")
async def sso(request: Request, token: str = "", next: str = "/web/"):
    session, error = await run_in_threadpool(_sso_login, request, token)
    if error:
        return render(request, "login.html", 401, next=safe_next(next), sso=request.app.state.web, error=error)
    return logged_in(request, session, next)
