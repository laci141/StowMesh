"""Shared helpers of the domain layer: writes, locks, states, stock, movements, messages, settings.

Lock order in the whole system (B10, D3), within a table by id:
    outbound order -> order line -> (task of the line) -> allocation -> stock (in one statement) -> stock in parcel -> parcel
A picking task is changed only by the holder of the lock of its line (tasks.py), so it is not locked separately.
A location is not locked; the exception is the row of a tag when the tag is moved (Z31) — no other step locks it.
"""
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID
from zoneinfo import ZoneInfo

from .db import MS, MY, PG
from .i18n import Msg, tr

S = "stowmesh"
PICKABLE = ("storage", "pick")

# MariaDB: the session has time_zone +00:00 (db.MY_SESSION) — NOW(6) and CURRENT_DATE are in UTC like stored times
NOW = {PG: "now()", MS: "SYSDATETIMEOFFSET()", MY: "NOW(6)"}
SECONDS_AGO = {PG: "now() - make_interval(secs => %(age)s)", MS: "DATEADD(second, -%(age)s, SYSDATETIMEOFFSET())",
               MY: "NOW(6) - INTERVAL %(age)s SECOND"}       # the time %(age)s seconds ago
LOCK_AFTER_TABLE = {PG: "", MS: " WITH (UPDLOCK, ROWLOCK)", MY: ""}
LOCK_AT_END = {PG: " FOR NO KEY UPDATE", MS: "", MY: " FOR UPDATE"}   # K17, Z16: does not clash with KEY SHARE of the FK check on INSERT

LABEL_SHEETS = ("a4_3x8", "a4_2x7", "a4_4x10", "roll_62x29", "roll_62x40", "roll_62x60", "roll_100x50")    # Z94: sheets of label PDFs (web)

DEFAULTS = {          # warehouse settings (table setting) when the customer has not set them
    "pick_count_pct": "0",          # Z30: percentage of picks with a cycle count on the location where the picker stands
    "pick_count_cooldown_days": "90",  # Z30: a whole location is offered during picking if nobody counted it this many days
    "surplus_pct": "100",           # Z21: a surplus over this % of the expected quantity is written as held
    "surplus_qty": "50",            # Z21: … with 0 expected, over this many pieces
    "low_qty_confirm": "3",         # Z30: with a remainder ≤ N the scanner asks "X left?"
    "tags_enabled": "0",            # Z31: tags are used in the warehouse
    "signal_half_life_days": "14",  # Z30: half-life of the suspicion score
    "recount_daily": "20",          # Z30: capacity of the daily recount list
    "recount_min_score": "1",       # Z30: score threshold for the list
    "later_limit": "3",             # Z22: "Later" from this many different people = recount
    "live": "0",                    # Z26: once operation is live, the initial stock cannot be written
    "returns_unannounced": "1",     # Z40: a worker may create a return without an ERP document
    "return_damaged_hold": "DAMAGED",  # Z40: hold for damaged goods from a return
    "receipt_damaged_hold": "DAMAGED",  # Z67: hold for goods damaged at receipt from a supplier
    "issue_unannounced": "1",       # Z63: issue without an ERP document (supervisor, office)
    "hold_erp_codes": "",           # Z68: hold codes the ERP is told about (stock.hold_changed), comma separated
    "loan_days": "0",               # Z64: default due date of a loan in days (0 = no due date)
    "pick_help_places": "15",       # V-D5: an order in progress with at least this many places gets help (0 = no)
    "count_check": "1",             # Z81: count with checks — decide missing items, recount mismatches blind
    "parcel_check_block": "0",      # V-C1: a parcel with a check difference is not packed or shipped until resolved
    "short_release": "now",         # Z87: an order lacking goods is released shortened: now / wait / N hours
    "sscc_prefix": "0000000",       # Z88: extension digit + GS1 company prefix of parcel codes printed by the system
    "release_labels": "0",          # Z88: parcel labels printed at release: 0 = no, N per order, auto = estimate
    "label_printer": "",            # Z88: printer (code) of parcel labels printed at release
    "receipt_location": "",         # Z92: location of goods received without a scanned place ("" = the place is scanned)
    "foreign_tag_pattern": "",      # Z93: regular expression (whole code) of labels printed outside Stowmesh — such a code
                                    # becomes a tag on its first use, like an adopted one (Z72); "" = only TG… and adopted
    "label_sheet": "a4_3x8",        # Z94: sheet of label PDFs from the web offered first (the printer of the warehouse)
    "putaway_reserve_min": "15",    # review v19 M3: an empty place suggested to an item is held for it this many minutes
                                    # (another item does not get it); 0 = not held
    "putaway_new_item": "none",     # B1 variant 3: an item lying nowhere that no putaway rule sends to a zone gets no
                                    # suggestion (none — the worker scans a place) or the empty place nearest to its goods
    "abc_days": "90",               # B1 variant 3: ABC class of an item by its picks and issues of this many days
    "abc_split": "80,95",           # … A = the items making the first 80 % of those lines, B up to 95 %, C the rest
    "offline_max_steps": "2000",    # B2 offline: steps a scanner keeps without network for a person (0 = none: online only)
    "offline_max_hours": "8",       # … nor longer than this many hours since the oldest of them
    "notify_emails": "",            # B3.9: e-mail notifications of the office to these addresses (empty = off)
    "notify_events": "erp,short,new_goods,refused",   # … about these events (alerts.EVENTS)
    "notify_erp_wait_hours": "2",   # … a message the ERP adapter has not taken for this many hours (the adapter stopped)
    "notify_new_goods_hours": "24",  # … new goods waiting longer than this many hours
    "loans_enabled": "1",           # B4: loans of equipment (lend); returning a loan made before always works
    "batch_move": "items",          # B4: Batch move on the scanner: items = tags and items (1 pc / count), tags = tags only,
                                    # off = not offered
    "receipt_part_min": "60",       # Z35: a part of an open receipt goes to the ERP this many minutes after its first scan;
                                    # 0 = only by hand and when the receipt is closed
    "receipt_location_shelf": "1",  # B4: the receipt location may be a shelf place (its goods are not allocated, A5);
                                    # 0 = only a place of the kind receiving
    "profile": "",                  # B4: workshop / distribution changes only the defaults below (PROFILES); "" = none
    # docs/behaviour.md 3.5: picking (waves, runs, grouping, route)
    "pick_grouping": "none",        # highest level of grouping shipments: none, pick, handling_unit, parcel
    "pick_group_key": "customer,ship_to,ship_date",  # what makes a shipment (fields of the order, attrs.X)
    "pick_release": "manual",       # default release: manual / continuous ("Next work" builds a run)
    "pick_assign": "pull",          # pull = the picker takes a run, push = the supervisor assigns it
    "pick_abandon_min": "30",       # an idle run goes back to the pool after this many minutes
    "route_start": "",              # code of the location where a run starts (empty = the first stop)
    "route_end": "",                # code of the location where a run ends (empty = the last stop)
    "pick_alloc": "fifo",           # choice of stock: fifo / distance (closer to the route, within a tolerance of days)
    "pick_alloc_days": "0",         # with distance: how many days newer a lot may overtake an older one
    "pick_min_life_days": "0",      # FEFO: only a lot with at least this many days to its best-before date is allocated
    "pick_stop_s": "15",            # estimated time per stop until the space model sets it
    "pick_speed_mps": "1.0",        # walking speed for edges given only in metres
    "route_version": "0",           # version of the space model (every change gives a new one; path cache)
}
BATCH_MOVE = ("off", "tags", "items")    # B4: values of batch_move, the strictest first
PROFILES = {          # B4 (review v19 #2): the profile of a warehouse changes only defaults — a value set by hand wins;
                      # both profiles name the same settings (tests/test_profile.py); abc_* and offline_* are the
                      # same for every kind of warehouse (Z99)
    "workshop": {     # a small workshop store: a few people, a label on every piece, issues and loans without a document
        "tags_enabled": "1", "putaway_reserve_min": "0", "putaway_new_item": "none", "issue_unannounced": "1",
        "loans_enabled": "1", "batch_move": "items", "receipt_location_shelf": "1",
        "pick_abandon_min": "30",
    },
    "distribution": {  # a distribution warehouse: many people, zones, ERP documents for everything leaving
        "tags_enabled": "0", "putaway_reserve_min": "15", "putaway_new_item": "nearest", "issue_unannounced": "0",
        "loans_enabled": "0", "batch_move": "tags", "receipt_location_shelf": "0",
        "pick_abandon_min": "120",      # a picker without network behind a rack does not lose the run (review v20 B5)
    },
}


