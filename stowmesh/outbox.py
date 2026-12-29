"""Handing out messages for the ERP (outbox, Z28, B9): the adapter picks the messages up, processes and confirms them.

fetch() hands out the oldest messages whose time has come and leases them for LEASE seconds (state sent): if the adapter
does not confirm by then, the message comes again (at-least-once delivery — the ERP recognizes a repeat by idempotency_key).
Two adapters at once do not get the same message (PG FOR UPDATE SKIP LOCKED, SQL Server UPDLOCK + READPAST).
Every message has an envelope: schema_version and idempotency_key (random, for a receipt part receipt_part:<id>:<number
of the sending>:<random>; a message written before review v20 B4 has its id). Every fetch gives its messages a new lease_token; ack and nack must send it — an adapter whose
lease expired and whose message another fetch handed out meanwhile can no longer confirm or reject it (K25).
Order within a document: a message is handed out only when the older messages of the same document (seq) are settled, so
shipment.confirmed does not overtake pick.confirmed; an error of one document does not stop the others (R4, R7).
defer = the ERP has the message but has not processed it yet: the lease is prolonged and the pick-up does not count as an
attempt, so a message may wait for the ERP a whole night (Z106).
ack = the ERP processed the message; nack with retry = try later (growing delay), after MAX_ATTEMPTS dead;
nack without retry = the ERP rejected the message (rejected). A rejected and a dead message block further messages of the document (O2)
until the office decides: requeue = send again, resolve = the matter was solved manually in the ERP (resolved, with a note).
An ERP with its own repeating of rejected messages settles them itself — then the adapter closes its rejected message (settle).
A receipt part (receipt.progress) is decided by a command of the part: resend_receipt_part or ack_receipt_part (receipt.py).
"""
import json
import uuid

from .core import NOW, S, DomainError, Msg, in_list, lock, set_status, update
from .db import MS, MY, PG

SCHEMA_VERSION = 1          # version of the envelope and content of messages (raised with an incompatible change)
LEASE = 120                 # s — until an unconfirmed message is handed out again
MAX_ATTEMPTS = 10
BACKOFF_MAX = 3600          # s
LATER = {PG: "now() + make_interval(secs => %(sec)s)", "mssql": "DATEADD(second, %(sec)s, SYSDATETIMEOFFSET())",
         MY: "NOW(6) + INTERVAL %(sec)s SECOND"}
OPEN = "('pending', 'sent', 'dead', 'rejected')"          # block further messages of the document (O2, K5)


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


def fetch(db, erp_system_id, *, limit=50, types=None, lease=LEASE):
    p = {"e": erp_system_id, "limit": int(limit)}
    only = f" AND m.message_type IN ({in_list('t', types, p)})" if types else ""
    with db.begin() as c:
        now = NOW[c.dialect]
        where = f"""m.erp_system_id = %(e)s AND m.status IN ('pending', 'sent') AND m.next_attempt_at <= {now}{only}
   AND NOT EXISTS (SELECT 1 FROM {S}.outbox_message x WHERE x.erp_system_id = m.erp_system_id
                     AND x.aggregate_kind = m.aggregate_kind AND x.aggregate_id = m.aggregate_id
                     AND x.seq < m.seq AND x.status IN {OPEN})"""
        if c.dialect == PG:
            due = c.all(f"SELECT m.id, m.attempts FROM {S}.outbox_message m WHERE {where} ORDER BY m.id "
                        "LIMIT %(limit)s FOR UPDATE OF m SKIP LOCKED", p)
        elif c.dialect == MY:
            # MariaDB has no FOR UPDATE OF: a locking read would lock (and with SKIP LOCKED skip) also the rows
            # of the subquery — an older message locked by a second adapter would stop holding back a newer one. So the choice without a lock
            # (like the subquery on PG), then a lock only on the chosen rows with a check of the state.
            ids = c.column(f"SELECT m.id FROM {S}.outbox_message m WHERE {where} ORDER BY m.id LIMIT %(limit)s", p)
            q = {}
            due = c.all(f"SELECT id, attempts FROM {S}.outbox_message WHERE id IN ({in_list('c', ids, q)}) "
                        f"AND status IN ('pending', 'sent') AND next_attempt_at <= {now} ORDER BY id "
                        "FOR UPDATE SKIP LOCKED", q) if ids else []
        else:
            due = c.all(f"SELECT TOP (%(limit)s) m.id, m.attempts FROM {S}.outbox_message m "
                        f"WITH (UPDLOCK, ROWLOCK, READPAST) WHERE {where} ORDER BY m.id", p)
        dead = [r.id for r in due if r.attempts >= MAX_ATTEMPTS]
        give = [r.id for r in due if r.attempts < MAX_ATTEMPTS]
        # SQL Server: UPDATE may go through rows of the second adapter too and wait for their lock — two concurrent fetches
        # then end in deadlock 1205; READPAST skips them (it does not skip its own locked rows)
        mine = " WITH (ROWLOCK, READPAST)" if c.dialect == MS else ""
        if dead:
            q = {}
            c.execute(f"UPDATE {S}.outbox_message{mine} SET status = 'dead', last_error = %(err)s "
                      f"WHERE id IN ({in_list('d', dead, q)})", {**q, "err": f"Not confirmed after {MAX_ATTEMPTS} attempts"})
        rows = []
        if give:
            q = {"sec": int(lease), "tok": uuid.uuid4().hex}
            ids = in_list("g", give, q)
            c.execute(f"UPDATE {S}.outbox_message{mine} SET status = 'sent', attempts = attempts + 1, lease_token = %(tok)s, "
                      f"handed_at = COALESCE(handed_at, {now}), next_attempt_at = {LATER[c.dialect]} WHERE id IN ({ids})", q)
            # U11: the adapter gets only messages with the new token (not a row the UPDATE skipped)
            rows = c.all(f"SELECT id, message_type, aggregate_kind, aggregate_id, seq, payload, attempts, created_at, "
                         f"idempotency_key, lease_token FROM {S}.outbox_message WHERE id IN ({ids}) "
                         "AND lease_token = %(tok)s ORDER BY id", q)
    return {"messages": [{**r, "payload": _load(r.payload), "schema_version": SCHEMA_VERSION,
                          "idempotency_key": r.idempotency_key or str(r.id)} for r in rows],
            "dead": dead}


