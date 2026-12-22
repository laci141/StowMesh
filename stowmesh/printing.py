"""Z88: printing labels from the server. A label is a template of blocks (label_layout) filled with data of a parcel,
item, location or tag; the warehouse has its own templates under a code (label_template): code = kind replaces the
built-in one (stowmesh/label_templates/*.json), other codes are variants chosen by "match" or by template_code. A print job is made in the step's transaction as ZPL (print_job, status queued) and sent to the
printer (printer.address, raw TCP, port 9100 by default) only after the commit — a printer that is off does not roll
back the step; a failed job stays failed with the error and is sent again by reprint_job or by the scheduler.
The scheduler also sends jobs nobody took after the commit (queued). A job that may have printed (the printer stopped
answering after the connection, or the job was left in sending longer than STALE_S) is not sent again by itself — a
person decides on a reprint, so that two identical labels do not come out (review v18 H3).

Parcel codes printed by the system (SSCC) come from sscc_seq behind the warehouse's sscc_prefix; parcel_label keeps
which order a printed label belongs to, so that the label of one order does not open a parcel of another.
"""
import datetime as dt
import json
import logging
import math
import os
import re
import socket
import uuid
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from . import barcodes, label_layout, label_zpl, parts
from .core import SECONDS_AGO, S, DomainError, Msg, in_list, insert, lock, one, require_role, setting
from .labels_pdf import render_layouts

COMMANDS = ("upsert_printer", "set_label_template", "print_parcel_labels", "print_labels", "reprint_job")

log = logging.getLogger("stowmesh.printing")

TEMPLATES = Path(__file__).resolve().parent / "label_templates"
PORT = 9100
TIMEOUT_S = 3
MAX_TRIES = 5                      # the scheduler sends a failed job again at most this many times in all
STALE_S = 600                      # a job in sending longer than this: the process stopped, it may have printed
MAYBE = "may have printed"         # the error of a job the scheduler does not send again by itself
MAX_PARCEL_LABELS = 20
FILL_RATIO = Decimal("0.8")        # release_labels = auto: goods fill a parcel to 80 % of its volume
_ADDRESS = re.compile(r"^[A-Za-z0-9.\-]{1,190}(:[0-9]{1,5})?$")

SAMPLE = {                         # data of a preview and of the check of a template (no real record needed)
    "now": dt.datetime(2026, 12, 19, 14, 5),
    "warehouse": {"code": "WH", "name": "Warehouse"},
    "order": {"doc_no": "SO-2026-04127", "short_no": "4127", "customer": "C-10233", "carrier": "DPD",
              "channel": "web", "weight_kg": Decimal("7.35"), "areas": "A B", "note": "Fragile — top up.",
              "due": dt.date(2026, 12, 19)},
    "ship_to": {"name": "Customer Ltd.", "street": "Main Street 12", "zip": "010 01", "city": "Town",
                "country": "SK"},
    "parcel": {"sscc": "000000000000000017", "gs1": "(00)000000000000000017", "no": 1, "count": 2},
    "item": {"sku": "SKU-1", "name": "Item name", "barcode": "8020584050129"},
    "location": {"code": "01-02-03", "zone": "Zone A"},
    "tag": {"code": "TG000000017", "received": dt.date(2026, 12, 1)},
}


# ------------------------------------------------------------------ templates

def builtin_template(kind):
    if kind not in label_layout.KINDS:
        raise DomainError("bad_payload", "Label kind is one of {list}", list=", ".join(label_layout.KINDS))
    return json.loads((TEMPLATES / f"{kind}.json").read_text(encoding="utf-8"))


_CODE = re.compile(r"^[a-z0-9_\-]{1,30}$")


def own_templates(c, wh, kind=None):
    """The warehouse's templates {code: template}, optionally of one kind."""
    p = {"w": wh, "k": kind}
    rows = c.all(f"SELECT code, body FROM {S}.label_template WHERE warehouse_id = %(w)s"
                 + (" AND kind = %(k)s" if kind else "") + " ORDER BY code", p)
    return {r.code: json.loads(r.body) for r in rows}