class DomainError(Exception):
    """A refused step. signals/replans are written in a separate transaction after the step is rolled back (Z30, Z38).

    message is an English template with named fields passed as keyword arguments, e.g.
    DomainError("bad_location", "Location {code} is not active", code=loc.code); str(e) is the English text,
    e.message_in(lang) the translation (stowmesh/i18n.py)."""

    def __init__(self, code, message, /, *, signals=None, replans=None, data=None, **fields):
        self.msg = message if isinstance(message, Msg) and not fields else Msg(message, **fields)
        super().__init__(str(self.msg))
        self.code = code
        self.signals = signals or []
        self.replans = replans or []
        self.data = data or {}

    def message_in(self, lang):
        return tr(self.msg, lang)


class Retry(Exception):
    """Data read before locking changed meanwhile — run() repeats the whole transaction (Z14, Z25)."""


@dataclass(frozen=True)
class Ctx:
    """Who and from where — written into movements and history."""
    user_id: int
    device_id: int | None = None
    session_id: int | None = None
    client_step_id: UUID | None = None
    client_time: datetime | None = None
    inbox: bool = False          # Z57: a step of an ERP message — its own step space, not the device's
    scan_time: datetime | None = None   # the time the device gave when client_time was moved to the start of the session
    item_id: int | None = None   # the item the person had in hand (review v22 A5)

    @property
    def scanned(self):
        """When the step was really done — to compare with what others wrote meanwhile (late steps, design 20)."""
        return self.scan_time or self.client_time

    @property
    def step_scope(self):
        return 0 if self.inbox else self.device_id

    def named(self, kw):
        """The arguments of a refused step with the item it was done with, whatever its numbers of rows mean now."""
        return kw if self.item_id is None or kw.get("item_id") is not None else {**kw, "item_id": self.item_id}


class _DbNow:
    """Column value = the current time of the database (NOW[dialect]), not a parameter."""


DBNOW = _DbNow()


def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def j(v):
    """Result of a command as a JSON-compatible value (stored in client_command)."""
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    if isinstance(v, dict):
        return {k: j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [j(x) for x in v]
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, UUID):
        return str(v)
    return v


# ------------------------------------------------------------------ SQL helpers

def _value(c, name, v, params):
    if v is DBNOW:
        return NOW[c.dialect]
    params[name] = v
    return f"%({name})s"


def insert(c, table, values, *, returning=True):
    """INSERT; returning=True returns the new id (PG and MariaDB RETURNING, SQL Server OUTPUT).
    Tables with a trigger (stock_movement, status_history) only returning=False."""
    params = {}
    cols = ", ".join(values)
    vals = ", ".join(_value(c, k, v, params) for k, v in values.items())
    if not returning:
        c.execute(f"INSERT INTO {S}.{table} ({cols}) VALUES ({vals})", params)
        return None
    if c.dialect in (PG, MY):
        return c.scalar(f"INSERT INTO {S}.{table} ({cols}) VALUES ({vals}) RETURNING id", params)
    return c.scalar(f"INSERT INTO {S}.{table} ({cols}) OUTPUT INSERTED.id VALUES ({vals})", params)


def sets(c, values, params):
    return ", ".join(f"{k} = {_value(c, k, v, params)}" for k, v in values.items())


def update(c, table, row_id, values):
    p = {"row_id": row_id}
    return c.execute(f"UPDATE {S}.{table} SET {sets(c, values, p)} WHERE id = %(row_id)s", p)


def in_list(prefix, values, params):
    names = []
    for i, v in enumerate(values):
        params[f"{prefix}{i}"] = v
        names.append(f"%({prefix}{i})s")
    return ", ".join(names)


def one(c, sql, params, what):
    row = c.one(sql, params)
    if row is None:
        raise DomainError("not_found", "{what} does not exist", what=what)
    return row