def _leases(leases):
    """[{id, lease_token}] (e.g. messages from fetch) → {id: token}."""
    out = {}
    for m in leases:
        out[int(m["id"])] = str(m["lease_token"])
    return out


def ack(db, erp_system_id, leases):
    """leases = [{id, lease_token}] from fetch. Confirms only messages whose lease the adapter holds (lease_lost = no).
    Every distinct id is in exactly one list; `resolved` = closed by the office or by settle, the ERP does not get it
    any more and must not repeat the confirmation (review v17 S1)."""
    want = _leases(leases)
    ids = sorted(want)
    if not ids:
        return {"acked": [], "already": [], "unknown": [], "rejected": [], "resolved": [], "lease_lost": []}
    p = {"e": erp_system_id}
    with db.begin() as c:
        rows = {r.id: r for r in c.all(f"SELECT id, status, lease_token FROM {S}.outbox_message "
                                       f"WHERE erp_system_id = %(e)s AND id IN ({in_list('i', ids, p)})", p)}
        live = [i for i in ids if i in rows and rows[i].status in ("pending", "sent", "dead")]
        # M17: the state and token are checked in the UPDATE itself — a concurrent rejection (rejected) or a new lease
        # is not overwritten by the confirmation
        todo = [i for i in live if rows[i].lease_token == want[i] and c.execute(
            f"UPDATE {S}.outbox_message SET status = 'acked', last_error = NULL, lease_token = NULL "
            "WHERE id = %(i)s AND status IN ('pending', 'sent', 'dead') AND lease_token = %(t)s",
            {"i": i, "t": want[i]}) == 1]
    return {"acked": todo, "already": [i for i in ids if i in rows and rows[i].status == "acked"],
            "unknown": [i for i in ids if i not in rows],
            "rejected": [i for i in ids if i in rows and rows[i].status == "rejected"],
            "resolved": [i for i in ids if i in rows and rows[i].status == "resolved"],
            "lease_lost": [i for i in live if i not in todo]}


def defer(db, erp_system_id, leases, delay):
    """The ERP has not processed the messages yet: they stay with the adapter (sent, the same lease) and are handed out again
    after delay seconds. The pick-up is taken back from the attempts - waiting is not a failure and never makes a message dead.
    put_off_at = since when the ERP does not process it (alerts.erp_waiting).
    Only messages whose lease the adapter holds; the others are in lease_lost."""
    want = _leases(leases)
    with db.begin() as c:
        done = [i for i in sorted(want) if c.execute(
            f"UPDATE {S}.outbox_message SET next_attempt_at = {LATER[c.dialect]}, "
            f"put_off_at = COALESCE(put_off_at, {NOW[c.dialect]}), "
            "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END "
            "WHERE id = %(i)s AND erp_system_id = %(e)s AND status = 'sent' AND lease_token = %(t)s",
            {"i": i, "e": erp_system_id, "t": want[i], "sec": int(delay)}) == 1]
    return {"deferred": done, "lease_lost": [i for i in sorted(want) if i not in done]}


