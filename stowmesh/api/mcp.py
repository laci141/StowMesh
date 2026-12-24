"""MCP server (Model Context Protocol, JSON-RPC 2.0 over HTTP POST /mcp) for the queue of new goods (Z86).

An AI assistant on behalf of a person from the office reviews waiting new goods with photos, finds similar items and processes
or rejects the row. Login is a usual user token (Authorization: Bearer …, e.g. `python -m stowmesh.api
service MCP-OFFICE office`) — MCP may exactly what that user may through /v1 (roles of commands from commands.ROLES).
Processing has a preview mode (writes nothing, tells what will happen) and apply. Neither a session nor initialize is needed.
"""
import base64
import json
import uuid

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..core import S, DomainError, in_list, setting
from ..domain import COMMANDS, run
from ..new_goods import _erp_kinds, _waiting_same, known_item
from . import new_goods as NG
from .auth import Principal, staff
from .commands import ROLES
from .errors import ApiError
from .warehouse_scope import check_command, check_row

router = APIRouter(tags=["mcp"])

PROTOCOL = "2025-06-18"
_INT = {"type": "integer"}
_STR = {"type": "string"}

TOOLS = [
    {"name": "new_goods_queue",
     "description": "New goods captured on the warehouse readers that wait for the office (oldest first): maker's "
                    "barcode, our tag, quantity, place where the goods lie (then processing receives them there), "
                    "note, who and when, number of photos. A row with item_id = goods not on a receipt: receipt_lines "
                    "are the ERP receipt lines of that item it can be paired with (the receipt it came with first). "
                    "status: waiting (default), done, rejected, all.",
     "inputSchema": {"type": "object", "properties": {"status": {"type": "string",
                                                                  "enum": ["waiting", "done", "rejected", "all"]},
                                                       "limit": _INT}}},
    {"name": "new_goods_photo",
     "description": "One photo of a new goods row (seq from 1) as an image — use it to recognise the product.",
     "inputSchema": {"type": "object", "properties": {"new_goods_id": _INT, "seq": _INT},
                     "required": ["new_goods_id", "seq"]}},
    {"name": "find_items",
     "description": "Items of the warehouse matching a text read from a photo or label: all words in SKU or name, or "
                    "an equal barcode, SKU or other code (order number, OE). Exact SKU/barcode hit comes first.",
     "inputSchema": {"type": "object", "properties": {"text": _STR}, "required": ["text"]}},
    {"name": "resolve_new_goods",
     "description": "Process a waiting row: item_id = an existing item, or sku + name (+ uom, category, tag_tracked) = "
                    "a new item of the warehouse's own master. The maker's barcode is learned to the item, photos go to "
                    "the item, a row with a place is received onto it; waiting rows with the same barcode go along. "
                    "Goods not on a receipt (row with item_id, an item of a warehouse with an ERP): give inbound_line_id = "
                    "one of the row's receipt_lines from new_goods_queue; it is received on that line of the ERP receipt. "
                    "An ERP item without a line is not received — it only gets the item and waits for its receipt. "
                    "mode=preview (default) writes nothing and says what would happen; mode=apply does it.",
     "inputSchema": {"type": "object", "properties": {
         "new_goods_id": _INT, "item_id": _INT, "sku": _STR, "name": _STR, "uom": _STR, "category": _STR,
         "tag_tracked": {"type": "boolean"}, "inbound_line_id": _INT, "note": _STR,
         "mode": {"type": "string", "enum": ["preview", "apply"]}},
         "required": ["new_goods_id"]}},
    {"name": "reject_new_goods",
     "description": "Reject a waiting row with a reason (mistake, duplicate, goods sent back); stock does not change.",
     "inputSchema": {"type": "object", "properties": {"new_goods_id": _INT, "note": _STR},
                     "required": ["new_goods_id", "note"]}},
]


class ToolError(Exception):
    pass


def _text(obj):
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False, indent=1, default=str)}]}


def _id(args, key, required=True):
    v = args.get(key)
    if v is None and not required:
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise ToolError(f"{key} must be an integer")
    return v


def _queue(request, who, args):
    status = args.get("status") or "waiting"
    if status not in ("waiting", "done", "rejected", "all"):
        raise ToolError("status: waiting, done, rejected or all")
    limit = max(1, min(int(args.get("limit") or 50), 500))
    rows = NG.new_goods(request=request, status=status, warehouse_id=None, barcode=None, limit=limit, who=who)["rows"]
    for r in rows:
        r["photos"] = len(r["photos"])
    return _text({"rows": rows})


