"""Messages from the ERP (inbox, Z28): receiving, processing through domain commands and the result for the ERP.

accept() stores the message and processes it at once. The key (ERP system, document kind, document, version) makes a repeated
delivery harmless: the same message returns the stored result, the same key with another content is the error message_conflict.
A cancellation is a new version of the same document (R2). A version older than the one already applied is not processed (superseded).

Processing runs through run() with a step ID derived from the message id — if the process crashes between the command and
writing the result, a repeated delivery does not repeat the command, it only writes the result. After a receipt or order is applied
order.ack with the result by lines goes to the outbox (R3); a refusal without a document in the warehouse the ERP sees in the answer and in the message state.

Kinds of messages (doc_kind / action, payload):
  item / upsert            {sku, name, uom?, weight_kg?, volume_l?, tag_tracked?, is_active?, barcodes?}; erp_doc_id = code in the ERP
  inbound_order / upsert   {warehouse_code | warehouse_id, erp_doc_no, kind?, hold_on_receipt?, lines: [{erp_line_id, item_code, qty}]}
  outbound_order / upsert  {warehouse_code | warehouse_id, erp_doc_no, kind?, priority?, customer_ref?, ship_to?,
                            carrier_code?, channel?, due_at?, attrs?, lines: […]} — an existing one = a new version
  outbound_order / cancel  {reason?}
  receipt_part / ack|nack  {reason (with nack)}; erp_doc_id = id of the receipt part (part_id) and version = number of the sending
                           (send_no) from the message receipt.progress; an answer to an older sending = superseded (K25)
"""
import json
import logging
import re
import uuid
from datetime import datetime

from .core import NOW, S, Ctx, DomainError, Msg, bad_text, emit, insert, lock, normalize_code, own_master
from .db import DatabaseError, IntegrityError, is_data_error
from .domain import run

log = logging.getLogger("stowmesh.inbox")

KINDS = {("item", "upsert"), ("inbound_order", "upsert"), ("inbound_order", "cancel"), ("outbound_order", "upsert"),
         ("outbound_order", "cancel"), ("receipt_part", "ack"), ("receipt_part", "nack")}
STEP_NS = uuid.UUID("7d0c3e52-6f53-4a8e-9a43-3f5b8e1c2a10")
MAX_ATTEMPTS = 5                      # failed: how many times process_pending tries a message; then the office solves it
TRANSIENT = {"concurrent_change"}     # a race, not a data error — the message is repeated (K2)
DOC_ID_MAX, VERSION_MAX = 64, 2147483647   # inbox_message.erp_doc_id VARCHAR(64), erp_version INTEGER
MAX_LINES = 1000


