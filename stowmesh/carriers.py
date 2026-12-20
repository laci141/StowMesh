"""Z89: carriers. A warehouse has its carriers (table carrier): the adapter is the connection (carrier_adapters —
manual, test, later DPD SK and others), config its settings without secrets, rules decide which carrier takes an order
the ERP sent no carrier for (a list of "match" objects over the order's fields as in label templates; the first active
carrier by priority, then code, with a rule that holds). A carrier code the ERP sent is used when the warehouse has it.

When an order is packed (pack_order), its own closed parcels get the carrier (parcel.carrier_code); a carrier with
labels and label_on = pack gets a request to create the shipment. Requests (carrier_request) are written in the step's
transaction and done after the commit — a carrier that is down does not roll back packing; a failed request stays
failed with the error and the scheduler tries again (at most MAX_TRIES times in all). A created shipment writes the
tracking numbers to the parcels and its labels go to the carrier's printer (or label_printer) as a print job of kind
carrier. cancel_carrier_shipment cancels the shipment of a packed order at the carrier. A carrier without labels (manual) has the tracking
number scanned from a label printed elsewhere (set_parcel_tracking), checked by its tracking_pattern.
Common parcels of a shipment (shipments.py) are not sent to carriers yet — they leave with carrier_doc_no.

Review v18: a number set by hand or shipping the order withdraws the create requests still waiting for those parcels;
an answer is written only while its parcels still wait for that carrier (closed, without a number) and the request is
still the one this process took (claimed_by) — otherwise it stays in result for a person to reconcile, nothing is
overwritten. The answer of a create is checked whole before the first write; an answer that cannot be used is kept in
result and not tried again by itself (the shipment may exist at the carrier). The scheduler also takes requests nobody
took after the commit (queued); one left in sending longer than STALE_S has an unknown result and is given up for a
person. A parcel belongs to one handover list (parcel.handover_request_id); a list repeated by hand after the carrier
refused it replaces it.
"""
import json
import logging
import re

from . import printing
from .carrier_adapters import ADAPTERS, CarrierError
from .core import SECONDS_AGO, S, DomainError, Msg, in_list, insert, lock, lock_ids, locked, one, require_role
from .dispatch import TRACKING_MAX, tracking_numbers

COMMANDS = ("upsert_carrier", "request_carrier_labels", "set_parcel_tracking", "cancel_carrier_shipment",
            "close_carrier_day")

log = logging.getLogger("stowmesh.carriers")

MAX_TRIES = 5
STALE_S = 600                      # a request in sending longer than this: the process stopped, the result is unknown
_CODE = re.compile(r"^[A-Z0-9_\-]{1,20}$")
RULE_HEADS = ("order", "ship_to", "warehouse")


def _now(c):
    from .core import NOW
    return NOW[c.dialect]


def _carrier(c, wh, code):
    """An active carrier of the warehouse by code (letter case aside)."""
    code = str(code or "").strip().upper()
    car = c.one(f"SELECT * FROM {S}.carrier WHERE warehouse_id = %(w)s AND code = %(c)s", {"w": wh, "c": code})
    if car is None or not car.is_active:
        raise DomainError("not_found", "Carrier {code} is not an active carrier of this warehouse", code=code)
    return car


def choose(c, order, data=None):
    """The carrier of an order: the one the ERP sent, if the warehouse has it active; otherwise the first active carrier
    (priority, code) with a rule that holds for the order's data. None = no carrier (the office chooses)."""
    rows = c.all(f"SELECT * FROM {S}.carrier WHERE warehouse_id = %(w)s AND is_active = %(t)s ORDER BY priority, code",
                 {"w": order.warehouse_id, "t": True})
    if order.carrier_code:
        for r in rows:
            if r.code == order.carrier_code.strip().upper():
                return r
    if not rows:
        return None
    data = data or printing.order_data(c, order)
    for r in rows:
        if any(m and printing._matches(m, data) for m in json.loads(r.rules)):
            return r
    return None


