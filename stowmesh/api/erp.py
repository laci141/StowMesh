"""Message exchange with the ERP over HTTP: inbox (documents and confirmations from the ERP) and outbox (messages for the ERP).

The ERP adapter calls the API with a service account with the role integration whose token is bound to its ERP system
(python -m stowmesh.api service … --erp CODE): it sees and changes only messages of its system. The office and the supervisor
may view messages, finish a stuck inbox, return a dead or rejected message to the queue or
close it as resolved manually in the ERP (resolve).
The logic is in the domain (stowmesh/inbox.py, stowmesh/outbox.py); here is only the access check and the shape of requests.
"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import inbox, outbox
from ..core import S
from .auth import Principal, user
from .errors import ApiError
from .reads import MAX_LIMIT, page, row_out
from .warehouse_scope import check_message, message_filter, mine

router = APIRouter(prefix="/v1", tags=["ERP"])
WATCH = frozenset(("office", "supervisor"))


def adapter(who: Principal = Depends(user)) -> Principal:
    """ERP adapter: the role integration and a token bound to an ERP system."""
    if "integration" not in who.roles:
        raise ApiError(403, "forbidden", "Only the role integration may exchange messages with the ERP")
    if who.erp_system_id is None:
        raise ApiError(403, "erp_binding_required", "The adapter token is not bound to an ERP system (service --erp)")
    return who


def watcher(who: Principal = Depends(user)) -> Principal:
    """Viewing messages: the adapter (only its ERP system), the office and the supervisor (all)."""
    if not (who.roles & WATCH or ("integration" in who.roles and who.erp_system_id is not None)):
        raise ApiError(403, "forbidden", "ERP messages are seen by the ERP adapter, the office or the supervisor")
    return who


def _scope(who, erp_system_id):
    """The ERP system the query is limited to: the adapter always its own, the office optionally."""
    if who.roles & WATCH:
        return erp_system_id
    if erp_system_id is not None and erp_system_id != who.erp_system_id:
        raise ApiError(403, "forbidden", "The adapter sees only messages of its ERP system")
    return who.erp_system_id


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


# ------------------------------------------------------------------ inbox

class InboxMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_kind: str = Field(description="item | inbound_order | outbound_order | receipt_part")
    action: str = Field(description="upsert | cancel | ack | nack")
    erp_doc_id: str = Field(min_length=1, max_length=inbox.DOC_ID_MAX)
    erp_version: int = Field(ge=1, le=inbox.VERSION_MAX)
    payload: dict = Field(default_factory=dict)

    @field_validator("erp_version", mode="before")
    @classmethod
    def _not_bool(cls, v):          # review v17 V3: true is not version 1
        if isinstance(v, bool):
            raise ValueError("erp_version must be a whole number")
        return v


@router.post("/inbox", summary="A message from the ERP — stored and processed at once (a repeated delivery is harmless)")
def inbox_post(body: InboxMessage, request: Request, who: Principal = Depends(adapter)):
    return inbox.accept(request.app.state.db, who.ctx(None), erp_system_id=who.erp_system_id,
                        doc_kind=body.doc_kind, action=body.action, erp_doc_id=body.erp_doc_id,
                        erp_version=body.erp_version, payload=body.payload)


class Waiting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(ge=0, le=1_000_000, description="Documents the adapter cannot take over; 0 = nothing waits")
    since: datetime | None = Field(None, description="When the oldest of them was sent by the ERP")
    note: str | None = Field(None, max_length=500, description="Which one and why, for the office")

    @model_validator(mode="after")
    def _when(self):
        if self.count and (self.since is None or self.since.tzinfo is None):
            raise ValueError("since is needed, with a time zone")
        return self


@router.post("/inbox/waiting", summary="Adapter: documents of the ERP it cannot take over (each report replaces the last one)")
def inbox_waiting(body: Waiting, request: Request, who: Principal = Depends(adapter)):
    outbox.adapter_seen(request.app.state.db, who.erp_system_id)
    return outbox.report_waiting(request.app.state.db, who.erp_system_id, body.count, body.since, body.note)


INBOX_COLS = """m.id AS message_id, m.erp_system_id, m.doc_kind, m.action, m.erp_doc_id, m.erp_version, m.status,
       m.attempts, m.last_error, m.received_at, m.processed_at, m.line_results"""


def _inbox_row(r, payload=None):
    out = {**row_out(r), "line_results": _load(r.line_results)}
    if payload is not None:
        out["payload"] = _load(payload)
    return out


@router.get("/inbox", summary="Received messages from the ERP (state, kind, document)")
def inbox_list(request: Request, who: Principal = Depends(watcher), erp_system_id: int | None = None,
               status: str | None = None, doc_kind: str | None = None, erp_doc_id: str | None = None,
               after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p, where = {"after": after_id}, ["m.id > %(after)s"]
    for col, val in (("erp_system_id", _scope(who, erp_system_id)), ("status", status), ("doc_kind", doc_kind),
                     ("erp_doc_id", erp_doc_id)):
        if val is not None:
            where.append(f"m.{col} = %({col})s")
            p[col] = val
    if mine(request, who) is not None:           # B3.4: a message from the ERP has no warehouse — only for every one
        where.append("1 = 0")
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, INBOX_COLS, f"FROM {S}.inbox_message m WHERE {' AND '.join(where)}", p,
                         order="m.id", last="message_id", limit=limit)
    return {"rows": [_inbox_row(r) for r in rows], "next_after_id": nxt}


@router.get("/inbox/{message_id}", summary="One received message with its content and result")
def inbox_get(message_id: int, request: Request, who: Principal = Depends(watcher)):
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT {INBOX_COLS}, m.payload FROM {S}.inbox_message m WHERE m.id = %(id)s", {"id": message_id})
    if r is None or _scope(who, None) not in (None, r.erp_system_id) or mine(request, who) is not None:
        raise ApiError(404, "not_found", "Message {id} does not exist", id=message_id)
    return _inbox_row(r, r.payload)


@router.post("/inbox/process", summary="Finishes messages that stayed received without a result (after a server crash)")
def inbox_process(request: Request, who: Principal = Depends(watcher)):
    """The adapter finishes only messages of its ERP system (K12), the office and the supervisor all."""
    return {"processed": inbox.process_pending(request.app.state.db, who.ctx(None),
                                               erp_system_id=_scope(who, None))}


# ------------------------------------------------------------------ outbox

class Fetch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(50, ge=1, le=500)
    types: list[str] | None = Field(None, max_length=50, description="Only these message types (e.g. pick.confirmed)")
    lease_s: int = Field(outbox.LEASE, ge=0, le=3600, description="Until you confirm, the message is not handed out again")


class Lease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    lease_token: str = Field(min_length=1, max_length=32, description="lease_token of the message from fetch")


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Lease] = Field(min_length=1, max_length=1000)


class Nack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=1, max_length=32, description="lease_token of the message from fetch")
    error: str = Field(min_length=1, max_length=2000)
    retry: bool = Field(True, description="true = try later, false = the ERP rejects the message (rejected)")


@router.post("/outbox/fetch", summary="Picking up messages for the ERP (a lease; confirm with ack)")
def outbox_fetch(body: Fetch, request: Request, who: Principal = Depends(adapter)):
    outbox.adapter_seen(request.app.state.db, who.erp_system_id)
    r = outbox.fetch(request.app.state.db, who.erp_system_id, limit=body.limit, types=body.types, lease=body.lease_s)
    return {**r, "messages": [row_out(m) | {"payload": m["payload"]} for m in r["messages"]]}


@router.post("/outbox/ack", summary="The ERP processed the messages")
def outbox_ack(body: Ack, request: Request, who: Principal = Depends(adapter)):
    return outbox.ack(request.app.state.db, who.erp_system_id, [m.model_dump() for m in body.messages])


class Defer(Ack):
    delay_s: int = Field(outbox.LEASE, ge=0, le=3600, description="When the messages are handed out again")


@router.post("/outbox/defer", summary="The ERP has not processed the messages yet — a longer lease, not counted as an attempt")
def outbox_defer(body: Defer, request: Request, who: Principal = Depends(adapter)):
    return outbox.defer(request.app.state.db, who.erp_system_id, [m.model_dump() for m in body.messages], body.delay_s)


@router.post("/outbox/{message_id}/nack", summary="The ERP did not process the message (try later or rejected)")
def outbox_nack(message_id: int, body: Nack, request: Request, who: Principal = Depends(adapter)):
    return outbox.nack(request.app.state.db, who.erp_system_id, message_id, body.error, lease_token=body.lease_token,
                       retry=body.retry, ctx=who.ctx(None))


@router.post("/outbox/{message_id}/requeue", summary="Returns a dead or rejected message to the queue")
def outbox_requeue(message_id: int, request: Request, who: Principal = Depends(user)):
    if not who.roles & WATCH:
        raise ApiError(403, "forbidden", "Only the office or the supervisor may return a message to the queue")
    with request.app.state.db.connect() as c:
        check_message(c, request, who, message_id)
    return outbox.requeue(request.app.state.db, None, message_id)


class Resolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=500, description="What was done manually in the ERP")


@router.post("/outbox/{message_id}/resolve",
             summary="The office resolved a rejected or dead message manually in the ERP — releases further messages of the document")
def outbox_resolve(message_id: int, body: Resolve, request: Request, who: Principal = Depends(user)):
    if not who.roles & WATCH:
        raise ApiError(403, "forbidden", "Only the office or the supervisor may resolve a message")
    with request.app.state.db.connect() as c:
        check_message(c, request, who, message_id)
    return outbox.resolve(request.app.state.db, message_id, body.note, user_id=who.user_id)


class Settle(Resolve):
    idempotency_key: str | None = Field(None, max_length=100, description="The key of the message from fetch: after a restore "
                                        "of the database its number may belong to another message; needed for a receipt part")


@router.post("/outbox/{message_id}/settle",
             summary="Adapter: the ERP settled a rejected message itself meanwhile (own repeating in the ERP) — closes it")
def outbox_settle(message_id: int, body: Settle, request: Request, who: Principal = Depends(adapter)):
    return outbox.settle(request.app.state.db, who.erp_system_id, message_id, body.note, user_id=who.user_id,
                         key=body.idempotency_key, ctx=who.ctx(None))


@router.get("/outbox", summary="Messages for the ERP (state, type) — an overview, does not hand them out")
def outbox_list(request: Request, who: Principal = Depends(watcher), erp_system_id: int | None = None,
                status: str | None = None, message_type: str | None = None,
                after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p, where = {"after": after_id}, ["m.id > %(after)s"]
    for col, val in (("erp_system_id", _scope(who, erp_system_id)), ("status", status),
                     ("message_type", message_type)):
        if val is not None:
            where.append(f"m.{col} = %({col})s")
            p[col] = val
    if cond := message_filter(request, who, p):
        where.append(cond)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, """m.id AS message_id, m.erp_system_id, m.message_type, m.aggregate_kind, m.aggregate_id,
       m.seq, m.status, m.attempts, m.next_attempt_at, m.last_error, m.created_at, m.payload""",
                         f"FROM {S}.outbox_message m WHERE {' AND '.join(where)}", p,
                         order="m.id", last="message_id", limit=limit)
    return {"rows": [row_out(r) | {"payload": _load(r.payload)} for r in rows], "next_after_id": nxt}