def _canon(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


def _stored(m):
    out = {"message_id": m.id, "status": m.status, "erp_version": m.erp_version}
    if m.line_results is not None:
        out["result"] = _load(m.line_results)
    return out


def accept(db, ctx, *, erp_system_id, doc_kind, action, erp_doc_id, erp_version, payload):
    """Stores and processes a message from the ERP; returns {message_id, status, result} (status applied/rejected/superseded,
    with a transient error failed — the same delivery processes it again)."""
    if (doc_kind, action) not in KINDS:
        raise DomainError("bad_kind", "Unknown message kind {kind}/{action}", kind=doc_kind, action=action)
    erp_doc_id = str(erp_doc_id).strip()
    try:
        v = _int(erp_version, "erp_version")
    except DomainError:
        raise DomainError("bad_kind", "A message needs erp_doc_id and a version >= 1") from None
    if doc_kind == "item":
        erp_doc_id = normalize_code(erp_doc_id)       # an item code is paired normalized (orders.map_item)
    if not erp_doc_id or v < 1:
        raise DomainError("bad_kind", "A message needs erp_doc_id and a version >= 1")
    if len(erp_doc_id) > DOC_ID_MAX or v > VERSION_MAX:     # an envelope outside the column = a permanent data error, not 500 (K2)
        raise DomainError("bad_payload", "erp_doc_id at most {n} characters, version at most {v}", n=DOC_ID_MAX, v=VERSION_MAX)
    problem = bad_text(erp_doc_id) or bad_text(payload)    # M12, U3: NUL and a lone half of a UTF-16 pair
    if problem:            # Q6, S4: the same code and text as InputGuard and commands (with and without escape)
        raise DomainError("invalid_value", problem)
    body = _canon(payload or {})
    key = {"e": erp_system_id, "k": doc_kind, "d": erp_doc_id, "v": v}
    try:
        with db.begin() as c:
            insert(c, "inbox_message", dict(erp_system_id=erp_system_id, doc_kind=doc_kind, action=action,
                                            erp_doc_id=erp_doc_id, erp_version=v, payload=body), returning=False)
    except IntegrityError:
        pass                                    # repeated delivery (or concurrent) — the stored message decides
    with db.connect() as c:
        m = c.one(f"SELECT * FROM {S}.inbox_message WHERE erp_system_id = %(e)s AND doc_kind = %(k)s "
                  "AND erp_doc_id = %(d)s AND erp_version = %(v)s", key)
    if m is None:
        raise DomainError("not_found", "ERP system {id} does not exist", id=erp_system_id)
    if m.action != action or _canon(_load(m.payload)) != body:
        raise DomainError("message_conflict", "Message {kind} {doc} v{v} already came with another content", kind=doc_kind,
                          doc=erp_doc_id, v=v)
    if m.status not in ("received", "failed"):
        return {**_stored(m), "replayed": True}
    return _process(db, ctx, m)


def process_pending(db, ctx, limit=100, erp_system_id=None):
    """Finishes messages in state received (a server crash during processing) and failed (a transient error) that have not
    used up MAX_ATTEMPTS attempts yet; erp_system_id = only messages of that ERP system. An error of one message does not stop
    the others (K2)."""
    p, erp = {"n": MAX_ATTEMPTS}, ""
    if erp_system_id is not None:
        p["e"], erp = erp_system_id, "AND erp_system_id = %(e)s "
    with db.connect() as c:
        ids = c.column(f"SELECT id FROM {S}.inbox_message WHERE status IN ('received', 'failed') "
                       f"AND attempts < %(n)s {erp}ORDER BY id", p)[:limit]
    out = []
    for mid in ids:
        try:
            with db.connect() as c:
                m = c.one(f"SELECT * FROM {S}.inbox_message WHERE id = %(id)s AND status IN ('received', 'failed')",
                          {"id": mid})
            if m is not None:
                out.append(_process(db, ctx, m))
        except Exception:  # noqa: BLE001 — the result could not be written (e.g. a DB outage); the message stays for later
            log.exception("inbox: message %s could not be processed", mid)
    return out


# ------------------------------------------------------------------ spracovanie

def _process(db, ctx, m):
    payload = _load(m.payload)
    step_ctx = Ctx(user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                   client_step_id=uuid.uuid5(STEP_NS, f"inbox:{m.id}"), inbox=True)
    with db.connect() as c:
        newer = c.scalar(f"SELECT MAX(erp_version) FROM {S}.inbox_message WHERE erp_system_id = %(e)s "
                         "AND doc_kind = %(k)s AND erp_doc_id = %(d)s AND status = 'applied'",
                         {"e": m.erp_system_id, "k": m.doc_kind, "d": m.erp_doc_id})
        # the step of this message already ran (a crash before the result) — its stored result is the answer (V2)
        ran = c.scalar(f"SELECT COUNT(*) FROM {S}.client_command WHERE step_scope = 0 AND client_step_id = %(s)s "
                       "AND final = %(t)s", {"s": step_ctx.client_step_id, "t": True})
    if newer is not None and newer > m.erp_version and m.doc_kind != "receipt_part" and not ran:
        return _finish(db, m, "superseded", {"current_version": newer})
    try:
        if not isinstance(payload, dict):
            raise DomainError("bad_payload", "The content of a message must be a JSON object")
        status, result, ack = HANDLERS[m.doc_kind](db, step_ctx, m, payload)
    except DomainError as e:
        if e.code in TRANSIENT:
            return _fail(db, m, e.code, str(e))
        return _finish(db, m, "rejected", {"error": e.code, "message": str(e), **({"data": e.data} if e.data else {})})
    except DatabaseError as e:
        if not is_data_error(e):
            log.warning("inbox: message %s — database error: %s", m.id, e)    # M22: DB text only into the server log
            return _fail(db, m, "database", "database error (details in the server log)")
        log.warning("inbox: message %s violates a database constraint: %s", m.id, e)
        return _finish(db, m, "rejected", {"error": "bad_payload",
                                           "message": "The data of the message breaks the rules of the warehouse (range, length, reference)"})
    except Exception as e:  # noqa: BLE001 — an unknown error: the message is tried again, other messages go on (K2)
        log.exception("inbox: message %s failed", m.id)
        return _fail(db, m, "internal", "internal error (details in the server log)")
    return _finish(db, m, status, result, ack)


def _fail(db, m, code, detail):
    """A transient error: the message stays for a repeat (process_pending or a new delivery), at most MAX_ATTEMPTS."""
    with db.begin() as c:
        c.execute(f"UPDATE {S}.inbox_message SET status = 'failed', attempts = attempts + 1, last_error = %(e)s "
                  "WHERE id = %(id)s AND status IN ('received', 'failed')", {"e": f"{code}: {detail}"[:2000], "id": m.id})
        n = c.scalar(f"SELECT attempts FROM {S}.inbox_message WHERE id = %(id)s", {"id": m.id})
    return {"message_id": m.id, "status": "failed", "erp_version": m.erp_version, "attempts": n,
            "result": {"error": code, "message": "The message could not be processed, it will be tried again"}}


def _need(p, key):
    v = p.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise DomainError("bad_payload", "{key} is missing in the message", key=key)
    return v


def _int(v, what):
    """A whole number from JSON: an integer, a float without a fraction or a text of ASCII digits — never true/false
    and never a number with a fraction (int() made 1 of true and of 1.9; review v17 V3)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, str) and re.fullmatch(r"[+-]?[0-9]{1,18}", v.strip()):
        return int(v.strip())
    raise DomainError("bad_payload", "{what} must be a whole number ({v})", what=what, v=repr(v))


def _bool(p, key, default):
    """M18: strict yes/no — bool("false") would be True."""
    v = p.get(key, default)
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0"):
        return v.strip().lower() in ("true", "1")
    raise DomainError("bad_payload", "{key} must be true or false ({v})", key=key, v=repr(v))


def _barcodes(v):
    """M18: a list of texts or nothing — another shape is an error of the message (rejected), not an attempt to repeat."""
    if v is None:
        return None
    if not isinstance(v, list) or not all(isinstance(b, (str, int)) and not isinstance(b, bool) for b in v):
        raise DomainError("bad_payload", "barcodes must be a list of codes ({v})", v=repr(v))
    return [str(b) for b in v]


def _ack_in_step(m, table, order_id=None, when=None):
    """order.ack of an applied document written in the transaction of its domain step (review v17 V2): the lines are
    exactly those of this version and the message goes to the outbox before any later version can change the document.
    The lines stay in the stored result of the step, so a repeat after a crash answers with the same ones."""
    def write(c, r):
        if when is not None and not when(r):
            return r
        oid = order_id if order_id is not None else r["order_id"]
        order = lock(c, table, oid, Msg("Document"))
        lines = [dict(x) for x in c.all(f"SELECT id AS line_id, erp_line_id, erp_item_code, status, error_text "
                                        f"FROM {S}.{table.replace('order', 'line')} "
                                        "WHERE order_id = %(o)s ORDER BY line_no", {"o": oid})]
        emit(c, order.erp_system_id, "order.ack", table, oid,
             {"erp_doc_id": order.erp_doc_id, "erp_version": m.erp_version, "inbox_id": m.id, "lines": lines})
        return {**r, "lines": lines}
    return write


def _finish(db, m, status, result, ack=None):
    """Result of a message. order.ack of an applied document went out in its step (_ack_in_step, result with lines);
    a step committed by an older server without it gets order.ack here."""
    with db.begin() as c:
        cur = lock(c, "inbox_message", m.id, Msg("Message"))      # concurrent deliveries write the result one by one (K25)
        if cur.status not in ("received", "failed"):        # a concurrent delivery already wrote the result
            return {**_stored(c.one(f"SELECT * FROM {S}.inbox_message WHERE id = %(id)s", {"id": m.id})),
                    "replayed": True}
        if ack is not None and "lines" not in result:
            table, order_id = ack
            order = lock(c, table, order_id, Msg("Document"))
            lines = c.all(f"SELECT id AS line_id, erp_line_id, erp_item_code, status, error_text "
                          f"FROM {S}.{table.replace('order', 'line')} "
                          "WHERE order_id = %(o)s ORDER BY line_no", {"o": order_id})
            result = {**result, "lines": [dict(r) for r in lines]}
            emit(c, order.erp_system_id, "order.ack", table, order_id,
                 {"erp_doc_id": order.erp_doc_id, "erp_version": m.erp_version, "inbox_id": m.id, "lines": result["lines"]})
        c.execute(f"UPDATE {S}.inbox_message SET status = %(s)s, line_results = %(r)s, processed_at = {NOW[c.dialect]} "
                  "WHERE id = %(id)s", {"s": status, "r": _canon(result), "id": m.id})
    return {"message_id": m.id, "status": status, "erp_version": m.erp_version, "result": _load(_canon(result))}


def _warehouse(db, payload):
    """The warehouse of a document: warehouse_id (a positive whole number) or warehouse_code; when both come, they must
    name the same warehouse (review v17 V3)."""
    wid, code = payload.get("warehouse_id"), payload.get("warehouse_code")
    if wid is not None:
        wid = _int(wid, "warehouse_id")
        if wid < 1:
            raise DomainError("bad_payload", "{what} must be a whole number ({v})", what="warehouse_id", v=repr(wid))
    code = None if code is None or not str(code).strip() else str(code).strip()
    if wid is None and code is None:
        _need(payload, "warehouse_code")
    with db.connect() as c:
        if code is None:
            return wid
        wh = c.scalar(f"SELECT id FROM {S}.warehouse WHERE code = %(c)s", {"c": code})
    if wh is None:
        raise DomainError("not_found", "Warehouse {code} does not exist", code=code)
    if wid is not None and wid != wh:
        raise DomainError("bad_payload", "warehouse_id {id} and warehouse_code {code} are not the same warehouse",
                          id=wid, code=code)
    return wh


def _lines(payload):
    lines = _need(payload, "lines")
    if not isinstance(lines, list):
        raise DomainError("bad_payload", "lines must be a list of lines")
    if len(lines) > MAX_LINES:              # M22: like commands through the API; SQL Server takes at most 2,100 parameters of a query
        raise DomainError("bad_payload", "The document has {n} lines, at most {max}", n=len(lines), max=MAX_LINES)
    out = []
    for ln in lines:
        if isinstance(ln, dict):
            ln = (ln.get("erp_line_id"), ln.get("item_code"), ln.get("qty"))
        if not isinstance(ln, (list, tuple)) or len(ln) != 3 or any(x is None for x in ln):
            raise DomainError("bad_payload", "Line {line} needs erp_line_id, item_code and qty", line=repr(ln))
        out.append(tuple(str(x) for x in ln))
    return out


def _line_notes(payload):
    """P1.4: notes of lines {erp_line_id: text} from line objects with the key note; when no line has it,
    the adapter does not send notes (None — a new version does not change them)."""
    lines = [ln for ln in payload.get("lines") or [] if isinstance(ln, dict)]
    if not any("note" in ln for ln in lines):
        return {}
    return {"line_notes": {str(ln.get("erp_line_id")): ln.get("note") for ln in lines if ln.get("note") is not None}}


def _head(p):
    """Fields of the order header for the picking rules (docs/behaviour.md 3.5): customer, address, carrier, channel,
    dispatch time (ISO 8601 with a time zone) and attrs — anything else the warehouse needs in its rules."""
    out = {k: p[k] for k in ("customer_ref", "ship_to", "carrier_code", "channel", "attrs", "note")
           if p.get(k) is not None}
    out.update(_line_notes(p))
    if p.get("due_at") is not None:
        try:
            due = datetime.fromisoformat(str(p["due_at"]))
        except ValueError:
            raise DomainError("bad_payload", "due_at {v} is not an ISO 8601 time", v=repr(p["due_at"])) from None
        if due.tzinfo is None:
            raise DomainError("bad_payload", "due_at needs a time zone (e.g. 2026-12-05T15:00:00+01:00)")
        out["due_at"] = due
    return out


def _existing(db, table, m, ctx):
    """The document in the warehouse; None also when a step of this message created it and the process crashed before writing
    the result — processing then repeats the same create_* and run() returns the stored result (K3)."""
    with db.connect() as c:
        if c.scalar(f"SELECT command FROM {S}.client_command WHERE step_scope = 0 AND client_step_id = %(s)s",
                    {"s": ctx.client_step_id}) == f"create_{table}":
            return None
        return c.one(f"SELECT id, erp_version FROM {S}.{table} WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s",
                     {"e": m.erp_system_id, "d": m.erp_doc_id})


def _item(db, ctx, m, p):
    with db.connect() as c:
        if own_master(c, m.erp_system_id):       # Z84: Stowmesh took over the master data — the source no longer overwrites it
            raise DomainError("erp_owner", "Items of this system are kept by Stowmesh — the item message is not applied")
    r = run(db, ctx, "upsert_item", erp_system_id=m.erp_system_id, erp_code=m.erp_doc_id, sku=_need(p, "sku"),
            name=_need(p, "name"), uom=p.get("uom", "ks"), weight_kg=p.get("weight_kg"), volume_l=p.get("volume_l"),
            tag_tracked=_bool(p, "tag_tracked", False), is_active=_bool(p, "is_active", True),
            barcodes=_barcodes(p.get("barcodes")), fragile=_bool(p, "fragile", None),
            category=p.get("category"), min_qty=p.get("min_qty"), names=p.get("names"),
            other_codes=p.get("other_codes"), erp_version=m.erp_version)
    return ("superseded" if r.get("stale") else "applied"), r, None


def _inbound(db, ctx, m, p):
    old = _existing(db, "inbound_order", m, ctx)
    if m.action == "cancel":
        raise DomainError("unsupported", "The warehouse does not support a receipt cancellation from the ERP yet — the office solves it")
    if old is not None:
        if old.erp_version > m.erp_version:
            return "superseded", {"order_id": old.id, "current_version": old.erp_version}, None
        raise DomainError("unsupported", "The warehouse does not support a change of receipt {doc} (version {v})", doc=m.erp_doc_id,
                          v=m.erp_version)
    r = run(db, ctx, "create_inbound_order", warehouse_id=_warehouse(db, p), erp_system_id=m.erp_system_id,
            erp_doc_id=m.erp_doc_id, erp_doc_no=_need(p, "erp_doc_no"), lines=_lines(p), kind=p.get("kind", "purchase"),
            hold_on_receipt=p.get("hold_on_receipt"), erp_version=m.erp_version,
            in_step=_ack_in_step(m, "inbound_order"))
    return "applied", r, ("inbound_order", r["order_id"])


def _outbound(db, ctx, m, p):
    old = _existing(db, "outbound_order", m, ctx)
    if m.action == "cancel":
        # the cancellation overtook the document: the tombstone is an order row (M6) — an older version then ends as superseded
        wh = _warehouse(db, p) if p.get("warehouse_id") is not None or p.get("warehouse_code") else None
        r = run(db, ctx, "cancel_erp_order", erp_system_id=m.erp_system_id, erp_doc_id=m.erp_doc_id,
                erp_version=m.erp_version, reason=p.get("reason") or "storno z ERP", warehouse_id=wh)
        return ("superseded" if r.get("stale") else "applied"), r, None
    if old is None:
        try:
            r = run(db, ctx, "create_outbound_order", warehouse_id=_warehouse(db, p), erp_system_id=m.erp_system_id,
                    erp_doc_id=m.erp_doc_id, erp_doc_no=_need(p, "erp_doc_no"), lines=_lines(p),
                    kind=p.get("kind", "sale"), priority=_int(p.get("priority", 50), "priority"),
                    erp_version=m.erp_version, in_step=_ack_in_step(m, "outbound_order"), **_head(p))
            return "applied", r, ("outbound_order", r["order_id"])
        except DomainError as e:      # a concurrent other version just created the document — this one is its change (K25)
            if e.code not in ("duplicate_doc", "duplicate") or (old := _existing(db, "outbound_order", m, ctx)) is None:
                raise
    r = run(db, ctx, "change_outbound_order", order_id=old.id, erp_version=m.erp_version, lines=_lines(p),
            priority=None if p.get("priority") is None else _int(p["priority"], "priority"),
            in_step=_ack_in_step(m, "outbound_order", old.id,
                                 lambda r: r["status"] not in ("stale", "rejected", "already")), **_head(p))
    if r["status"] == "stale":
        return "superseded", r, None
    if r["status"] == "rejected":            # the domain already sent order.version.rejected with the reasons
        return "rejected", {"error": "version_rejected", **r}, None
    return "applied", r, (None if r["status"] == "already" else ("outbound_order", old.id))


def _owned(db, sql, m, what):
    doc = _int(m.erp_doc_id, "erp_doc_id")
    with db.connect() as c:
        if c.scalar(sql, {"id": doc, "e": m.erp_system_id}) is None:
            raise DomainError("not_found", "{what} {doc} does not exist for this ERP system", what=what, doc=m.erp_doc_id)
    return doc


def _receipt_part(db, ctx, m, p):
    part = _owned(db, f"SELECT rp.id FROM {S}.receipt_part rp JOIN {S}.inbound_order o ON o.id = rp.order_id "
                      "WHERE rp.id = %(id)s AND o.erp_system_id = %(e)s", m, Msg("Receipt part"))
    if m.action == "ack":
        r = run(db, ctx, "ack_receipt_part", part_id=part, send_no=m.erp_version)
    else:
        r = run(db, ctx, "reject_receipt_part", part_id=part, reason=p.get("reason") or "rejected in the ERP",
                send_no=m.erp_version)
    return ("superseded" if r.get("stale") else "applied"), r, None


HANDLERS = {"item": _item, "inbound_order": _inbound, "outbound_order": _outbound, "receipt_part": _receipt_part}