def _rules(rules):
    if rules is None:
        return []
    if not isinstance(rules, list) or len(rules) > 50:
        raise DomainError("bad_payload", "Carrier rules are a list of at most {n} objects field: value", n=50)
    for m in rules:
        if not isinstance(m, dict) or not m or not all(
                isinstance(v, (str, int)) or (isinstance(v, list) and v and all(isinstance(x, (str, int)) for x in v))
                for v in m.values()):
            raise DomainError("bad_payload", "A carrier rule is an object field: value or [values]")
        unknown = sorted(f for f in m if not (f.startswith(RULE_HEADS) and printing._known(f)))
        if unknown:
            raise DomainError("bad_payload", "Unknown fields: {fields}", fields=", ".join(unknown[:10]))
    return rules


def upsert_carrier(c, ctx, *, warehouse_id, code, name=None, adapter="manual", config=None, rules=None, priority=100,
                   label_on="pack", printer_code=None, is_active=True):
    """A carrier of the warehouse: adapter (manual, test, …), config of the adapter, rules for choosing it, priority
    (smaller first), label_on (pack = the shipment is created when the order is packed, manual = on request) and the
    printer of its labels (none = label_printer)."""
    require_role(c, ctx, "office", "supervisor", "admin")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    code = str(code or "").strip().upper()
    if not _CODE.match(code):
        raise DomainError("bad_payload", "Carrier code: 1–20 letters, digits, - or _")
    cls = ADAPTERS.get(str(adapter or ""))
    if cls is None:
        raise DomainError("bad_payload", "Carrier connection is one of {list}", list=", ".join(sorted(ADAPTERS)))
    config = config or {}
    if not isinstance(config, dict):
        raise DomainError("bad_payload", "Carrier config is an object")
    errs = cls.check(config)
    if errs:
        raise DomainError("bad_payload", "Carrier config: {errors}", errors="; ".join(errs[:5]))
    rules = _rules(rules)
    if label_on not in ("pack", "manual"):
        raise DomainError("bad_payload", "Carrier labels are made at pack or manual")
    if not 0 <= int(priority) <= 9999:
        raise DomainError("bad_payload", "Carrier priority is 0–9999")
    printer = printing._printer(c, warehouse_id, printer_code) if printer_code else None
    vals = dict(name=str(name or "").strip()[:200] or code, adapter=adapter,
                config=json.dumps(config, ensure_ascii=False), rules=json.dumps(rules, ensure_ascii=False),
                priority=int(priority), label_on=label_on, printer_id=printer.id if printer else None,
                is_active=bool(is_active))
    p = {**vals, "w": warehouse_id, "c": code}
    if not c.execute(f"UPDATE {S}.carrier SET name = %(name)s, adapter = %(adapter)s, config = %(config)s, "
                     "rules = %(rules)s, priority = %(priority)s, label_on = %(label_on)s, printer_id = %(printer_id)s, "
                     "is_active = %(is_active)s WHERE warehouse_id = %(w)s AND code = %(c)s", p):
        insert(c, "carrier", dict(warehouse_id=warehouse_id, code=code, **vals), returning=False)
    return {"warehouse_id": warehouse_id, "code": code, "adapter": adapter, "labels": cls.labels}


# ------------------------------------------------------------------ requests

def _queue(c, ctx, car, action, parcel_ids, order_id=None):
    rid = insert(c, "carrier_request", dict(warehouse_id=car.warehouse_id, carrier_code=car.code, action=action,
                                            outbound_order_id=order_id, parcels=json.dumps(sorted(parcel_ids)),
                                            created_by=ctx.user_id))
    queue = getattr(c, "carrier_requests", None)
    if queue is not None:
        queue.append(rid)
    return rid


def _set_carrier(c, pids, code):
    p = {"k": code}
    c.execute(f"UPDATE {S}.parcel SET carrier_code = %(k)s WHERE id IN ({in_list('p', pids, p)})", p)


def on_pack(c, ctx, order, parcels):
    """pack_order: the own closed parcels get the carrier; one with labels and label_on = pack gets a create request.
    Returns the request id or None."""
    pids = [p.parcel_id for p in parcels if p.shipment_id is None and p.status == "closed"]
    if not pids:
        return None
    car = choose(c, order)
    if car is None:
        return None
    _set_carrier(c, pids, car.code)
    if not ADAPTERS[car.adapter].labels or car.label_on != "pack":
        return None
    return _queue(c, ctx, car, "create", pids, order.id)