def _matches(match, data):
    """All conditions of "match" hold: the field equals the value (or one of a list), letter case aside."""
    for path, want in match.items():
        v = label_layout.lookup(data, path)
        have = "" if v is None else str(v).strip().casefold()
        if have not in {str(x).strip().casefold() for x in (want if isinstance(want, list) else [want])}:
            return False
    return True


def pick(own, kind, data=None, code=None):
    """The template for a label: (code, template). code given = that one (the built-in one when code = kind); otherwise
    the warehouse's template of the kind whose "match" holds for the data with the most conditions, then the warehouse's
    template with code = kind, then the built-in one."""
    if code:
        if code in own and own[code]["kind"] == kind:
            return code, own[code]
        if code == kind:
            return code, builtin_template(kind)
        raise DomainError("not_found", "Label template {code} of kind {kind} is not in this warehouse", code=code,
                          kind=kind)
    if data is not None:
        hits = [(-len(t["match"]), k) for k, t in own.items()
                if t["kind"] == kind and t.get("match") and _matches(t["match"], data)]
        if hits:
            k = min(hits)[1]
            return k, own[k]
    if kind in own and own[kind]["kind"] == kind:
        return kind, own[kind]
    return kind, builtin_template(kind)


def template(c, wh, kind, data=None, code=None):
    """The template a label of the kind is printed with (see pick). Returns (template, own)."""
    own = own_templates(c, wh, kind)
    k, t = pick(own, kind, data, code)
    return t, k in own


FREE_FIELDS = ("ship_to.", "order.attrs.")      # address and attributes as they come from the ERP
MORE_FIELDS = {"order.id", "order.attrs", "ship_to"}


