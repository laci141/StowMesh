"""Record of the app's controls: what a person did on the scanner (screens, scans, taps, back, errors, server answers
with duration). A basis for finding places where work gets stuck and for improving screens — not for the warehouse work.

The app records events on the device and sends them in batches (POST /v1/ui-events) when it talks to the server
anyway. Recorded only with ui_events switched on (STOWMESH_UI_EVENTS=1): people must know about the record beforehand.
A switched-off server accepts a batch without writing and answers enabled=false — the app then stops recording.

Time: occurred_at = device time shifted by the difference between the device and server clocks at the moment of sending (clock_skew_ms),
so that it can be compared with stock movements. Who: the session (work_session) from the event, if it belongs to this device — events
from before a logout are thus attributed to whoever did them, even if the next person sends them.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..core import S, in_list
from .auth import Principal, principal
from .errors import ApiError

router = APIRouter(prefix="/v1", tags=["auth"])

MAX_EVENTS = 500            # events in one batch
MAX_PAYLOAD = 2000          # characters of the JSON of one event
CHUNK = 100                 # rows in one INSERT (SQL Server: at most 2,100 parameters)
FUTURE_MS = 60_000          # an event may be at most this much "after" sending the batch (device clocks drift)
PAST = timedelta(days=30)   # older events (a device long without network) are no longer asked for


class UiEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    r: str = Field(pattern=r"^[0-9a-f]{8,32}$", description="A run of the app (a random id at startup)")
    n: int = Field(ge=0, le=2**31 - 1, description="Order of the event in the run")
    t: int = Field(ge=0, description="Time on the device (ms since 1970, UTC)")
    w: int | None = Field(None, ge=1, description="Session of the logged-in person (session_id), if they were logged in")
    s: str | None = Field(None, max_length=60, description="Screen")
    k: Literal["app", "screen", "back", "tap", "scan", "api", "error", "msg"]
    d: dict = Field(default_factory=dict, description="Details of the event")


class UiEventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent: int = Field(ge=0, description="Time of sending the batch on the device (ms since 1970, UTC)")
    events: list[UiEvent] = Field(max_length=MAX_EVENTS)


def ui_events_enabled(request: Request) -> bool:
    return bool(getattr(request.app.state, "ui_events", False))


KEEP_DAYS = 30              # STOWMESH_UI_EVENTS_DAYS: stored events older than this are deleted (review v17 B3)
PURGE_EVERY = timedelta(hours=1)


def purge(db, days=KEEP_DAYS):
    """Deletes the record older than [days] (by occurred_at); returns how many rows. Runs at the start of the API, at
    most hourly with a batch, and from cron: python -m stowmesh.api purge-ui-events."""
    with db.begin() as c:
        return c.execute(f"DELETE FROM {S}.ui_event WHERE occurred_at < %(t)s",
                         {"t": datetime.now(timezone.utc) - timedelta(days=days)})


def _purge_due(request):
    st = request.app.state
    now = datetime.now(timezone.utc)
    if now - getattr(st, "ui_events_purged", datetime.min.replace(tzinfo=timezone.utc)) >= PURGE_EVERY:
        st.ui_events_purged = now
        purge(st.db, getattr(st, "ui_events_days", KEEP_DAYS))


def _ms(dt):
    return int(dt.timestamp() * 1000)


SECRET_SCREENS = {"LoginScreen", "ConnectScreen"}
_TRAILING_DIGITS = re.compile(r"\.\d+$")
_DIGIT = re.compile(r"\d")
_NEW_PIN = re.compile(r"^/v1/users/[^/]+/pin$")


def hide_secret(screen, kind, d):
    """No PIN is stored, also from apps before 0.2.0+37 that sent it (pilot 18.12.): a tap on the login or connect screen
    keeps only which kind of key it was — no digit in the key ("login.key.7" → "login.key") or the text, no place of the
    finger; a new PIN of a user is stored without the body of the call and without the digits of its message."""
    if kind == "api" and isinstance(d.get("p"), str) and _NEW_PIN.match(d["p"]):
        return {k: v for k, v in d.items() if k != "body"}
    if kind == "msg" and screen == "UsersScreen" and "PIN" in str(d.get("text", "")):
        return {**d, "text": re.sub(r"\d+", "•", d["text"])}
    if screen not in SECRET_SCREENS or kind != "tap":
        return d
    out = {}
    for k, v in d.items():
        if k in ("x", "y"):
            continue
        if k == "key" and isinstance(v, str):
            v = _TRAILING_DIGITS.sub("", v)
        elif k in ("label", "tip") and isinstance(v, str) and _DIGIT.search(v):
            v = "•"
        out[k] = v
    return out


@router.post("/ui-events", summary="A batch of the record of the app's controls (a repeated sending is written once)")
def ui_events(body: UiEventBatch, request: Request, who: Principal = Depends(principal)):
    if who.erp_system_id is not None:
        raise ApiError(403, "erp_adapter", "An ERP adapter token does not send a record of the app's controls")
    _purge_due(request)
    if not ui_events_enabled(request):
        return {"accepted": 0, "enabled": False}
    now = datetime.now(timezone.utc)
    skew = _ms(now) - body.sent
    for e in body.events:
        if e.t > body.sent + FUTURE_MS or e.t < body.sent - PAST.total_seconds() * 1000:
            raise ApiError(422, "invalid_request", "Event {r}/{n}: time outside the batch", r=e.r, n=e.n)
        if len(json.dumps(e.d, ensure_ascii=False)) > MAX_PAYLOAD:
            raise ApiError(422, "invalid_request", "Event {r}/{n}: details over {max} characters", r=e.r, n=e.n, max=MAX_PAYLOAD)
    accepted = 0
    with request.app.state.db.begin() as c:
        p = {"d": who.device_id}
        sessions = {e.w for e in body.events if e.w is not None}
        users = {r.id: r.user_id for r in c.all(
            f"SELECT id, user_id FROM {S}.work_session WHERE device_id = %(d)s AND id IN ({in_list('w', sessions, p)})",
            p)} if sessions else {}
        seen = set()
        for run in {e.r for e in body.events}:
            q = {"d": who.device_id, "r": run}
            seen |= {(run, n) for n in c.column(
                f"SELECT seq FROM {S}.ui_event WHERE device_id = %(d)s AND run_id = %(r)s "
                f"AND seq IN ({in_list('n', sorted({e.n for e in body.events if e.r == run}), q)})", q)}
        rows = []
        for e in body.events:
            if (e.r, e.n) in seen:
                continue
            seen.add((e.r, e.n))
            user = users.get(e.w)
            rows.append(dict(device_id=who.device_id, user_id=user, session_id=e.w if user is not None else None,
                             run_id=e.r, seq=e.n, clock_skew_ms=skew, screen=e.s, kind=e.k,
                             occurred_at=datetime.fromtimestamp((e.t + skew) / 1000, timezone.utc),
                             payload=json.dumps(hide_secret(e.s, e.k, e.d), ensure_ascii=False)))
        cols = list(rows[0]) if rows else []
        for i in range(0, len(rows), CHUNK):
            part, q = rows[i:i + CHUNK], {}
            values = []
            for k, row in enumerate(part):
                for col in cols:
                    q[f"{col}_{k}"] = row[col]
                values.append("(" + ", ".join(f"%({col}_{k})s" for col in cols) + ")")
            c.execute(f"INSERT INTO {S}.ui_event ({', '.join(cols)}) VALUES {', '.join(values)}", q)
            accepted += len(part)
    return {"accepted": accepted, "enabled": True}