def withdraw(c, order_id, pids, why):
    """Create requests of the order still waiting (queued, or failed and to be tried again) for any of the parcels are
    withdrawn in the caller's transaction: the scheduler no longer sends them (review v18 H1). One being sent is not
    stopped — its answer finds the parcels changed and is kept for reconciliation."""
    if order_id is None or not pids:
        return []
    pids = set(pids)
    rows = c.all(f"SELECT id, parcels FROM {S}.carrier_request WHERE outbound_order_id = %(o)s AND action = 'create' "
                 "AND (status = 'queued' OR (status = 'failed' AND tries < %(n)s)) ORDER BY id",
                 {"o": order_id, "n": MAX_TRIES})
    ids = [r.id for r in rows if pids & set(json.loads(r.parcels))]
    for rid in ids:
        c.execute(f"UPDATE {S}.carrier_request SET status = 'failed', tries = %(n)s, error = %(e)s WHERE id = %(r)s "
                  "AND status IN ('queued', 'failed')", {"n": MAX_TRIES, "e": why[:500], "r": rid})
    return ids


def _pending(c, order_id):
    return c.scalar(f"SELECT COUNT(*) FROM {S}.carrier_request WHERE outbound_order_id = %(o)s "
                    "AND action IN ('create', 'cancel') AND status IN ('queued', 'sending')", {"o": order_id})


def request_carrier_labels(c, ctx, *, order_id, carrier_code=None):
    """The shipment of a packed order at the carrier (label_on = manual, another carrier than the chosen one, or again
    after an error): its own closed parcels without a tracking number."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "confirmed":
        raise DomainError("bad_state", "Only a packed order goes to the carrier (it is {status})", status=order.status)
    car = _carrier(c, order.warehouse_id, carrier_code) if carrier_code else choose(c, order)
    if car is None:
        raise DomainError("no_carrier", "No carrier is chosen for order {doc} — give one", doc=order.erp_doc_no)
    if not ADAPTERS[car.adapter].labels:
        raise DomainError("bad_carrier", "Carrier {code} makes no labels — scan the tracking number", code=car.code)
    if _pending(c, order.id):
        raise DomainError("bad_state", "Order {doc} is already being sent to the carrier", doc=order.erp_doc_no)
    pids = c.column(f"SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s AND status = 'closed' "
                    "AND tracking_no IS NULL ORDER BY id", {"o": order.id})
    if not pids:
        raise DomainError("bad_state", "Order {doc} has no closed parcel without a tracking number", doc=order.erp_doc_no)
    _set_carrier(c, pids, car.code)
    c.execute(f"UPDATE {S}.carrier_request SET tries = %(n)s WHERE outbound_order_id = %(o)s AND action = 'create' "
              "AND status = 'failed'", {"n": MAX_TRIES, "o": order.id})     # the scheduler no longer tries the old ones
    return {"request_id": _queue(c, ctx, car, "create", pids, order.id), "carrier": car.code, "parcels": len(pids)}


def set_parcel_tracking(c, ctx, *, parcel_id, tracking_no, carrier_code=None):
    """The tracking number scanned from a carrier's label printed elsewhere (a carrier without labels). The number must
    match the carrier's tracking_pattern; carrier_code = another carrier than the one chosen."""
    p = lock(c, "parcel", parcel_id, Msg("Parcel"))
    if p.status not in ("open", "closed"):
        raise DomainError("bad_state", "Parcel {sscc} is {status}", sscc=p.sscc, status=p.status)
    no = tracking_numbers({p.id: tracking_no})[p.id]
    if carrier_code:
        car = _carrier(c, p.warehouse_id, carrier_code)
    elif p.carrier_code:
        car = c.one(f"SELECT * FROM {S}.carrier WHERE warehouse_id = %(w)s AND code = %(c)s",
                    {"w": p.warehouse_id, "c": p.carrier_code})
    elif p.outbound_order_id is not None:
        car = choose(c, c.one(f"SELECT * FROM {S}.outbound_order WHERE id = %(o)s", {"o": p.outbound_order_id}))
    else:
        car = None
    pattern = json.loads(car.config).get("tracking_pattern") if car is not None else None
    if pattern and not re.fullmatch(pattern, no):
        raise DomainError("bad_tracking", "{no} is not a tracking number of carrier {code}", no=no, code=car.code)
    c.execute(f"UPDATE {S}.parcel SET tracking_no = %(t)s, carrier_code = %(k)s WHERE id = %(p)s",
              {"t": no, "k": car.code if car is not None else p.carrier_code, "p": p.id})
    withdraw(c, p.outbound_order_id, [p.id], f"withdrawn: tracking number {no} of parcel {p.sscc} was set by hand")
    return {"parcel_id": p.id, "tracking_no": no, "carrier": car.code if car is not None else None}