def _fields(node, out):
    """Field names used in a template: {field} in strings and paths in "if" / "unless" (not in notes)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("if", "unless") and isinstance(v, str):
                out.add(v.strip())
            elif k != "note":
                _fields(v, out)
    elif isinstance(node, list):
        for v in node:
            _fields(v, out)
    elif isinstance(node, str):
        out.update(m.group(1) for m in label_layout._FIELD.finditer(node) if m.group(1))
    return out


def _known(path):
    if path in MORE_FIELDS or path.startswith(FREE_FIELDS):
        return True
    head, _, rest = path.partition(".")
    v = SAMPLE.get(head)
    return v is not None and (not rest or (isinstance(v, dict) and rest in v))


def checked(body, kind):
    """A template from the office: valid, of the given kind, with known fields and laid out with sample data (a typo
    in a field or a wrong code shows already when saving, not as an empty place at the first print)."""
    try:
        t = label_layout.check(body)
        if t["kind"] != kind:
            raise label_layout.TemplateError(Msg("The template is of kind {kind}", kind=t["kind"]))
        match = t.get("match")
        if match is not None:
            if not isinstance(match, dict) or not match or not all(
                    isinstance(v, (str, int)) or (isinstance(v, list) and v and all(isinstance(x, (str, int)) for x in v))
                    for v in match.values()):
                raise label_layout.TemplateError(Msg("match is an object of field: value or [values]"))
        unknown = sorted(f for f in _fields(t, set()) | set(match or ()) if not _known(f))
        if unknown:
            raise label_layout.TemplateError(Msg("Unknown fields: {fields}", fields=", ".join(unknown[:10])))
        label_layout.layout(t, SAMPLE)
    except label_layout.TemplateError as e:
        raise DomainError("bad_template", e.args[0] if e.args and isinstance(e.args[0], Msg) else str(e)) from None
    return t


def set_label_template(c, ctx, *, warehouse_id, kind=None, code=None, body=None):
    """A template of the warehouse (JSON text or object) under a code: code = kind (the default) replaces the built-in
    template of the kind, another code is a further variant (chosen by "match" or by template_code when printing).
    Empty body = the template is removed (code = kind: back to the built-in one)."""
    require_role(c, ctx, "office", "supervisor", "admin")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    empty = body is None or (isinstance(body, str) and not body.strip())
    if kind is None and not empty:                  # the kind from the template itself
        try:
            kind = (body if isinstance(body, dict) else json.loads(body)).get("kind")
        except (ValueError, AttributeError):
            checked(body, None)                     # says what is wrong with the JSON
    code = str(code or kind or "").strip().lower()
    if not _CODE.match(code):
        raise DomainError("bad_payload", "Template code: 1–30 small letters, digits, - or _")
    p = {"w": warehouse_id, "c": code}
    if empty:
        c.execute(f"DELETE FROM {S}.label_template WHERE warehouse_id = %(w)s AND code = %(c)s", p)
        return {"warehouse_id": warehouse_id, "code": code, "own": False}
    builtin_template(kind)
    if code in label_layout.KINDS and code != kind:
        raise DomainError("bad_payload", "Template code {code} is the built-in template of kind {code}", code=code)
    t = checked(body, kind)
    p.update(b=json.dumps(t, ensure_ascii=False, indent=1), u=ctx.user_id, k=kind)
    if not c.execute(f"UPDATE {S}.label_template SET kind = %(k)s, body = %(b)s, updated_by = %(u)s, updated_at = "
                     f"{_now(c)} WHERE warehouse_id = %(w)s AND code = %(c)s", p):
        insert(c, "label_template", dict(warehouse_id=warehouse_id, code=code, kind=kind, body=p["b"],
                                         updated_by=ctx.user_id), returning=False)
    return {"warehouse_id": warehouse_id, "code": code, "kind": kind, "own": True, "name": t.get("name")}


def _now(c):
    from .core import NOW
    return NOW[c.dialect]


# ------------------------------------------------------------------ printers

def upsert_printer(c, ctx, *, warehouse_id, code, name, address, dpi=203, is_active=True):
    """A label printer of the warehouse: address = host or IP with an optional :port (9100 by default)."""
    require_role(c, ctx, "office", "supervisor", "admin")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, Msg("Warehouse {id}", id=warehouse_id))
    code = str(code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_\-]{1,20}", code):
        raise DomainError("bad_payload", "Printer code: 1–20 letters, digits, - or _")
    address = str(address or "").strip()
    if not _ADDRESS.match(address) or (":" in address and not 1 <= int(address.rsplit(":", 1)[1]) <= 65535):
        raise DomainError("bad_payload", "Printer address is a host or IP with an optional :port ({address})",
                          address=address)
    if int(dpi) not in (203, 300, 600):
        raise DomainError("bad_payload", "Printer resolution is 203, 300 or 600 dpi")
    name = str(name or "").strip()[:200] or code
    p = {"w": warehouse_id, "c": code}
    pid = c.scalar(f"SELECT id FROM {S}.printer WHERE warehouse_id = %(w)s AND code = %(c)s", p)
    vals = dict(name=name, address=address, dpi=int(dpi), is_active=bool(is_active))
    if pid is None:
        pid = insert(c, "printer", dict(warehouse_id=warehouse_id, code=code, **vals))
    else:
        c.execute(f"UPDATE {S}.printer SET name = %(name)s, address = %(address)s, dpi = %(dpi)s, "
                  "is_active = %(is_active)s WHERE id = %(id)s", {**vals, "id": pid})
    return {"printer_id": pid, "code": code}


def _printer(c, wh, code):
    """An active printer of the warehouse by code; without a code the setting label_printer, otherwise the only
    active printer of the warehouse. None = no printer (the job waits for a reprint)."""
    code = (code or "").strip().upper() or setting(c, wh, "label_printer")
    if code:
        p = c.one(f"SELECT * FROM {S}.printer WHERE warehouse_id = %(w)s AND code = %(c)s", {"w": wh, "c": code})
        if p is None or not p.is_active:
            raise DomainError("not_found", "Printer {code} is not an active printer of this warehouse", code=code)
        return p
    rows = c.all(f"SELECT * FROM {S}.printer WHERE warehouse_id = %(w)s AND is_active = %(t)s", {"w": wh, "t": True})
    return rows[0] if len(rows) == 1 else None


# ------------------------------------------------------------------ parcel codes

def next_sscc(c, wh):
    """A new parcel code: sscc_prefix + serial number from sscc_seq + GS1 check digit (18 digits). A number already
    used by a parcel (labels from elsewhere) is skipped."""
    prefix = setting(c, wh, "sscc_prefix")
    width = 17 - len(prefix)
    nxt = "SELECT nextval('stowmesh.sscc_seq')" if c.dialect == "postgresql" else \
        "SELECT NEXT VALUE FOR stowmesh.sscc_seq"
    for _ in range(100):
        n = int(c.scalar(nxt))
        if n >= 10 ** width:
            raise DomainError("sscc_exhausted", "Parcel codes behind prefix {prefix} are used up — set a new sscc_prefix",
                              prefix=prefix)
        body = prefix + str(n).zfill(width)
        code = body + barcodes.check_digit(body)
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.parcel WHERE sscc = %(s)s", {"s": code}) and \
                not c.scalar(f"SELECT COUNT(*) FROM {S}.parcel_label WHERE sscc = %(s)s", {"s": code}):
            return code
    raise DomainError("sscc_exhausted", "No free parcel code behind prefix {prefix}", prefix=prefix)


def label_order(c, sscc):
    """The order a printed parcel label belongs to (None = not printed by the system or without an order)."""
    return c.scalar(f"SELECT outbound_order_id FROM {S}.parcel_label WHERE sscc = %(s)s", {"s": sscc})


# ------------------------------------------------------------------ data of labels

def _local_now(c, wh):
    tz = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}) or "UTC"
    try:
        return dt.datetime.now(ZoneInfo(tz)).replace(tzinfo=None)
    except (KeyError, ValueError):
        return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _json(v):
    if v is None:
        return {}
    return v if isinstance(v, dict) else json.loads(v)


def _goods(c, order_id):
    """Weight and volume of the goods the order will carry (allocated + picked) — unknown values count as 0."""
    r = c.one(f"""