def locked(c, table, where, params, order_by=""):
    """SELECT * with a write lock (PG FOR UPDATE, SQL Server UPDLOCK+ROWLOCK)."""
    return c.all(f"SELECT * FROM {S}.{table}{LOCK_AFTER_TABLE[c.dialect]} WHERE {where}"
                 f"{' ORDER BY ' + order_by if order_by else ''}{LOCK_AT_END[c.dialect]}", params)


def locked_each(c, table, where, params):
    """locked by another condition than the id, in the order of id (review v23 A3). SQL Server and MariaDB lock every row they
    read, not only those that match, and read a table with few rows whole in spite of an index: the step would wait for a
    row it does not need. So there the ids are read without a lock, then each row is locked by its id and the condition is
    checked again under the lock. A row added meanwhile is not seen, as on PostgreSQL."""
    if c.dialect == PG:
        return locked(c, table, where, params, "id")
    ids = c.column(f"SELECT id FROM {S}.{table} WHERE {where} ORDER BY id", params)
    return [r for i in ids for r in locked(c, table, f"id = %(row_id)s AND ({where})", {**params, "row_id": i})]


def lock(c, table, row_id, what):
    rows = locked(c, table, "id = %(id)s", {"id": row_id})
    if not rows:
        raise DomainError("not_found", "{what} {id} does not exist", what=what, id=row_id)
    return rows[0]