def cancel_carrier_shipment(c, ctx, *, order_id):
    """The shipment of a packed, not yet shipped order is cancelled at the carrier (another carrier, labels damaged
    beyond a reprint, the goods stay); when the carrier confirms, the parcels lose their tracking numbers and
    request_carrier_labels may follow."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    if order.status != "confirmed":
        raise DomainError("bad_state", "Only the shipment of a packed order is cancelled (it is {status})",
                          status=order.status)
    if _pending(c, order.id):
        raise DomainError("bad_state", "Order {doc} is already being sent to the carrier", doc=order.erp_doc_no)
    rows = c.all(f"SELECT id, carrier_code FROM {S}.parcel WHERE outbound_order_id = %(o)s AND status = 'closed' "
                 "AND carrier_code IS NOT NULL AND tracking_no IS NOT NULL ORDER BY id", {"o": order.id})
    by = {}
    for r in rows:
        by.setdefault(r.carrier_code, []).append(r.id)
    out = []
    for code, pids in sorted(by.items()):
        car = c.one(f"SELECT * FROM {S}.carrier WHERE warehouse_id = %(w)s AND code = %(c)s",
                    {"w": order.warehouse_id, "c": code})
        if car is not None and ADAPTERS[car.adapter].labels:
            out.append(_queue(c, ctx, car, "cancel", pids, order.id))
        else:                                       # a number scanned by hand: nothing to cancel at the carrier
            p = {}
            c.execute(f"UPDATE {S}.parcel SET tracking_no = NULL WHERE id IN ({in_list('p', pids, p)})", p)
    if not rows:
        raise DomainError("bad_state", "Order {doc} has no parcel with a tracking number", doc=order.erp_doc_no)
    return {"request_ids": out, "parcels": len(rows)}


def close_carrier_day(c, ctx, *, warehouse_id, carrier_code):
    """The handover list for the carrier: its shipped parcels with a tracking number that are on no list yet. A list
    the carrier refused (failed) is replaced: its parcels go to the new list and it is no longer sent (review v18 M1);
    a list being sent keeps its parcels."""
    require_role(c, ctx, "office", "supervisor", "packer")
    car = _carrier(c, warehouse_id, carrier_code)
    p = {"w": warehouse_id, "k": car.code}
    locked(c, "carrier", "warehouse_id = %(w)s AND code = %(k)s", p)          # one list of a carrier at a time
    failed = [r.id for r in locked(c, "carrier_request", "warehouse_id = %(w)s AND carrier_code = %(k)s "
                                   "AND action = 'close_day' AND status = 'failed' AND EXISTS (SELECT 1 FROM "
                                   f"{S}.parcel x WHERE x.handover_request_id = carrier_request.id)", p, "id")]
    sql = (f"SELECT id FROM {S}.parcel WHERE warehouse_id = %(w)s AND carrier_code = %(k)s AND status = 'shipped' "
           "AND tracking_no IS NOT NULL AND (handover_request_id IS NULL")
    if failed:
        sql += f" OR handover_request_id IN ({in_list('f', failed, p)})"
    pids = c.column(sql + ") ORDER BY id", p)
    if not pids:
        raise DomainError("bad_state", "No parcel of carrier {code} was shipped since the last list", code=car.code)
    rid = _queue(c, ctx, car, "close_day", pids)
    for part in (failed[i:i + 500] for i in range(0, len(failed), 500)):
        q = {"n": MAX_TRIES, "e": f"replaced by list {rid}"}
        c.execute(f"UPDATE {S}.carrier_request SET tries = %(n)s, error = %(e)s "
                  f"WHERE id IN ({in_list('r', part, q)})", q)
    for part in (pids[i:i + 500] for i in range(0, len(pids), 500)):
        q = {"r": rid}
        c.execute(f"UPDATE {S}.parcel SET handover_request_id = %(r)s WHERE id IN ({in_list('p', part, q)})", q)
    return {"request_id": rid, "carrier": car.code, "parcels": len(pids)}


# ------------------------------------------------------------------ after the commit

def _payload(c, req, car):
    pids = json.loads(req.parcels)
    p = {}
    rows = c.all(f"SELECT ps.parcel_id, ps.sscc, ps.weight_kg, pr.tracking_no FROM {S}.parcel_summary ps "
                 f"JOIN {S}.parcel pr ON pr.id = ps.parcel_id WHERE ps.parcel_id IN ({in_list('p', pids, p)}) "
                 "ORDER BY ps.parcel_id", p)
    if req.action != "create":
        return [{"parcel_id": r.parcel_id, "tracking_no": r.tracking_no, "sscc": r.sscc} for r in rows]
    order = c.one(f"SELECT * FROM {S}.outbound_order WHERE id = %(o)s", {"o": req.outbound_order_id})
    data = printing.order_data(c, order)
    return {"reference": order.erp_doc_no, "request_key": f"stowmesh-{req.id}", "order": data["order"],
            "ship_to": data["ship_to"], "sender": data["warehouse"], "service": json.loads(car.config).get("service"),
            "cod": data["order"]["attrs"].get("cod"),
            "parcels": [{"parcel_id": r.parcel_id, "sscc": r.sscc, "weight_kg": r.weight_kg, "no": i + 1,
                         "count": len(rows)} for i, r in enumerate(rows)]}


def _answer(req, res):
    """The answer of a create checked whole before anything is written (review v18 H2): exactly one row for every
    parcel of the request, every tracking number 1–TRACKING_MAX characters. Returns {parcel id: tracking number}."""
    pids = json.loads(req.parcels)
    if not isinstance(res, list) or not all(isinstance(r, dict) for r in res):
        raise CarrierError("the answer is not a list of parcels")
    got = [r.get("parcel_id") for r in res]
    if len(got) != len(set(got)) or set(got) != set(pids):
        raise CarrierError("the carrier did not answer exactly once for every parcel")
    numbers = {}
    for r in res:
        no = str(r.get("tracking_no") or "").strip()
        if not 1 <= len(no) <= TRACKING_MAX:
            raise CarrierError(f"tracking number of parcel {r['parcel_id']}: 1–{TRACKING_MAX} characters")
        numbers[r["parcel_id"]] = no
    return numbers


def _changed(req, rows):
    """Why the parcels of a create request no longer wait for its carrier, None = they still do: every one closed,
    without a tracking number and with the carrier of the request. rows = {parcel id: parcel row}."""
    for pid in json.loads(req.parcels):
        r = rows.get(pid)
        if r is None or r.status != "closed":
            return f"parcel {r.sscc if r is not None else pid} is {r.status if r is not None else 'gone'}"
        if r.tracking_no is not None:
            return f"parcel {r.sscc} already has tracking number {r.tracking_no}"
        if r.carrier_code != req.carrier_code:
            return f"parcel {r.sscc} goes with carrier {r.carrier_code or '-'}"
    return None


def _labels(c, req, car, res):
    """The carrier's labels to a print job. Returns the print job id or None."""
    zpl = "".join(r.get("zpl") or "" for r in res)
    if not zpl:
        return None
    if car.printer_id is not None:
        printer = c.one(f"SELECT * FROM {S}.printer WHERE id = %(p)s", {"p": car.printer_id})
    else:
        try:
            printer = printing._printer(c, car.warehouse_id, None)
        except DomainError:
            printer = None
    ok = printer is not None and printer.is_active
    return insert(c, "print_job", dict(warehouse_id=car.warehouse_id, printer_id=printer.id if ok else None,
                                       kind="carrier", template_code=None, outbound_order_id=req.outbound_order_id,
                                       label_count=len(res), body=zpl, status="queued" if ok else "failed",
                                       created_by=req.created_by,
                                       error=None if ok else "No printer is set (setting label_printer)"))