SELECT SUM((ol.qty_allocated + ol.qty_picked) * COALESCE(i.weight_kg, 0)) AS kg,
       SUM((ol.qty_allocated + ol.qty_picked) * COALESCE(i.volume_l, 0)) AS l
  FROM {S}.outbound_line ol LEFT JOIN {S}.item i ON i.id = ol.item_id
 WHERE ol.order_id = %(o)s AND ol.status <> 'cancelled'""", {"o": order_id})
    return Decimal(r.kg or 0), Decimal(r.l or 0)


def order_data(c, order):
    """Fields of a parcel label of the order (without parcel.*): warehouse, now, order, ship_to."""
    wh = c.one(f"SELECT code, name FROM {S}.warehouse WHERE id = %(w)s", {"w": order.warehouse_id})
    kg, _ = _goods(c, order.id)
    digits = re.findall(r"\d+", order.erp_doc_no or "")
    areas = sorted(a for a in parts.order_areas(c, order.id) if a)
    return {
        "now": _local_now(c, order.warehouse_id),
        "warehouse": {"code": wh.code, "name": wh.name},
        "order": {"doc_no": order.erp_doc_no, "short_no": digits[-1][-4:] if digits else "",
                  "customer": order.customer_ref, "carrier": order.carrier_code, "channel": order.channel,
                  "weight_kg": kg.quantize(Decimal("0.001")) if kg else None, "areas": " ".join(areas),
                  "note": order.note, "due": order.due_at, "id": order.id, "attrs": _json(order.attrs)},
        "ship_to": _json(order.ship_to),
    }


def estimate_parcels(c, order_id):
    """release_labels = auto: parcels by the volume and weight of the goods and the largest parcel type (at least 1)."""
    kg, litres = _goods(c, order_id)
    t = c.one(f"SELECT volume_l, max_kg FROM {S}.parcel_type WHERE volume_l IS NOT NULL "
              "ORDER BY volume_l DESC, code")
    if t is None:
        return 1
    n = math.ceil(litres / (Decimal(t.volume_l) * FILL_RATIO)) if litres else 1
    if t.max_kg and kg:
        n = max(n, math.ceil(kg / Decimal(t.max_kg)))
    return max(1, min(MAX_PARCEL_LABELS, n))


def _job(c, ctx, wh, printer, kind, rows, order_id=None, code=None):
    """A print job of the rows (data of single labels) in the step's transaction; it is sent after the commit. Each label
    gets its template by pick (code = one template for all); template_code of the job = the template of its labels."""
    own = own_templates(c, wh, kind)
    dpi = printer.dpi if printer else 203
    used, parts_ = set(), []
    try:
        for d in rows:
            k, templ = pick(own, kind, d, code)
            used.add(k)
            parts_.append(label_zpl.label(label_layout.layout(templ, d, dpi)))
    except label_layout.TemplateError as e:
        raise DomainError("bad_template", e.args[0] if e.args and isinstance(e.args[0], Msg) else str(e)) from None
    body = "".join(parts_)
    jid = insert(c, "print_job", dict(warehouse_id=wh, printer_id=printer.id if printer else None, kind=kind,
                                      template_code=used.pop() if len(used) == 1 else None,
                                      outbound_order_id=order_id, label_count=len(rows), body=body, dpi=dpi,
                                      status="queued" if printer else "failed", created_by=ctx.user_id,
                                      error=None if printer else "No printer is set (setting label_printer)"))
    if printer is not None:
        queue = getattr(c, "print_jobs", None)
        if queue is not None:
            queue.append(jid)
    return jid


def parcel_labels(c, ctx, order, count, printer, code=None):
    """count new parcel labels of the order: new codes, data, one print job. Returns (job id, codes)."""
    data = order_data(c, order)
    codes = [next_sscc(c, order.warehouse_id) for _ in range(count)]
    rows = [{**data, "parcel": {"sscc": s, "gs1": f"(00){s}", "no": i + 1, "count": count}}
            for i, s in enumerate(codes)]
    jid = _job(c, ctx, order.warehouse_id, printer, "parcel", rows, order_id=order.id, code=code)
    for s in codes:
        insert(c, "parcel_label", dict(sscc=s, warehouse_id=order.warehouse_id, outbound_order_id=order.id,
                                       print_job_id=jid), returning=False)
    return jid, codes


def on_release(c, ctx, orders):
    """Z88: parcel labels of released orders by the setting release_labels (0 = none, N per order, auto = estimate).
    A missing printer does not stop the release — the job is failed with the reason and the office prints it again."""
    if not orders:
        return {}
    wh = orders[0].warehouse_id
    mode = setting(c, wh, "release_labels")
    if mode == "0":
        return {}
    try:
        printer = _printer(c, wh, None)
    except DomainError:
        printer = None
    out = {}
    for o in orders:
        n = estimate_parcels(c, o.id) if mode == "auto" else int(mode)
        out[o.id] = parcel_labels(c, ctx, o, n, printer)[1]
    return out


def print_parcel_labels(c, ctx, *, order_id, count=1, printer_code=None, template_code=None):
    """More parcel labels of an order from the office or the packing table (new codes); template_code = a template of
    the warehouse instead of the one chosen by "match"."""
    order = lock(c, "outbound_order", order_id, Msg("Order"))
    n = int(count)
    if not 1 <= n <= MAX_PARCEL_LABELS:
        raise DomainError("bad_qty", "1 to {n} parcel labels at once", n=MAX_PARCEL_LABELS)
    if order.status in ("shipped", "cancelled", "cancel_pending"):
        raise DomainError("bad_state", "Order {doc} is {status}", doc=order.erp_doc_no, status=order.status)
    printer = _printer(c, order.warehouse_id, printer_code)
    if printer is None:
        raise DomainError("no_printer", "Choose a printer (the warehouse has none or more of them)")
    jid, codes = parcel_labels(c, ctx, order, n, printer, template_code)
    return {"job_id": jid, "codes": codes}


def label_rows(c, wh, kind, codes=None, item_ids=None):
    """Data of item, location or tag labels — the same choice as the PDF labels (labels.py)."""
    from .labels import _codes, tag_codes
    p = {"w": wh}
    if kind == "item":
        ids = list(dict.fromkeys(int(x) for x in item_ids or ()))
        if not ids or len(ids) > 1000:
            raise DomainError("bad_payload", "Give 1 to {n} items", n=1000)
        rows = {r.id: r for r in c.all(f"SELECT i.id, i.sku, i.name, (SELECT MIN(b.barcode) FROM {S}.item_barcode b "
                                        f"WHERE b.item_id = i.id) AS barcode FROM {S}.item i "
                                        f"WHERE i.id IN ({in_list('i', ids, p)})", p)}
        missing = [x for x in ids if x not in rows]
        if missing:
            raise DomainError("not_found", "The items do not exist: {ids}", ids=", ".join(map(str, missing[:20])))
        return [{"item": {"sku": rows[i].sku, "name": rows[i].name, "barcode": rows[i].barcode}} for i in ids]
    codes = tag_codes(c, codes) if kind == "tag" else _codes(codes)
    if kind == "location":
        rows = {r.code: r for r in c.all(f"SELECT l.code, z.name AS zone FROM {S}.location l LEFT JOIN {S}.zone z "
                                         f"ON z.id = l.zone_id WHERE l.warehouse_id = %(w)s AND l.kind <> 'tag' "
                                         f"AND l.code IN ({in_list('c', codes, p)})", p)}
        missing = [x for x in codes if x not in rows]
        if missing:
            raise DomainError("not_found", "The locations are not in the warehouse: {codes}",
                              codes=", ".join(missing[:20]))
        return [{"location": {"code": x, "zone": rows[x].zone}} for x in codes]
    if kind == "tag":
        rows = {r.code: r for r in c.all(f"""