def _row(c, erp_system_id, message_id):
    """A locked message; erp_system_id=None = any system (office)."""
    lock_hint = " WITH (UPDLOCK, ROWLOCK)" if c.dialect == MS else ""
    mine = "" if erp_system_id is None else " AND erp_system_id = %(e)s"
    r = c.one(f"SELECT id, message_type, status, attempts, lease_token, idempotency_key FROM {S}.outbox_message{lock_hint} WHERE id = %(id)s"
              f"{mine}{'' if c.dialect == MS else ' FOR UPDATE'}", {"id": int(message_id), "e": erp_system_id})
    if r is None:
        raise DomainError("not_found", "Message {id} does not exist for this ERP system", id=message_id)
    return r


def _check_lease(r, lease_token):
    if r.status != "sent":
        raise DomainError("bad_state", "Message {id} is {status}", id=r.id, status=r.status)
    if r.lease_token != str(lease_token):
        raise DomainError("lease_lost", "Message {id} was picked up by another adapter meanwhile — the lease expired", id=r.id)


def nack(db, erp_system_id, message_id, error, *, lease_token, retry=True, ctx=None):
    """lease_token from fetch: only the adapter that holds the message may reject it (K25), otherwise lease_lost.
    Rejecting receipt.progress also rejects the receipt part (ctx = who, into the state history)."""
    if not error or not str(error).strip():
        raise DomainError("reason_required", "Rejecting a message needs a description of the error")
    with db.begin() as c:
        if not retry and c.scalar(f"SELECT message_type FROM {S}.outbox_message WHERE id = %(id)s",
                                  {"id": int(message_id)}) == "receipt.progress":
            if ctx is None:
                raise DomainError("bad_state", "Rejecting a receipt part needs who entered it (ctx)")
            from .domain import _allowed
            from .receipt import nack_part_message
            c.allowed = _allowed(db, c)
            return nack_part_message(c, ctx, erp_system_id, message_id, error, lease_token, _check_lease)
        r = _row(c, erp_system_id, message_id)
        _check_lease(r, lease_token)
        p = {"id": r.id, "err": str(error)[:2000]}
        if not retry:
            status = "rejected"
            c.execute(f"UPDATE {S}.outbox_message SET status = 'rejected', last_error = %(err)s, lease_token = NULL "
                      "WHERE id = %(id)s", p)
        elif r.attempts >= MAX_ATTEMPTS:
            status = "dead"
            c.execute(f"UPDATE {S}.outbox_message SET status = 'dead', last_error = %(err)s, lease_token = NULL "
                      "WHERE id = %(id)s", p)
        else:
            status = "pending"
            p["sec"] = min(30 * 2 ** max(r.attempts - 1, 0), BACKOFF_MAX)
            c.execute(f"UPDATE {S}.outbox_message SET status = 'pending', last_error = %(err)s, lease_token = NULL, "
                      f"next_attempt_at = {LATER[c.dialect]} WHERE id = %(id)s", p)
    return {"id": r.id, "status": status, "retry_in_s": p.get("sec")}


def _undecided(r, requeue):
    if r.status not in ("dead", "rejected"):
        raise DomainError("bad_state", "Only a dead or rejected message returns to the queue (it is {status})" if requeue
                          else "Only a dead or rejected message can be resolved manually (it is {status})", status=r.status)
    if r.message_type == "receipt.progress" and (r.status == "rejected" or not requeue):
        raise DomainError("bad_state", "A rejected receipt part is handled by resend_receipt_part (send again) or "
                                       "ack_receipt_part (booked in the ERP manually)")


def requeue(db, erp_system_id, message_id):
    """Returns a dead message to the queue with new attempts; handed_at stays — the ERP may have booked it (design 10 §2)."""
    with db.begin() as c:
        r = _row(c, erp_system_id, message_id)
        _undecided(r, requeue=True)
        c.execute(f"UPDATE {S}.outbox_message SET status = 'pending', attempts = 0, lease_token = NULL, put_off_at = NULL, "
                  f"next_attempt_at = {NOW[c.dialect]} WHERE id = %(id)s", {"id": r.id})
    return {"id": r.id, "status": "pending"}