def _dump(res):
    return json.dumps(res, ensure_ascii=False, default=str)


def _give_up(c, rid, error, result=None):
    """A request the scheduler must not try again by itself — a person decides (check at the carrier, request again,
    cancel). result keeps an answer for that."""
    c.execute(f"UPDATE {S}.carrier_request SET status = 'failed', tries = %(n)s, error = %(e)s"
              + (", result = %(x)s" if result is not None else "") + " WHERE id = %(r)s",
              {"n": MAX_TRIES, "e": error[:500], "r": rid, "x": result})


def process(db, request_ids):
    """Does queued requests after the commit, each claimed in its own short transaction (claimed_at, claimed_by); the
    carrier is called outside any transaction. A create whose parcels no longer wait for its carrier is withdrawn
    before the call. db.carrier_adapters replaces ADAPTERS (tests). Returns {request id: done | failed}."""
    adapters = getattr(db, "carrier_adapters", None) or ADAPTERS
    out, prints = {}, []
    for rid in request_ids:
        token = printing.claim_token()
        with db.begin() as c:
            if not c.execute(f"UPDATE {S}.carrier_request SET status = 'sending', tries = tries + 1, "
                             f"claimed_at = {_now(c)}, claimed_by = %(t)s WHERE id = %(r)s AND status = 'queued'",
                             {"r": rid, "t": token}):
                continue
            req = c.one(f"SELECT * FROM {S}.carrier_request WHERE id = %(r)s", {"r": rid})
            car = c.one(f"SELECT * FROM {S}.carrier WHERE warehouse_id = %(w)s AND code = %(k)s",
                        {"w": req.warehouse_id, "k": req.carrier_code})
            why = None
            if req.action == "create":
                p = {}
                why = _changed(req, {r.id: r for r in c.all(
                    f"SELECT id, sscc, status, tracking_no, carrier_code FROM {S}.parcel "
                    f"WHERE id IN ({in_list('p', json.loads(req.parcels), p)})", p)})
            if why:
                _give_up(c, rid, f"withdrawn before sending: {why}")
                out[rid] = "failed"
                continue
            payload = _payload(c, req, car)
        res, err = None, None
        try:
            adapter = adapters[car.adapter](json.loads(car.config))
            res = getattr(adapter, req.action)(payload)
        except CarrierError as e:
            err = str(e)
        except Exception as e:  # noqa: BLE001 — a carrier must not bring down the caller
            log.exception("carrier request %s failed", rid)
            err = f"{type(e).__name__}: {e}"
        with db.begin() as c:
            out[rid], job = _finish(c, req, car, token, payload, res, err)
        if job is not None:
            prints.append(job)
    if prints:
        queued = []
        with db.begin() as c:
            p = {}
            queued = c.column(f"SELECT id FROM {S}.print_job WHERE status = 'queued' "
                              f"AND id IN ({in_list('j', prints, p)})", p)
        if queued and not getattr(db, "defer_prints", False):
            printing.send_jobs(db, queued)
    return out