SELECT l.code, i.sku, i.name,
       (SELECT MIN(lt.received_at) FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id WHERE st.location_id = l.id)
       AS received_at
  FROM {S}.location l LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE l.kind = 'tag' AND l.code IN ({in_list('c', codes, p)})""", p)}
        out = []
        for x in codes:
            r = rows.get(x)
            item = {"sku": r.sku, "name": r.name} if r is not None and r.sku else {}
            out.append({"tag": {"code": x, "received": r.received_at if r is not None else None}, "item": item})
        return out
    raise DomainError("bad_payload", "Label kind is item, location or tag (parcel labels: print_parcel_labels)")


def print_labels(c, ctx, *, warehouse_id, kind, codes=None, item_ids=None, printer_code=None, template_code=None):
    """Item, location or tag labels on a printer of the warehouse (the same choice as the PDF labels)."""
    printer = _printer(c, warehouse_id, printer_code)
    if printer is None:
        raise DomainError("no_printer", "Choose a printer (the warehouse has none or more of them)")
    rows = label_rows(c, warehouse_id, kind, codes, item_ids)
    return {"job_id": _job(c, ctx, warehouse_id, printer, kind, rows, code=template_code), "labels": len(rows)}


def reprint_job(c, ctx, *, job_id, printer_code=None):
    """A job again (the same codes, e.g. the printer was off or the labels got damaged), optionally on another printer."""
    job = lock(c, "print_job", job_id, Msg("Print job"))
    if job.status in ("queued", "sending"):
        raise DomainError("bad_state", "Print job {id} is still being sent", id=job.id)
    old = c.one(f"SELECT * FROM {S}.printer WHERE id = %(p)s", {"p": job.printer_id}) if job.printer_id else None
    printer = _printer(c, job.warehouse_id, printer_code) if printer_code or old is None else old
    if printer is None or not printer.is_active:
        raise DomainError("no_printer", "Choose a printer (the warehouse has none or more of them)")
    # the ZPL is made in dots of the resolution of the job (AI review v19 S8: also when the same printer was set to
    # another resolution since); a job from before print_job.dpi has the resolution of its printer
    made = job.dpi or (old.dpi if old else 203)
    if printer.dpi != made:
        raise DomainError("bad_printer", "Printer {code} has another resolution — print the labels anew",
                          code=printer.code)
    c.execute(f"UPDATE {S}.print_job SET printer_id = %(p)s, status = 'queued', error = NULL WHERE id = %(id)s",
              {"p": printer.id, "id": job.id})
    queue = getattr(c, "print_jobs", None)
    if queue is not None:
        queue.append(job.id)
    return {"job_id": job.id, "printer": printer.code, "labels": job.label_count}


# ------------------------------------------------------------------ preview and sending

def preview_pdf(c, wh, kind, templ=None, rows=None, code=None):
    """PDF preview of labels: the given template (from the editor), the warehouse's template of the code, or the one
    chosen for each row; real rows or sample data."""
    if templ is not None:
        templ = checked(templ, kind)
        return render_layouts([label_layout.layout(templ, d) for d in (rows or [SAMPLE])])
    own = own_templates(c, wh, kind)
    if not rows:
        return render_layouts([label_layout.layout(pick(own, kind, None, code)[1], SAMPLE)])
    return render_layouts([label_layout.layout(pick(own, kind, d, code)[1], d) for d in rows])


def job_preview_pdf(c, job_id):
    """PDF of a parcel job by its codes (the office sees what went to the printer)."""
    job = one(c, f"SELECT * FROM {S}.print_job WHERE id = %(j)s", {"j": job_id}, Msg("Print job {id}", id=job_id))
    if job.kind != "parcel" or job.outbound_order_id is None:
        raise DomainError("bad_payload", "A preview is only of a parcel job")
    order = c.one(f"SELECT * FROM {S}.outbound_order WHERE id = %(o)s", {"o": job.outbound_order_id})
    codes = c.column(f"SELECT sscc FROM {S}.parcel_label WHERE print_job_id = %(j)s ORDER BY sscc", {"j": job.id})
    data = order_data(c, order)
    rows = [{**data, "parcel": {"sscc": s, "gs1": f"(00){s}", "no": i + 1, "count": len(codes)}}
            for i, s in enumerate(codes)]
    code = job.template_code
    if code and code != "parcel" and code not in own_templates(c, job.warehouse_id, "parcel"):
        code = None                                   # the template was removed since: the one chosen now
    return preview_pdf(c, job.warehouse_id, "parcel", rows=rows, code=code)


class MaybePrinted(OSError):
    """The printer took the connection and stopped answering during sending: some labels may have come out."""


def claim_token():
    """Who took a print job or a carrier request: the computer, the process and the claim."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"[:100]