def lock_ids(c, table, ids):
    """Locks rows in the order of id (D3). SQL Server does not guarantee the lock order with IN … ORDER BY (Z16, L1),
    so there one by one in a loop by id; PostgreSQL in one statement."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    if c.dialect == MS:
        out = {}
        for i in ids:
            rows = locked(c, table, "id = %(id)s", {"id": i})
            if rows:
                out[i] = rows[0]
        return out
    p = {}
    return {r.id: r for r in locked(c, table, f"id IN ({in_list('k', ids, p)})", p, "id")}


def lock_stock(c, ids):
    return lock_ids(c, "stock", ids)


def lock_open(c, table, where, params):
    """Open rows matching a condition, locked: read without a lock → lock by id → verify the set (K10, K14).
    When a concurrent transaction closed a row or added a new one meanwhile, Retry — otherwise it would be missed."""
    sql = f"SELECT id FROM {S}.{table} WHERE status = 'open' AND {where}"
    rows = [r for r in lock_ids(c, table, c.column(sql, params)).values() if r.status == "open"]
    if sorted(c.column(sql, params)) != [r.id for r in rows]:
        raise Retry()
    return rows


# ------------------------------------------------------------------ stavy

def _history(c, ctx, entity, entity_id, frm, to, reason=None, sub_id=None):
    insert(c, "status_history", dict(
        entity=entity, entity_id=entity_id, sub_id=sub_id, from_status=frm, to_status=to, user_id=ctx.user_id,
        device_id=ctx.device_id, session_id=ctx.session_id, reason=reason), returning=False)


def check_transition(c, entity, frm, to, reason):
    if (entity, frm or "*", to) not in c.allowed:
        raise DomainError("bad_transition", "Transition not allowed {entity}: {frm} -> {to}", entity=entity, frm=frm or "*", to=to)
    if to in ("cancelled", "rejected") and not reason:
        raise DomainError("reason_required", "Transition of {entity} to {to} requires a reason", entity=entity, to=to)


def new_status(c, ctx, entity, row_id, status):
    check_transition(c, entity, None, status, None)
    _history(c, ctx, entity, row_id, None, status)


def set_status(c, ctx, entity, row_id, frm, to, reason=None, extra=None, sub_id=None):
    """State transition: checks it is allowed, writes the state (relative, with a guard) and history. entity = table."""
    if frm == to:
        if extra:
            update(c, entity, row_id, extra)
        return
    check_transition(c, entity, frm, to, reason)
    vals = {"status": to, **(extra or {})}
    if to in ("cancelled", "rejected"):
        vals["cancel_reason"] = reason
    p = {"row_id": row_id, "from_status": frm}
    n = c.execute(f"UPDATE {S}.{entity} SET {sets(c, vals, p)} WHERE id = %(row_id)s AND status = %(from_status)s", p)
    if n != 1:
        raise DomainError("concurrent_change", "{entity} {id} changed its state meanwhile", entity=entity, id=row_id)
    _history(c, ctx, entity, row_id, frm, to, reason, sub_id)


# ------------------------------------------------------------------ stock and movements

def move(c, ctx, kind, wh, item_id, lot_id, q, **refs):
    insert(c, "stock_movement", dict(
        kind=kind, warehouse_id=wh, item_id=item_id, lot_id=lot_id, qty=q, user_id=ctx.user_id,
        device_id=ctx.device_id, session_id=ctx.session_id, client_step_id=ctx.client_step_id,
        client_time=ctx.client_time, **refs), returning=False)
    if kind != "count":
        note_moved(c, item_id, refs.get("from_location_id"), refs.get("to_location_id"))


def note_moved(c, item_id, *location_ids):
    """Places × item whose goods this step moved — compared with the counts written since its scan (counting.late_moves)."""
    moved = getattr(c, "moved", None)
    if moved is not None:
        moved.update((loc, item_id) for loc in location_ids if loc is not None)


def stock_where(lot_id, location_id, parcel_id, hold, order_id=None):
    parts, p = ["lot_id = %(k_lot)s"], {"k_lot": lot_id}
    for col, v in (("location_id", location_id), ("parcel_id", parcel_id), ("hold_code", hold),
                   ("outbound_order_id", order_id)):
        if v is None:
            parts.append(f"{col} IS NULL")
        else:
            parts.append(f"{col} = %(k_{col})s")
            p[f"k_{col}"] = v
    return " AND ".join(parts), p


def find_stock(c, lot_id, location_id, parcel_id, hold):
    where, p = stock_where(lot_id, location_id, parcel_id, hold)
    return c.scalar(f"SELECT id FROM {S}.stock WHERE {where}", p)


def add_stock(c, ctx, wh, item_id, lot_id, q, *, location_id=None, parcel_id=None, hold=None, order_id=None):
    """Adds to a stock row (creates it). Z33: move_seq goes up with every change of qty.
    order_id = the outbound order of a piece in a shared parcel of a shipment (docs/behaviour.md 3.5)."""
    where, p = stock_where(lot_id, location_id, parcel_id, hold, order_id)
    rows = locked(c, "stock", where, p)
    if (rows[0].qty if rows else 0) + q > QTY_MAX:      # K1: CHECK of the stock row and movement, not a database error
        raise DomainError("bad_qty", "The stock row would have more than {max}", max=QTY_MAX)
    if rows:
        c.execute(f"UPDATE {S}.stock SET qty = qty + %(q)s, move_seq = move_seq + 1, version = version + 1, "
                  f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s", {"q": q, "id": rows[0].id})
        return rows[0].id
    tag_item = None
    if location_id is not None:
        loc = c.one(f"SELECT kind, tag_item_id FROM {S}.location WHERE id = %(id)s", {"id": location_id})
        if loc.kind == "tag":
            if loc.tag_item_id != item_id:
                raise DomainError("wrong_item", "The tag belongs to another item")
            tag_item = item_id
    vals = dict(warehouse_id=wh, item_id=item_id, lot_id=lot_id, location_id=location_id, parcel_id=parcel_id,
                outbound_order_id=order_id, tag_item_id=tag_item, hold_code=hold, qty=q)
    if hold is not None:
        vals.update(held_at=DBNOW, held_by=ctx.user_id)
    return insert(c, "stock", vals)


def take_stock(c, stock_id, q, *, allocated=False):
    """Takes from stock; allocated=True also from the allocated quantity in one statement (CHECK holds before and after)."""
    if allocated:
        sql = (f"UPDATE {S}.stock SET qty = qty - %(q)s, allocated_qty = allocated_qty - %(q)s, "
               f"move_seq = move_seq + 1, version = version + 1, updated_at = {NOW[c.dialect]} "
               "WHERE id = %(id)s AND allocated_qty >= %(q)s")
    else:
        sql = (f"UPDATE {S}.stock SET qty = qty - %(q)s, move_seq = move_seq + 1, version = version + 1, "
               f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s AND qty - allocated_qty >= %(q)s")
    if c.execute(sql, {"q": q, "id": stock_id}) != 1:
        raise DomainError("insufficient_stock", "Stock {id} does not have {qty} free", id=stock_id, qty=q)


def change_allocated(c, stock_id, delta):
    c.execute(f"UPDATE {S}.stock SET allocated_qty = allocated_qty + %(d)s, version = version + 1, "
              f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s", {"d": delta, "id": stock_id})


NO_ERP = "none"      # adapter "own master data": a warehouse without ERP, items and documents are created in Stowmesh (Z70)
# Z70: documents are created and confirmed in Stowmesh — adapter none, or doc_source wms with master data from a source
# that is only read (e.g. an attendance system: items and prices come in, documents are not written there)
LOCAL_DOCS = "(e.adapter = 'none' OR e.doc_source = 'wms')"


def no_erp(c, erp_system_id):
    """A system whose documents are created in Stowmesh (LOCAL_DOCS): messages are not written, documents waiting
    for the ERP are confirmed at once (Z70). Whether Stowmesh creates items is decided by own_master."""
    return erp_system_id is not None and bool(c.scalar(
        f"SELECT COUNT(*) FROM {S}.erp_system e WHERE e.id = %(e)s AND {LOCAL_DOCS}", {"e": erp_system_id}))


def own_master(c, erp_system_id):
    """Items are created and changed by the office in Stowmesh only in a system with adapter none; master data of
    another adapter is read-only (it comes in item messages)."""
    return c.scalar(f"SELECT adapter FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id}) == NO_ERP


def emit(c, erp_system_id, message_type, aggregate_kind, aggregate_id, payload, stock_effect=None,
         idempotency_key=None):
    """Message for the ERP in the same transaction (B9); seq within the document (the caller holds the document lock).
    Nothing is written for a system without ERP (adapter none, Z70).
    stock_effect = [(ERP item code, ±quantity)]: how the message changes stock in the ERP. A tool outside the WMS that
    compares stock with the ERP (Z61) computes goods in transit from it (messages the ERP has not confirmed yet) — every
    kind of message that changes stock must state it.
    idempotency_key = the key by which the ERP recognises a repeat (K6); without it a random one. Never the message id
    alone: after the database is restored from a backup the ids come again for other messages and the adapter would take
    them as already done (review v20 B4)."""
    if no_erp(c, erp_system_id):
        return
    if stock_effect is not None:
        eff = {}
        for code, q in stock_effect:
            eff[code] = eff.get(code, Decimal(0)) + D(q)
        payload = {**payload, "stock_effect": [{"erp_item_code": k, "qty": v} for k, v in sorted(eff.items()) if v]}
    p = {"erp": erp_system_id, "kind": aggregate_kind, "agg": aggregate_id}
    seq = c.scalar(f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {S}.outbox_message "
                   "WHERE erp_system_id = %(erp)s AND aggregate_kind = %(kind)s AND aggregate_id = %(agg)s", p)
    insert(c, "outbox_message", dict(erp_system_id=erp_system_id, message_type=message_type,
                                     aggregate_kind=aggregate_kind, aggregate_id=aggregate_id, seq=seq,
                                     payload=json.dumps(j(payload)),
                                     idempotency_key=idempotency_key or uuid.uuid4().hex),
           returning=False)


QTY_STEP = Decimal("0.001")          # all quantities and measures are NUMERIC(…, 3)
QTY_MAX = Decimal(1000000)           # CHECK of the quantity columns of stock and documents
MEASURE_MAX = Decimal("9999999.999")  # NUMERIC(10, 3): weight and volume
SUM_MAX = Decimal("999999999999.999")  # NUMERIC(15, 3): count on a location (Z7)


def quantity(x, *, zero=False, signed=False, maximum=QTY_MAX, what=Msg("Quantity")):
    """The only check of an input quantity (K1): a finite number with at most 3 decimals in the range of the column.
    More decimals would be rounded by the database differently at the source and at the target (goods from nothing)."""
    try:
        q = x if isinstance(x, Decimal) else Decimal(str(x).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise DomainError("bad_qty", "{what} is not a number ({value})", what=what, value=repr(x)) from None
    if isinstance(x, bool) or not q.is_finite():
        raise DomainError("bad_qty", "{what} is not a number ({value})", what=what, value=repr(x))
    if abs(q) > maximum:
        raise DomainError("bad_qty", "{what} is out of range (at most {max})", what=what, max=maximum)
    if q != q.quantize(QTY_STEP):
        raise DomainError("bad_qty", "{what} has at most 3 decimals ({q})", what=what, q=q)
    if (q < 0 and not signed) or (q == 0 and not zero):
        raise DomainError("bad_qty", "{what} must be non-negative ({q})" if zero else "{what} must be positive ({q})",
                          what=what, q=q)
    return q.quantize(QTY_STEP)


def has_role(c, user_id, *roles):
    p = {"u": user_id}
    return c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role IN ({in_list('r', roles, p)})",
                    p) > 0


def works_in(c, user_id, warehouse_id):
    """Refuses to give work of a warehouse to a person who does not work in it (B3.4; no row = every warehouse)."""
    whs = c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": user_id})
    if whs and warehouse_id not in whs:
        raise DomainError("forbidden", "The person does not work in this warehouse")


def own_places(c, user_id, goods, since=None):
    """Of places x items [(location_id, item_id)] those in the warehouses the person works in (B3.4; no row = every one),
    or worked in at the time since: the goods were really carried there by a person moved elsewhere while offline. A
    change older than a week is not looked at - the time comes from the device."""
    whs = set(c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": user_id}))
    if not whs or not goods:
        return goods
    p = {}
    at = {r.id: r.warehouse_id for r in c.all(
        f"SELECT id, warehouse_id FROM {S}.location WHERE id IN ({in_list('l', sorted({x for x, _ in goods}), p)})", p)}
    if since is not None and set(at.values()) - whs:
        since = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
        for x in c.column(f"SELECT payload FROM {S}.event_log WHERE event_type = 'user_warehouses' AND user_id = %(u)s "
                          "AND occurred_at >= %(t)s", {"u": user_id, "t": max(since, datetime.now(timezone.utc) - timedelta(days=7))}):
            before = (x if isinstance(x, dict) else json.loads(x))["from"]
            if not before:
                return goods
            whs |= set(before)
    return {(x, i) for x, i in goods if at.get(x) in whs}


def require_role(c, ctx, *roles):
    if not has_role(c, ctx.user_id, *roles):
        raise DomainError("forbidden", "The step requires the role {roles}", roles=" / ".join(roles))


def location(c, location_id):
    return one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, Msg("Location {id}", id=location_id))


def effective(c, location_id):
    """E2: kind, zone and route of a location; for a tag those of its parent."""
    return one(c, f"SELECT * FROM {S}.location_effective WHERE id = %(id)s", {"id": location_id},
               Msg("Location {id}", id=location_id))


def goods_target(c, loc, wh):
    """M3: may goods go here by an ordinary movement (receipt, putaway, move, return from a parcel, initial stock)?
    An active location of the same warehouse; not a loan location (only lending goes there) nor a cart of a live picking
    run (only its collection), nor a tag on them. Z92: a cart without a run is an ordinary location of a move (goods on
    the way to their places). Returns the effective location (for a tag its parent; U15: it must be active)."""
    if not loc.is_active or loc.warehouse_id != wh:
        raise DomainError("bad_location", "Location {code} is not an active location of this warehouse", code=loc.code)
    eff = effective(c, loc.id)
    if not eff.is_active:
        raise DomainError("bad_location", "Tag {code} is on an inactive location", code=loc.code)
    if eff.effective_kind == "loan":
        raise DomainError("bad_location", "{code} is a loan location — goods go there only by lending", code=loc.code)
    if eff.effective_kind == "cart":
        lock(c, "location", eff.effective_id, Msg("Cart"))       # start_run locks the cart too: one of them waits
        if c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE cart_location_id = %(l)s "
                    "AND status IN ('open', 'assigned', 'in_progress')", {"l": eff.effective_id}):
            raise DomainError("cart_busy", "Cart {code} has a picking run in progress", code=eff.effective_code)
    return eff


def setting(c, wh, name):
    ov = getattr(c, "setting_overrides", None)          # simulation (picksim): settings as input, nothing written
    if ov and (wh, name) in ov:
        return ov[(wh, name)]
    got = {r.name: r.value for r in c.all(f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s "
                                          "AND name IN (%(n)s, 'profile')", {"w": wh, "n": name})}
    return got[name] if name in got else default_of(got.get("profile"), name)


def default_of(profile, name):
    """B4: the value of a setting not set by hand — from the profile of the warehouse, else core.DEFAULTS."""
    return PROFILES.get(profile or "", {}).get(name, DEFAULTS[name])


def receipt_location_id(c, wh):
    """Z92: the location of goods received without a scanned place (setting receipt_location), None = not set — or no
    longer an active location of the warehouse (review v19 #2 A27: deactivated, renamed outside Stowmesh; the callers
    refuse with the reason, lost_receipt_location)."""
    code = setting(c, wh, "receipt_location")
    return c.scalar(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s AND is_active = %(t)s "
                    "AND kind NOT IN ('tag', 'cart', 'loan')", {"w": wh, "c": code, "t": True}) if code else None


def receipt_place(c, wh, location_id):
    """Z92: the place of a receipt — the scanned one, or without a scan the receipt location of the warehouse."""
    if location_id is not None:
        return location_id
    got = receipt_location_id(c, wh)
    if got is None:
        lost_receipt_location(c, wh)
        raise DomainError("place_required", "Scan the place of the goods — the warehouse has no receipt location "
                          "(setting receipt_location)")
    return got


def lost_receipt_location(c, wh):
    """Review v19 T11: the setting names a location the warehouse no longer has (renamed or removed outside Stowmesh) —
    refused with the reason instead of silently asking for a scanned place."""
    code = setting(c, wh, "receipt_location")
    if code:
        raise DomainError("bad_setting", "The receipt location {code} (setting receipt_location) is no longer a location "
                          "of the warehouse — fix the setting", code=code)


MAX_DEPTH = 64           # Y6: JSON nesting (recursive processing would crash at ~1 000 levels — 500)


def bad_text(v, max_depth=MAX_DEPTH):
    """M12/U3: text the database will not store — a NUL character (PostgreSQL) or a lone half of a UTF-16 pair (e.g. an
    emoji cut by UTF-16 length; it cannot be encoded to UTF-8). Goes through keys and nested values too (no recursion);
    Y6: nesting over max_depth is an error too. Returns the description of the error or None."""
    stack = [(v, 0)]
    while stack:
        x, depth = stack.pop()
        if isinstance(x, str):
            if "\x00" in x:
                return Msg("The text contains a NUL character")
            try:
                x.encode("utf-8")
            except UnicodeEncodeError:
                return Msg("The text contains an invalid character (a lone half of a UTF-16 pair)")
        elif isinstance(x, (dict, list, tuple)):
            if depth >= max_depth:
                return Msg("The data is nested deeper than {depth} levels", depth=MAX_DEPTH)
            items = [y for kv in x.items() for y in kv] if isinstance(x, dict) else x
            stack.extend((y, depth + 1) for y in reversed(items))
    return None


def normalize_code(code):
    """Z11: a code from the ERP/scanner — trimmed, NFC, upper case only for ASCII."""
    import unicodedata
    s = unicodedata.normalize("NFC", str(code).strip())
    return "".join(ch.upper() if ch.isascii() else ch for ch in s)


_AIM = re.compile(r"^\][A-Za-z][0-9A-Za-z]")             # symbology identifier, e.g. ]E0, ]C1, ]d2


def raw_scan(code):
    """Text from the scanner without the symbology identifier and control characters (GS, CR, LF); case stays."""
    return _AIM.sub("", "".join(ch for ch in str(code).strip() if ch >= " ")).strip()


def scanned_code(code):
    """Code of a location or tag from the scanner: raw_scan, then normalize_code."""
    return normalize_code(raw_scan(code))


def barcode_candidates(code):
    """Forms under which a scanned item barcode may be stored.

    GS1 data (#2 A11: AI 01 or 02 in any order, Digital Link) → its GTIN-14; an 11-digit UPC-A without the leading zero;
    a GTIN is compared also without leading zeros (EAN-8, UPC-A, EAN-13, GTIN-14 are one number)."""
    from . import gs1
    s = raw_scan(code)
    out = [s]
    data = gs1.parse(code)
    digits = (data and data["gtin"]) or gs1.gtin_of_upc11(s) or s
    if digits.isdigit() and len(digits) in (8, 12, 13, 14):
        g = digits.zfill(14)
        for n in (14, 13, 12, 8):
            if not g[:14 - n].strip("0"):
                out.append(g[14 - n:])
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ tags (Z31)

def tag_check_digit(n9):
    """Check digit (Luhn) of a 9-digit serial number."""
    total = 0
    for i, ch in enumerate(reversed(n9)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def tag_code(n):
    n9 = f"{n:09d}"
    return "TG" + n9 + tag_check_digit(n9)


def gtin_valid(code):
    """An EAN-8, UPC-A, EAN-13 or GTIN-14 with a correct GS1 check digit."""
    s = str(code)
    if not (s.isascii() and s.isdigit() and len(s) in (8, 12, 13, 14)):
        return False
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(s[:-1])))
    return (10 - total % 10) % 10 == int(s[-1])


_P_ATOM = re.compile(r"\\[dw.-]|\[(?:\\[dw-]|[^\]\\\[])+\]|[A-Za-z0-9-]|\.")
_P_QUANT = re.compile(r"[?*+]|\{[0-9]{1,2}(?:,[0-9]{1,2})?\}")
PATTERN_LIMITS = {"repeats": 8, "open": 2, "groups": 6, "branches": 16}


def simple_pattern(v):
    """The pattern of foreign labels is a simple shape — characters, classes [..], \\d, \\w, one
    character repeated (?, *, +, {m}, {m,n}), groups and | only without a repeat after a group (a repeated group is how
    a pattern gets slow), a few repeats and branches. Anything else (back references, look-arounds, flags) is refused."""
    i, depth, n = 0, 0, dict.fromkeys(PATTERN_LIMITS, 0)
    while i < len(v):
        if v.startswith("(?:", i) or v[i] == "(":
            i += 3 if v.startswith("(?:", i) else 1
            depth += 1
            n["groups"] += 1
            continue
        if v[i] == ")":
            i += 1
            depth -= 1
            if depth < 0 or _P_QUANT.match(v, i):
                return False
            continue
        if v[i] == "|":
            i += 1
            n["branches"] += 1
            continue
        if v[i] in "^$" and i in (0, len(v) - 1):
            i += 1
            continue
        m = _P_ATOM.match(v, i)
        if m is None:
            return False
        i = m.end()
        q = _P_QUANT.match(v, i)
        if q:
            i = q.end()
            n["repeats"] += 1
            n["open"] += q.group() in ("*", "+")
            if _P_QUANT.match(v, i):                    # a*? a** a*+
                return False
    return depth == 0 and all(n[k] <= PATTERN_LIMITS[k] for k in n)


def foreign_tag_patterns(c, wh=None):
    """Z93: the patterns of labels printed outside Stowmesh — setting foreign_tag_pattern of the warehouse wh (review v19
    H2: a setting of one warehouse does not apply in another); wh=None = of all warehouses (the scanner's quick guess)."""
    out = []
    sql = f"SELECT DISTINCT value FROM {S}.setting WHERE name = 'foreign_tag_pattern'"
    for v in (c.column(sql + " AND warehouse_id = %(w)s", {"w": wh}) if wh is not None else c.column(sql)):
        try:
            if v and simple_pattern(v):     # set_setting refuses others; an old value written before is ignored
                out.append(re.compile(v))
        except re.error:
            pass
    return out


def foreign_tag_shape(c, code, wh=None):
    """Z93 + review v19 H2: the code has the shape of a foreign label of the warehouse and is not a valid EAN/GTIN (a
    maker's barcode with a correct check digit is never taken for a label automatically). Only a code that can be a
    label (_FOREIGN_CODE, at most 20 characters) is compared."""
    return (_FOREIGN_CODE.fullmatch(code) is not None and not gtin_valid(code)
            and any(p.fullmatch(code) for p in foreign_tag_patterns(c, wh)))


_FOREIGN_CODE = re.compile(r"[A-Z0-9-]{1,20}")    # tag_import_ck1


def adopt_foreign_tag(c, ctx, code, wh=None):
    """Z93: a code of the shape of labels printed outside Stowmesh (of the warehouse wh) is adopted on its first use
    (tag_import, source 'scan') — unless it is a location, a barcode, an SKU (a scan would not be unambiguous) or a valid
    EAN/GTIN. True = adopted."""
    if ctx is None or ctx.user_id is None or not _FOREIGN_CODE.fullmatch(code) or re.fullmatch(r"TG[0-9]{10}", code):
        return False
    if not foreign_tag_shape(c, code, wh):
        return False
    p = {"c": code}
    if (c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE kind <> 'tag' AND code = %(c)s", p)
            or c.scalar(f"SELECT COUNT(*) FROM {S}.item_barcode WHERE barcode = %(c)s", p)
            or c.scalar(f"SELECT COUNT(*) FROM {S}.item WHERE sku = %(c)s", p)):
        return False
    insert(c, "tag_import", dict(code=code, source="scan", imported_by=ctx.user_id), returning=False)
    return True


def parse_tag(c, code, ctx=None, wh=None, lookup=False, adopt=False):
    """Checks the form, the check digit and that the code was printed (Z31); an adopted foreign code (Z72) must be in
    tag_import. A code of the shape of labels printed outside Stowmesh (of the warehouse wh) is adopted only when the
    person said it is a new label stuck now (adopt, with ctx — AI review v19 #2 A3: a misread maker's code must not
    become a tag for good); without it the step is refused with adopt_needed, the app asks and sends it again.
    lookup = the caller only looks an existing tag up: a code of the foreign shape not adopted yet is returned too,
    so the caller says "not in the system" like with any other tag (review v19 M6). Returns the tag code."""
    code = normalize_code(code)
    if len(code) != 12 or not code.startswith("TG") or not code[2:].isdigit():
        if code and c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": code}):
            return code
        foreign = bool(_FOREIGN_CODE.fullmatch(code)) and foreign_tag_shape(c, code, wh)
        if foreign and lookup:
            return code
        if foreign and adopt and adopt_foreign_tag(c, ctx, code, wh):
            return code
        if foreign and not adopt:
            raise DomainError("adopt_needed", "{code} is not a label of the warehouse yet — confirm it as a new label",
                              code=code)
        raise DomainError("bad_tag", "{code} is not a tag code", code=code)
    if tag_check_digit(code[2:11]) != code[11]:
        raise DomainError("bad_tag", "Tag {code} has a wrong check digit", code=code)
    n = int(code[2:11])
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_print WHERE first_no <= %(n)s AND last_no >= %(n)s", {"n": n}):
        raise DomainError("tag_not_printed", "Tag {code} was not printed by this system", code=code)
    return code


def find_tag(c, code):
    return c.one(f"SELECT * FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": code})


def refuse_waiting_tag(c, code):
    """Review v19 V1: a tag of goods waiting in the queue of new goods is claimed by that row — no other receipt, move
    or return creates it (pairing takes it over by the row; the row is no longer waiting then)."""
    if c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE tag_code = %(t)s AND status = 'waiting'", {"t": code}):
        raise DomainError("tag_used", "Tag {tag} already waits in the queue of new goods — stick a new one", tag=code)


# ------------------------------------------------------------------ allocations

def repoint_allocation(c, ctx, a, new_stock_id, q, reason="relocated"):
    """Moves q of the open remainder of allocation a to another stock row: the old one shrinks or closes, a new one
    is created (allocation.stock_id never changes). The order line does not change. The caller holds the locks of
    the allocation and of both stock rows. Returns the id of the new allocation."""
    rest = a.qty - a.picked_qty - a.short_qty
    if q > rest or q <= 0:
        raise DomainError("over_pick", "Allocation {id} has {rest} open, not {q}", id=a.id, rest=rest, q=q)
    shrink_allocation(c, ctx, a, q, reason)
    change_allocated(c, a.stock_id, -q)
    nid = insert(c, "allocation", dict(outbound_line_id=a.outbound_line_id, order_id=a.order_id, stock_id=new_stock_id,
                                       item_id=a.item_id, warehouse_id=a.warehouse_id, task_id=a.task_id, qty=q,
                                       created_by=ctx.user_id))
    new_status(c, ctx, "allocation", nid, "open")
    change_allocated(c, new_stock_id, q)
    return nid


def finish_replans(c, alloc_id):
    """An allocation closed (picked, moved, released) while a replan request waits on it, e.g. a swap for a colleague who
    scanned its goods: run() processes the request right after the commit - it lapses and the orders move on. Otherwise
    it stayed open until the scheduler took it (found by the chaos test of review v20: 12_replan_closed_allocation)."""
    waiting = getattr(c, "new_replans", None)
    if waiting is not None:
        waiting += [r for r in c.column(f"SELECT id FROM {S}.replan_request WHERE status = 'open' AND (allocation_id = "
                                        "%(a)s OR for_allocation_id = %(a)s) ORDER BY id", {"a": alloc_id})
                    if r not in waiting]


def shrink_allocation(c, ctx, a, q, reason):
    """Shrinks the open remainder of an allocation by q (stock and line unchanged): nothing picked = cancelled,
    else qty = picked + short -> done, or just a smaller qty."""
    done = a.picked_qty + a.short_qty
    if a.qty - q == done:
        if done == 0:
            set_status(c, ctx, "allocation", a.id, "open", "cancelled", reason)
        else:
            set_status(c, ctx, "allocation", a.id, "open", "done", extra={"qty": done})
        finish_replans(c, a.id)
    else:
        if c.execute(f"UPDATE {S}.allocation SET qty = qty - %(q)s WHERE id = %(id)s AND status = 'open' "
                     "AND qty - %(q)s >= picked_qty + short_qty", {"q": q, "id": a.id}) != 1:
            raise DomainError("concurrent_change", "Allocation {id} changed meanwhile", id=a.id)


# ------------------------------------------------------------------ signals (Z30)

SIGNAL_WEIGHT = {
    "pick_short": 3, "not_found": 3, "later_repeated": 2, "empty_denied": 3, "low_qty_mismatch": 2,
    "found_here": 3, "inactive_tag_scan": 2, "wrong_item_scan": 2, "other_location_pick": 2, "manual_entry": 1,
    "count_difference": 2, "incomplete_count": 1, "side_effect": 1,
}


def signal(c, ctx, wh, location_id, item_id, kind, note=None, weight=None, count_location_id=None):
    insert(c, "stock_signal", dict(warehouse_id=wh, location_id=location_id, item_id=item_id, kind=kind,
                                   weight=D(weight if weight is not None else SIGNAL_WEIGHT[kind]),
                                   user_id=ctx.user_id, device_id=ctx.device_id, count_location_id=count_location_id,
                                   client_step_id=ctx.client_step_id, note=note), returning=False)


@dataclass
class Signal:
    """A signal that is written even when the step is refused (in a separate transaction)."""
    wh: int
    location_id: int
    item_id: int | None
    kind: str
    note: str | None = None


@dataclass
class Replan:
    wh: int
    location_id: int
    item_id: int
    allocation_id: int | None
    reason: str
    writeoff_qty: Decimal = field(default=Decimal(0))
    count_id: int | None = None
    qty: Decimal | None = None                  # reserved_by_other: how much the requester needs (K8)
    for_allocation_id: int | None = None        # reserved_by_other: the requester's allocation to swap with


def same_replan(c, r):
    """An open request of the same kind for the same allocation: a swap (K8) only with the same requester (M19),
    the others without a requester. Returns its id or None."""
    if r.allocation_id is None:
        return None
    p = {"a": r.allocation_id}
    if r.for_allocation_id is None:
        mine = "for_allocation_id IS NULL"
    else:
        mine, p["f"] = "for_allocation_id = %(f)s", r.for_allocation_id
    return c.scalar(f"SELECT MIN(id) FROM {S}.replan_request WHERE allocation_id = %(a)s AND status = 'open' "
                    f"AND {mine}", p)


def add_replan(c, ctx, r):
    """Replan request (Z25); the same open one for the same allocation is not doubled."""
    if same_replan(c, r):
        return None
    rid = insert(c, "replan_request", dict(warehouse_id=r.wh, location_id=r.location_id, item_id=r.item_id,
                                           allocation_id=r.allocation_id, writeoff_qty=r.writeoff_qty, reason=r.reason,
                                           count_id=r.count_id, qty=r.qty, for_allocation_id=r.for_allocation_id,
                                           created_by=ctx.user_id))
    new_status(c, ctx, "replan_request", rid, "open")
    created = getattr(c, "new_replans", None)
    if created is not None:                     # run() processes them separately after the step commits (M1)
        created.append(rid)
    return rid


# S1: a request that competes with re-allocation for free goods (its allocation still waits for a replacement, or a
# count write-off); a swap with a requester (reserved_by_other) does not need free goods. Alias r = replan_request.
CONTESTING_REPLAN = (f"r.status = 'open' AND r.reason <> 'reserved_by_other' AND (r.allocation_id IS NULL OR EXISTS ("
                     f"SELECT 1 FROM {S}.allocation ra WHERE ra.id = r.allocation_id AND ra.status = 'open'))")


def cancel_replans(c, ctx, alloc_ids, reason):
    """S3: open replan requests of allocations that are no longer open (released by a cancellation or a new version)
    are cancelled — otherwise they would block re-allocation of the item and the checker would report
    12_replan_closed_allocation. The caller holds the allocation locks; a request is locked after them (as in
    process_replan)."""
    ids = sorted(set(alloc_ids))
    if not ids:
        return []
    p = {}
    lst = in_list("a", ids, p)
    rows = c.column(f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                    f"AND (r.allocation_id IN ({lst}) OR r.for_allocation_id IN ({lst})) "
                    f"AND (EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.id = r.allocation_id AND a.status <> 'open') "
                    f"OR EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.id = r.for_allocation_id AND a.status <> 'open'))",
                    p)
    out = []
    for req in lock_ids(c, "replan_request", rows).values():
        if req.status == "open":
            set_status(c, ctx, "replan_request", req.id, "open", "cancelled", reason, extra={"done_at": DBNOW})
            out.append(req.id)
    return out


def local_today(c, wh):
    """Today of the warehouse: the time of the database (UTC) in warehouse.time_zone. A best-before date is a day of
    the warehouse, not of the database server (review v17 V4)."""
    tz = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}) or "UTC"
    now = c.scalar(f"SELECT {NOW[c.dialect]}")
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(ZoneInfo(tz)).date()