def _finish(c, req, car, token, payload, res, err):
    """Writes the answer of a request after the call. The parcels are locked before the request (the order of
    set_parcel_tracking); the answer is written only while the request is still the one this process took — also
    when the scheduler gave it up as stuck meanwhile — and, for a create, while its parcels still wait for the carrier.
    Otherwise the answer stays in result for reconciliation. Returns (done | failed, print job id or None)."""
    rows = lock_ids(c, "parcel", json.loads(req.parcels)) if req.action in ("create", "cancel") else {}
    cur = lock(c, "carrier_request", req.id, Msg("Carrier request"))
    if cur.claimed_by != token or cur.status not in ("sending", "failed") or (
            cur.status == "failed" and req.action != "create"):       # a given-up list may have been replaced
        log.warning("carrier request %s: the answer came after the request was given up or taken again", req.id)
        if err is None:
            c.execute(f"UPDATE {S}.carrier_request SET result = %(x)s WHERE id = %(r)s", {"x": _dump(res), "r": req.id})
        return "failed", None
    if err is not None:
        log.warning("carrier request %s (%s %s) failed: %s", req.id, req.carrier_code, req.action, err)
        if cur.status == "sending":
            c.execute(f"UPDATE {S}.carrier_request SET status = 'failed', error = %(e)s WHERE id = %(r)s",
                      {"r": req.id, "e": err[:500]})
        return "failed", None
    job = None
    if req.action == "create":
        try:
            numbers = _answer(req, res)
        except CarrierError as e:
            log.warning("carrier request %s: unusable answer: %s", req.id, e)
            _give_up(c, req.id, f"the carrier's answer cannot be used ({e}) — the shipment may exist at the carrier: "
                                "check it there, then request the labels again", _dump(res))
            return "failed", None
        why = _changed(req, rows)
        if why:
            log.warning("carrier request %s: the parcels changed before the answer: %s", req.id, why)
            _give_up(c, req.id, f"the carrier answered after the parcels changed ({why}) — cancel this shipment at "
                                "the carrier or use it by hand", _dump(numbers))
            return "failed", None
        for pid, no in sorted(numbers.items()):
            c.execute(f"UPDATE {S}.parcel SET tracking_no = %(t)s WHERE id = %(p)s", {"t": no, "p": pid})
        job = _labels(c, req, car, res)
        res = [{"parcel_id": pid, "tracking_no": no} for pid, no in sorted(numbers.items())]
    elif req.action == "cancel":                    # cancelled at the carrier: the numbers it cancelled no longer hold
        for x in payload:
            c.execute(f"UPDATE {S}.parcel SET tracking_no = NULL WHERE id = %(p)s AND status = 'closed' "
                      "AND tracking_no = %(t)s", {"p": x["parcel_id"], "t": x["tracking_no"]})
    c.execute(f"UPDATE {S}.carrier_request SET status = 'done', error = NULL, result = %(x)s, "
              f"done_at = {_now(c)} WHERE id = %(r)s", {"r": req.id, "x": _dump(res)})
    return "done", job