def _tcp(address, data):
    host, _, port = address.partition(":")
    with socket.create_connection((host, int(port or PORT)), timeout=TIMEOUT_S) as s:
        try:
            s.sendall(data)
        except OSError as e:
            raise MaybePrinted(f"{type(e).__name__}: {e}") from e


def send_jobs(db, job_ids):
    """Sends queued jobs after the commit, each claimed in its own short transaction (two processes never send one job
    twice; claimed_at, claimed_by). A printer that failed is not tried again in the same call. A job that may have
    printed (MaybePrinted) fails with MAYBE and is not sent again by the scheduler. db.print_transport replaces TCP
    (tests)."""
    transport = getattr(db, "print_transport", None) or _tcp
    dead, out = set(), {}
    for jid in job_ids:
        token = claim_token()
        with db.begin() as c:
            if not c.execute(f"UPDATE {S}.print_job SET status = 'sending', tries = tries + 1, "
                             f"claimed_at = {_now(c)}, claimed_by = %(t)s WHERE id = %(j)s AND status = 'queued'",
                             {"j": jid, "t": token}):
                continue
            job = c.one(f"SELECT j.body, p.address, p.id AS printer_id FROM {S}.print_job j "
                        f"JOIN {S}.printer p ON p.id = j.printer_id WHERE j.id = %(j)s", {"j": jid})
        err, maybe = ("the printer did not answer before" if job.printer_id in dead else None), False
        if err is None:
            try:
                transport(job.address, job.body.encode("utf-8"))
            except OSError as e:
                maybe = isinstance(e, MaybePrinted)
                err = (f"{MAYBE} — the printer stopped answering during sending; reprint only if the labels did not "
                       f"come out ({e})" if maybe else f"{type(e).__name__}: {e}")[:500]
                dead.add(job.printer_id)
                log.warning("print job %s to %s failed: %s", jid, job.address, err)
        with db.begin() as c:                   # only the job this call took (also when given up as stuck meanwhile)
            p = {"j": jid, "t": token, "e": err, "n": MAX_TRIES}
            if err is None:
                c.execute(f"UPDATE {S}.print_job SET status = 'sent', error = NULL, sent_at = {_now(c)} "
                          "WHERE id = %(j)s AND claimed_by = %(t)s AND status IN ('sending', 'failed')", p)
            else:
                c.execute(f"UPDATE {S}.print_job SET status = 'failed', error = %(e)s"
                          + (", tries = %(n)s" if maybe else "") +
                          " WHERE id = %(j)s AND claimed_by = %(t)s AND status = 'sending'", p)
        out[jid] = "sent" if err is None else "failed"
    return out