def fresh_from(c, wh, life_days=0):
    """SQL expression for P1 (FEFO): the earliest best-before date of a lot that may still go out = today of the
    warehouse + life_days. A lot with a smaller best_before is expired (with life_days 0) or too short."""
    day = local_today(c, wh) + timedelta(days=int(life_days))
    return f"CAST('{day.isoformat()}' AS DATE)"       # a date object — never text from outside


def expired_lot(c, wh, lot_id):
    """The lot is past its best-before date by the day of its warehouse (it is not issued)."""
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.lot WHERE id = %(l)s AND best_before < {fresh_from(c, wh)}",
                         {"l": lot_id}))


def open_writeoff(c, location_id, item_id):
    """E4: a shortage admitted by a count that still waits for replanning (not applied to stock)."""
    return D(c.scalar(f"SELECT COALESCE(SUM(writeoff_qty), 0) FROM {S}.replan_request "
                      "WHERE location_id = %(l)s AND item_id = %(i)s AND status = 'open'",
                      {"l": location_id, "i": item_id}))


def snapshot(c, location_id, item_id):
    """Z3, Z33, E4: (remainder − pending write-off, content version) for (location/tag, item)."""
    r = c.one(f"SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(move_seq), 0) AS v FROM {S}.stock "
              "WHERE location_id = %(l)s AND item_id = %(i)s", {"l": location_id, "i": item_id})
    return D(r.q) - open_writeoff(c, location_id, item_id), int(r.v)