def retry_failed(db):
    """Scheduler: requests nobody took after the commit (queued — the process stopped between the commit and the call,
    review v18 H3) and failed ones with fewer than MAX_TRIES attempts. A request in sending longer than STALE_S has an
    unknown result (the process stopped during the call) and is given up: a person checks the carrier, then requests
    again or cancels."""
    with db.begin() as c:
        for rid in c.column(f"SELECT id FROM {S}.carrier_request WHERE status = 'sending' AND (claimed_at IS NULL "
                            f"OR claimed_at < {SECONDS_AGO[c.dialect]}) ORDER BY id", {"age": STALE_S}):
            log.warning("carrier request %s stuck in sending — given up, its result is unknown", rid)
            c.execute(f"UPDATE {S}.carrier_request SET status = 'failed', tries = %(n)s, error = %(e)s "
                      "WHERE id = %(r)s AND status = 'sending'",
                      {"n": MAX_TRIES, "r": rid, "e": "the call to the carrier did not finish — its result is unknown: "
                                                      "check the carrier, then request again or cancel"})
        ids = c.column(f"SELECT id FROM {S}.carrier_request WHERE status = 'queued' "
                       "OR (status = 'failed' AND tries < %(n)s) ORDER BY id", {"n": MAX_TRIES})
        for part in (ids[i:i + 500] for i in range(0, len(ids), 500)):
            p = {"n": MAX_TRIES}
            c.execute(f"UPDATE {S}.carrier_request SET status = 'queued' WHERE id IN ({in_list('r', part, p)}) "
                      "AND status = 'failed' AND tries < %(n)s", p)
    return process(db, ids) if ids else {}