def retry_failed(db):
    """Scheduler: jobs nobody took after the commit (queued — the process stopped between the commit and sending) and
    failed jobs with a printer and fewer than MAX_TRIES attempts are sent. A job in sending longer than STALE_S may
    have printed: it fails with MAYBE and waits for a person's reprint (review v18 H3)."""
    with db.begin() as c:
        for jid in c.column(f"SELECT id FROM {S}.print_job WHERE status = 'sending' AND (claimed_at IS NULL "
                            f"OR claimed_at < {SECONDS_AGO[c.dialect]}) ORDER BY id", {"age": STALE_S}):
            log.warning("print job %s stuck in sending — given up, it may have printed", jid)
            c.execute(f"UPDATE {S}.print_job SET status = 'failed', tries = %(n)s, error = %(e)s "
                      "WHERE id = %(j)s AND status = 'sending'",
                      {"n": MAX_TRIES, "j": jid, "e": f"{MAYBE} — sending did not finish; reprint only if the labels "
                                                      "did not come out"})
        ids = c.column(f"SELECT id FROM {S}.print_job WHERE printer_id IS NOT NULL AND (status = 'queued' "
                       "OR (status = 'failed' AND tries < %(n)s)) ORDER BY id", {"n": MAX_TRIES})
        for part in (ids[i:i + 500] for i in range(0, len(ids), 500)):
            p = {"n": MAX_TRIES}
            c.execute(f"UPDATE {S}.print_job SET status = 'queued' WHERE id IN ({in_list('j', part, p)}) "
                      "AND status = 'failed' AND tries < %(n)s", p)
    return send_jobs(db, ids) if ids else {}