def _photo(request, who, args):
    gid, seq = _id(args, "new_goods_id"), _id(args, "seq")
    with request.app.state.db.connect() as c:
        _own_row(c, request, who, gid)
        r = c.one(f"SELECT content_type, data FROM {S}.new_goods_photo WHERE new_goods_id = %(g)s AND seq = %(q)s",
                  {"g": gid, "q": seq})
    if r is None:
        raise ToolError(f"New goods {gid} has no photo {seq}")
    return {"content": [{"type": "image", "mimeType": r.content_type,
                         "data": base64.b64encode(bytes(r.data)).decode()}]}


def _find(request, who, args):
    text = (args.get("text") or "").strip()[:200]
    if not text:
        raise ToolError("text is empty")
    rows = NG.similar(request=request, q=text, who=who)["rows"]
    with request.app.state.db.connect() as c:
        hit = known_item(c, text)
    if hit is not None:
        rows = [r for r in rows if r["item_id"] != hit.id]
        rows.insert(0, {"item_id": hit.id, "sku": hit.sku, "name": hit.name, "exact": True})
    return _text({"rows": rows})


def _own_row(c, request, who, gid):
    """B3.4: new goods of a warehouse the person does not work in do not exist for them."""
    check_row(request, who, c.scalar(f"SELECT warehouse_id FROM {S}.new_goods WHERE id = %(g)s", {"g": gid}),
              "New goods {id} do not exist", id=gid)


def _command(request, who, name, **kw):
    """A command as through /v1: the same check of the warehouses of the person, then the domain step."""
    check_command(request.app.state.db, who, name, COMMANDS[name], kw)
    return _text(run(request.app.state.db, who.ctx(uuid.uuid4()), name, **kw))


def _allowed(who, command):
    if not who.roles & set(ROLES[command]):
        raise ToolError(f"Your user may not {command} (roles: {', '.join(sorted(ROLES[command]))})")


def _preview(request, who, args):
    gid = _id(args, "new_goods_id")
    with request.app.state.db.connect() as c:
        _own_row(c, request, who, gid)
        g = c.one(f"SELECT g.id, g.status, g.warehouse_id, g.barcode, g.tag_code, g.qty, g.item_id, g.location_id, "
                  f"l.code AS place FROM {S}.new_goods g LEFT JOIN {S}.location l ON l.id = g.location_id "
                  "WHERE g.id = %(g)s", {"g": gid})
        if g is None:
            raise ToolError(f"New goods {gid} does not exist")
        if g.status != "waiting":
            raise ToolError(f"New goods {gid} is already {g.status}")
        item_id = _id(args, "item_id", required=False)
        if item_id is None and not args.get("sku"):
            item_id = g.item_id
        line_id = _id(args, "inbound_line_id", required=False)
        if line_id is not None:
            ln = c.one(f"SELECT l.id, l.line_no, l.item_id, l.qty_expected, l.qty_received, o.erp_doc_no, o.warehouse_id "
                       f"FROM {S}.inbound_line l JOIN {S}.inbound_order o ON o.id = l.order_id WHERE l.id = %(l)s",
                       {"l": line_id})
            if ln is None:
                raise ToolError(f"Receipt line {line_id} does not exist")
            check_row(request, who, ln.warehouse_id, "Receipt line {id} does not exist", id=line_id)
            if item_id is not None and ln.item_id != item_id:
                raise ToolError(f"Receipt line {line_id} is for another item")
            if ln.warehouse_id != g.warehouse_id:
                raise ToolError(f"Receipt {ln.erp_doc_no} is for another warehouse")
            rest = ln.qty_expected - ln.qty_received
            if ln.qty_expected > 0 and g.qty > rest:          # #2 A17, as resolve_new_goods (receipt_line_full)
                raise ToolError(f"Line {ln.line_no} of receipt {ln.erp_doc_no} still takes {max(rest, 0).normalize():f}, the "
                                f"new goods are {g.qty.normalize():f} — perhaps received on it from the ramp; check the place, reject the "
                                "row or choose another line")
            item_id = ln.item_id
        if item_id is not None:
            it = c.one(f"SELECT id, sku, name, is_active FROM {S}.item WHERE id = %(i)s", {"i": item_id})
            if it is None:
                raise ToolError(f"Item {item_id} does not exist")
            item = {"item_id": it.id, "sku": it.sku, "name": it.name, "new": False, "active": bool(it.is_active)}
        else:
            if not args.get("sku") or not args.get("name"):
                raise ToolError("Give item_id of an existing item, or sku and name of a new one")
            taken = c.scalar(f"SELECT COUNT(*) FROM {S}.item WHERE sku = %(s)s", {"s": args["sku"].strip()})
            item = {"sku": args["sku"].strip(), "name": args["name"].strip(), "uom": args.get("uom") or "ks",
                    "category": args.get("category"), "tag_tracked": bool(args.get("tag_tracked")), "new": True,
                    "sku_taken": bool(taken)}
        ids = [g.id] + (_waiting_same(c, g.warehouse_id, g.barcode, g.id) if g.barcode and line_id is None else [])
        p = {}
        rows = c.all(f"SELECT g.id, g.qty, g.tag_code, l.code AS place FROM {S}.new_goods g LEFT JOIN {S}.location l "
                     f"ON l.id = g.location_id WHERE g.id IN ({in_list('g', ids, p)}) ORDER BY g.id", p)
        erp_only = line_id is None and item_id is not None and _erp_kinds(c, item_id) == (False, True)
        if erp_only and g.item_id is not None:
            raise ToolError("The item belongs to a warehouse with an ERP — give inbound_line_id, one of the row's "
                            "receipt_lines from new_goods_queue")
        fallback = setting(c, g.warehouse_id, "receipt_location") or None     # Z92: a row without a place goes here
        if fallback is None and any(r.place is None for r in rows):
            raise ToolError("A row has no place and the warehouse has no receipt location (setting receipt_location) "
                            "— it cannot be processed")
    out = {"preview": True, "item": item, "barcode_learned": g.barcode,
           "rows": [{"new_goods_id": r.id, "qty": r.qty, "tag_code": r.tag_code,
                     "received_on": None if erp_only else r.place or fallback, "waits_for_erp_receipt": erp_only,
                     "photos_to_item": True} for r in rows],
           "note": "Nothing written. Call again with mode=apply to do it."}
    if line_id is not None:
        out["receipt_line"] = {"inbound_line_id": ln.id, "erp_doc_no": ln.erp_doc_no, "line_no": ln.line_no,
                               "qty_expected": ln.qty_expected, "qty_received": ln.qty_received}
    return _text(out)


