"""B3.4 (review v19 #2): the warehouses a person works in (table user_warehouse; no row = every warehouse).

The server enforces them in one place for every command (check_command: the warehouse of each document, place, tag or
row the command names) and for reads (the warehouse_id of a list is checked, a list without it shows only the person's
warehouses; a document of another warehouse is "does not exist", the same as a foreign ERP document, M22).
"""
import inspect
import logging

from ..core import S, in_list, normalize_code
from .errors import ApiError

log = logging.getLogger("stowmesh.api")


def allowed(c, user_id):
    """The warehouses of a user, or None = every warehouse (no row, a device token, a service account)."""
    if user_id is None:
        return None
    return frozenset(c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": user_id})) or None


def _one(table, key="id"):
    return f"SELECT warehouse_id FROM {S}.{table} WHERE {key} = %(v)s"


_INBOUND = _one("inbound_order")
# the warehouse of what a parameter of a command names (one row; a list parameter is checked item by item)
TARGET = {
    "location_id": _one("location"), "to_location_id": _one("location"), "cart_location_id": _one("location"),
    "location_ids": _one("location"),
    "order_id": _one("outbound_order"), "order_ids": _one("outbound_order"),
    "inbound_order_id": _INBOUND,
    "inbound_line_id": f"SELECT o.warehouse_id FROM {S}.inbound_line l JOIN {S}.inbound_order o ON o.id = l.order_id "
                       "WHERE l.id = %(v)s",
    "part_id": f"SELECT o.warehouse_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o ON o.id = rp.order_id "
               "WHERE rp.id = %(v)s",
    "count_id": _one("count_doc"), "count_location_id": _one("count_location"), "new_goods_id": _one("new_goods"),
    "parcel_id": _one("parcel"), "sscc": _one("parcel", "sscc"), "check_id": _one("parcel_check"), "task_id": _one("task"),
    "stock_id": _one("stock"), "run_id": _one("pick_run"), "wave_id": _one("wave"), "shipment_id": _one("shipment"),
    "loan_id": _one("loan"), "batch_id": _one("difference_batch"), "tag_return_id": _one("tag_return"),
    "job_id": _one("print_job"), "rule_id": _one("putaway_zone_rule"), "request_id": _one("replan_request"),
    "refused_step_id": f"SELECT COALESCE(warehouse_id, -1) FROM {S}.refused_step WHERE id = %(v)s",   # none known = not theirs
    "tag_code": f"SELECT warehouse_id FROM {S}.location WHERE code = %(v)s AND kind = 'tag'",
}
# order_id of receiving and returns is a receipt (inbound_order), elsewhere an order (outbound_order)
INBOUND_MODULES = {"receipt", "returns"}


# parameters whose meaning depends on the command: here they are codes of tags
TAG_CODES = {("undo_tag_adoption", "code"), ("print_labels", "codes")}


def _target(module, name):
    if name == "order_id" and module in INBOUND_MODULES:
        return _INBOUND
    return TARGET.get(name)


def _refuse(name, what):
    log.warning("refused: %s in a foreign warehouse (%s)", name, what)
    raise ApiError(403, "forbidden", "You do not work in this warehouse")


def check_command(db, who, name, fn, kw):
    """Refuses a command naming anything of a warehouse the person does not work in. A person of one warehouse need not
    send warehouse_id where it is optional: it is theirs."""
    mine = who.warehouses
    if who.user_id is None or mine is None:
        return
    with db.connect() as c:
        params = inspect.signature(fn).parameters
        if "warehouse_id" in params and kw.get("warehouse_id") is None and len(mine) == 1:
            kw["warehouse_id"] = next(iter(mine))
        module = fn.__module__.rsplit(".", 1)[-1]
        for key, value in kw.items():
            if value is None:
                continue
            if key in ("warehouse_id", "warehouse_ids"):
                foreign = [w for w in (value if isinstance(value, list) else [value]) if w not in mine]
                if foreign:
                    _refuse(name, f"{key}={foreign}")
                continue
            tag = key == "tag_code" or ((name, key) in TAG_CODES and kw.get("kind") in (None, "tag"))
            sql = TARGET["tag_code"] if tag else _target(module, key)
            if sql is None:
                continue
            for v in (value if isinstance(value, list) else [value]):
                wh = c.scalar(sql, {"v": normalize_code(v) if tag else v})
                if wh is not None and wh not in mine:
                    _refuse(name, f"{key}={v}")


def warehouse_of(db, who, fn, kw):
    """The warehouse of what a command names (for the record of a refused step), or None when nothing tells it."""
    with db.connect() as c:
        module = fn.__module__.rsplit(".", 1)[-1]
        whs = c.column(f"SELECT id FROM {S}.warehouse")
        if kw.get("warehouse_id") in whs:
            return kw["warehouse_id"]
        for key, value in kw.items():
            sql = _target(module, key)
            if sql is None or value is None or isinstance(value, list):
                continue
            wh = c.scalar(sql, {"v": normalize_code(value) if key == "tag_code" else value})
            if wh in whs:
                return wh
        mine = who.warehouses or whs
        return next(iter(mine)) if len(mine) == 1 else None


def mine(request, who):
    """The warehouses of the caller of a read (None = every one), read with the token (Principal.warehouses)."""
    return who.warehouses if who.user_id is not None else None


def list_filter(request, who, warehouse_id, column, key="wh"):
    """The condition of a list read on the warehouse: (" AND column …", params), ("", {}) = none. The asked warehouse
    must be the caller's; without it only the caller's warehouses."""
    whs, p = mine(request, who), {}
    if warehouse_id is not None:
        if whs is not None and warehouse_id not in whs:
            _refuse(request.url.path, f"warehouse_id={warehouse_id}")
        p[key] = warehouse_id
        return f" AND {column} = %({key})s", p
    if whs is None:
        return "", p
    return f" AND {column} IN ({in_list(key, sorted(whs), p)})", p


def filter_value(request, who, warehouse_id):
    """The warehouse filter of a list read as a value: the asked warehouse (it must be the caller's), the caller's
    warehouses as a list, or None = every warehouse."""
    whs = mine(request, who)
    if warehouse_id is not None:
        if whs is not None and warehouse_id not in whs:
            _refuse(request.url.path, f"warehouse_id={warehouse_id}")
        return warehouse_id
    return sorted(whs) if whs is not None else None


def check_asked(request, who, warehouse_id):
    """A read of one warehouse (warehouse_id given or None = the read decides): refused when it is not the caller's.
    Returns the warehouse to use: the asked one, or the only one of the caller."""
    whs = mine(request, who)
    if whs is None:
        return warehouse_id
    if warehouse_id is None:
        return next(iter(whs)) if len(whs) == 1 else None
    if warehouse_id not in whs:
        _refuse(request.url.path, f"warehouse_id={warehouse_id}")
    return warehouse_id


def check_row(request, who, warehouse_id, message="The document does not exist", **kw):
    """A document read by its ID: one of a warehouse the caller does not work in does not exist for them (M22)."""
    whs = mine(request, who)
    if whs is not None and warehouse_id is not None and warehouse_id not in whs:
        raise ApiError(404, "not_found", message, **kw)


def check_tags(c, request, who, codes):
    """Codes of tags in a read or a print: a tag of a warehouse the caller does not work in does not exist for them."""
    if mine(request, who) is None:
        return
    for code in dict.fromkeys(normalize_code(x) for x in codes or ()):
        check_row(request, who, c.scalar(TARGET["tag_code"], {"v": code}), "Tag {code} is not in the system", code=code)


# the warehouse of the document of an ERP message (every aggregate_kind of core.emit); NULL = none known
MESSAGE_WAREHOUSE = f"""CASE m.aggregate_kind
    WHEN 'inbound_order' THEN (SELECT x.warehouse_id FROM {S}.inbound_order x WHERE x.id = m.aggregate_id)
    WHEN 'outbound_order' THEN (SELECT x.warehouse_id FROM {S}.outbound_order x WHERE x.id = m.aggregate_id)
    WHEN 'difference_batch' THEN (SELECT x.warehouse_id FROM {S}.difference_batch x WHERE x.id = m.aggregate_id)
    WHEN 'stock' THEN (SELECT x.warehouse_id FROM {S}.stock x WHERE x.id = m.aggregate_id)
    WHEN 'stock_issue' THEN (SELECT x.warehouse_id FROM {S}.stock_issue x WHERE x.id = m.aggregate_id) END"""


def message_filter(request, who, p, key="mwh"):
    """The condition of a list of ERP messages: only of the caller's warehouses ("" = every one)."""
    whs = mine(request, who)
    return "" if whs is None else f"({MESSAGE_WAREHOUSE}) IN ({in_list(key, sorted(whs), p)})"


def check_message(c, request, who, message_id):
    """An ERP message of a document of another warehouse (or of none known) does not exist for the caller."""
    whs = mine(request, who)
    if whs is not None and c.scalar(f"SELECT {MESSAGE_WAREHOUSE} FROM {S}.outbox_message m WHERE m.id = %(id)s",
                                    {"id": message_id}) not in whs:
        raise ApiError(404, "not_found", "Message {id} does not exist", id=message_id)