def resolve(db, message_id, note, *, user_id):
    """The office solved a rejected or dead message manually in the ERP (O2): the message is closed as resolved
    and releases further messages of the document. The ERP will not get it any more."""
    if not note or not str(note).strip():
        raise DomainError("reason_required", "Resolving a message needs a note of what was done in the ERP")
    with db.begin() as c:
        r = _row(c, None, message_id)
        _undecided(r, requeue=False)
        c.execute(f"UPDATE {S}.outbox_message SET status = 'resolved', resolved_by = %(u)s, resolved_note = %(n)s, "
                  "lease_token = NULL WHERE id = %(id)s", {"id": r.id, "u": user_id, "n": str(note).strip()[:500]})
    return {"id": r.id, "status": "resolved"}


def settle(db, erp_system_id, message_id, note, *, user_id, key=None, ctx=None):
    """An ERP that has its own repeating of rejected messages (its own queue of unprocessed messages) let
    us know that it settled the message itself meanwhile: the adapter closes its rejected message as resolved. Only rejected
    (a dead one is decided by the office). key = its idempotency_key: after a restore of the database the number may belong
    to another message, which must stay open (v21). A rejected receipt part is closed only with it (ctx = who, into the
    state history): the part then waits for its confirmation (receipt_part/ack), as if the message had been processed."""
    if not note or not str(note).strip():
        raise DomainError("reason_required", "Closing a message needs a note of how the ERP settled it")
    with db.begin() as c:
        part = _part_of(c, erp_system_id, message_id) if key is not None and ctx is not None else None
        r = _row(c, erp_system_id, message_id)
        if key is not None and (r.idempotency_key or str(r.id)) != str(key):
            raise DomainError("not_found", "Message {id} is another one now — the database was restored from a backup", id=r.id)
        if r.status != "rejected" or (r.message_type == "receipt.progress" and part is None):
            raise DomainError("bad_state", "The adapter closes only a rejected message, not a receipt part "
                              "(message {id} is {type} {status})", id=r.id, type=r.message_type, status=r.status)
        c.execute(f"UPDATE {S}.outbox_message SET status = 'resolved', resolved_by = %(u)s, resolved_note = %(n)s "
                  "WHERE id = %(id)s", {"id": r.id, "u": user_id, "n": str(note).strip()[:500]})
        if part is not None and part.status == "rejected":
            from .domain import _allowed
            c.allowed = _allowed(db, c)
            set_status(c, ctx, "receipt_part", part.id, "rejected", "queued", str(note).strip()[:500],
                       extra={"cancel_reason": None})
    return {"id": r.id, "status": "resolved"}


def _part_of(c, erp_system_id, message_id):
    """The receipt part of a message receipt.progress, locked before it (lock order: receipt, part, message); else None."""
    m = c.one(f"SELECT aggregate_id, payload FROM {S}.outbox_message WHERE id = %(id)s AND erp_system_id = %(e)s "
              "AND message_type = 'receipt.progress'", {"id": int(message_id), "e": erp_system_id})
    if m is None:
        return None
    lock(c, "inbound_order", m.aggregate_id, Msg("Receipt"))
    return lock(c, "receipt_part", _load(m.payload)["part_id"], Msg("Receipt part"))


def adapter_seen(db, erp_system_id):
    """The adapter asked for messages: it runs (alerts.erp_silent). Written at most once a minute."""
    with db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = {NOW[c.dialect]} WHERE id = %(e)s AND (adapter_seen_at IS NULL "
                  f"OR adapter_seen_at < {LATER[c.dialect]})", {"e": erp_system_id, "sec": -60})


def report_waiting(db, erp_system_id, count, since=None, note=None):
    """Documents the adapter cannot take over from the ERP (a wrong setting, an answer it does not understand): the ERP has
    them as sent and Stowmesh does not know of them, so the office learns it only from here (alerts.erp_not_taken). Each
    report replaces the one before; count 0 = nothing waits."""
    with db.begin() as c:
        update(c, "erp_system", erp_system_id, {
            "waiting_docs": int(count) or None, "waiting_since": since if count else None,
            "waiting_note": (str(note).strip()[:500] or None) if count and note else None})
    return {"waiting": int(count)}