def _resolve(request, who, args):
    _allowed(who, "resolve_new_goods")
    if (args.get("mode") or "preview") != "apply":
        return _preview(request, who, args)
    kw = {"new_goods_id": _id(args, "new_goods_id"), "note": args.get("note")}
    if args.get("inbound_line_id") is not None:
        kw["inbound_line_id"] = _id(args, "inbound_line_id")
    if args.get("item_id") is not None:
        kw["item_id"] = _id(args, "item_id")
    elif args.get("sku") or args.get("name"):
        kw.update(sku=(args.get("sku") or "").strip(), name=(args.get("name") or "").strip(),
                  uom=args.get("uom") or "ks", category=args.get("category"), tag_tracked=bool(args.get("tag_tracked")))
    return _command(request, who, "resolve_new_goods", **kw)


def _reject(request, who, args):
    _allowed(who, "reject_new_goods")
    return _command(request, who, "reject_new_goods", new_goods_id=_id(args, "new_goods_id"),
                    note=args.get("note") or "")


def _call(request, who, name, args):
    if name == "new_goods_queue":
        return _queue(request, who, args)
    if name == "new_goods_photo":
        return _photo(request, who, args)
    if name == "find_items":
        return _find(request, who, args)
    if name == "resolve_new_goods":
        return _resolve(request, who, args)
    if name == "reject_new_goods":
        return _reject(request, who, args)
    raise ToolError(f"Unknown tool {name}")


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _handle(request, who, msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    rid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:                                   # a notification (notifications/initialized …) — without an answer
        return None
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "stowmesh", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(rid, -32602, "arguments must be an object")
        try:
            result = _call(request, who, params.get("name"), args)
        except (ToolError, DomainError, ApiError) as e:
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
    else:
        return _error(rid, -32601, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": rid, "result": result}


@router.post("/mcp", summary="MCP server (JSON-RPC 2.0): the queue of new goods for an AI assistant")
async def mcp(request: Request, who: Principal = Depends(staff)):
    try:
        body = json.loads(await request.body())
    except ValueError:
        return JSONResponse(_error(None, -32700, "Parse error"))
    if isinstance(body, list):
        replies = [r for r in [await run_in_threadpool(_handle, request, who, m) for m in body] if r is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    reply = await run_in_threadpool(_handle, request, who, body)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)
