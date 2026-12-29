"""Writing domain commands over HTTP: POST /v1/commands/<command>.

Every domain command (domain.COMMANDS) has its own endpoint and its own request model, derived from the signature
of the function and the types in PARAMS — the API description (OpenAPI) thus shows the exact fields of every command. Request body:
    {"step_id": "<UUID>", "client_time": "…", "step_item_id": …, <command arguments>}
step_id is always required (B2, Z8): a repeat with the same data returns the original result with "replayed": true,
the same step_id with other data is the error step_conflict. step_item_id (optional) = the item the person had in hand:
when a row the step names belongs to another item (a restored backup), it is refused as wrong_item. An unknown field = an error (nothing is silently ignored).

The role → command map is here; the domain itself also checks roles
in counting (Z1, Z5). The result "waiting for a replan" (Z38) returns 202 — the client after processing the
requests (process_replan) repeats the step with the same step_id.
"""
import inspect
import logging
from datetime import date, datetime
from typing import Annotated
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, create_model

from .. import refusals
from ..core import S, DomainError
from ..counting import row_id
from ..db import Overloaded, Unavailable
from ..domain import COMMANDS, late_refused, run
from ..i18n import Msg, from_json, localize
from .auth import Principal, user
from .errors import BAD_REQUEST, ApiError, answer_of, request_lang
from . import warehouse_scope

log = logging.getLogger("stowmesh.api")

FLOOR = ("picker", "receiver", "counter", "packer", "supervisor")   # everybody in the warehouse
ROLES = {
    # documents from the ERP and the office
    "upsert_item": ("integration", "office"),
    "add_item_barcodes": ("integration", "office"),
    "set_item_image": ("integration", "office"),              # V-K6: fotky artikla z ERP
    "save_item": ("office", "admin"),
    "set_item_handling": ("office", "supervisor", "admin"),   # V-P3: pieces in a pack, critical (web)
    "learn_barcode": ("receiver", "office", "supervisor"),
    "create_inbound_order": ("integration", "office"),
    "create_outbound_order": ("integration", "office"),
    "change_outbound_order": ("integration", "office"),
    "cancel_order": ("integration", "office", "supervisor"),
    "set_order_priority": ("office", "supervisor"),
    "ack_receipt_part": ("integration", "office"),
    "reject_receipt_part": ("integration", "office"),
    "resend_receipt_part": ("office", "supervisor"),
    "allocate": ("office", "supervisor"),
    "release": ("office", "supervisor"),
    # receiving and stock
    "receive": ("receiver", "supervisor"),
    "correct_receipt": ("receiver", "supervisor"),
    "close_receipt_part": ("receiver", "supervisor"),
    "close_receipt": ("receiver", "supervisor", "office"),
    "reopen_receipt": ("office", "supervisor"),               # closed by mistake, the ERP has not taken it yet
    "settle_refused_step": ("office", "supervisor"),          # Z104: a step a scanner could not write
    "drop_refused_step": FLOOR + ("lender", "office", "admin"),   # Z108: … its worker dropped it
    "receive_free": ("receiver", "supervisor", "office"),
    "upsert_return_reason": ("office", "supervisor"),
    "create_return": ("receiver", "supervisor"),
    "receive_return": ("receiver", "supervisor"),
    "cancel_return": ("receiver", "supervisor"),
    "upsert_issue_reason": ("office", "supervisor"),
    "upsert_short_reason": ("office", "supervisor"),
    "upsert_project": ("integration", "office", "supervisor"),
    "issue_stock": ("office", "supervisor"),
    "upsert_hold_code": ("office", "supervisor"),
    "hold_stock": ("office", "supervisor"),
    "release_stock": ("office", "supervisor"),
    "create_difference_batch": ("office", "supervisor"),
    "set_difference_category": ("office", "supervisor"),
    "confirm_difference_batch": ("office", "supervisor"),
    "cancel_difference_batch": ("office", "supervisor"),
    "upsert_borrower": ("lender", "office", "supervisor"),
    "lend": ("lender", "office", "supervisor"),
    "return_loan": ("lender", "office", "supervisor"),
    "change_loan": ("lender", "office", "supervisor"),
    "lose_loan": ("office", "supervisor"),
    "upsert_local_item": ("office", "admin"),
    "putaway": ("receiver", "picker", "supervisor"),
    "tag_move": ("receiver", "picker", "supervisor"),
    "mark_full": ("receiver", "picker", "supervisor"),            # Z91: a place full for an item (suggestions)
    "clear_full": ("office", "supervisor"),                       # B3.7: the office takes the mark back
    "save_putaway_rule": ("office", "supervisor", "admin"),       # B1 variant 3: putaway zones
    "delete_putaway_rule": ("office", "supervisor", "admin"),
    "print_tags": ("receiver", "packer", "supervisor"),
    "import_tags": ("office", "admin"),
    "undo_tag_adoption": ("office", "supervisor"),              # AI review v19 #2 A3
    "opening": ("admin",),
    "undo_opening": ("admin",),
    "import_issued_tags": ("integration", "office", "admin"),
    "tag_return": FLOOR,
    "cancel_tag_return": ("office", "supervisor"),
    # picking and dispatch
    "open_parcel": ("picker", "packer", "supervisor"),
    "pick": ("picker", "supervisor"),
    "move_allocated": ("picker", "supervisor"),
    "collect_stop": ("picker", "supervisor"),
    "sort_item": ("picker", "packer", "supervisor"),
    "drop_cart": ("picker", "supervisor"),
    "merge_order": ("picker", "packer", "supervisor"),
    "pick_short": ("picker", "supervisor"),
    "pick_later": ("picker", "supervisor"),
    "process_replan": ("picker", "counter", "supervisor"),
    "unpick": ("picker", "packer", "office", "supervisor"),   # v21: the office books the goods of a cancelled order back
    "close_parcel": ("picker", "packer", "supervisor"),
    "reopen_parcel": ("picker", "packer", "supervisor"),       # V-B6: a parcel closed by mistake
    "cancel_parcel": ("packer", "supervisor"),
    "pack_order": ("packer", "supervisor"),
    "ship_order": ("packer", "supervisor"),
    "ship_shipment": ("packer", "supervisor"),
    "assign_parcel_check": ("office", "supervisor"),          # V-C1: parcel check
    "finish_parcel_check": FLOOR + ("office",),
    "resolve_parcel_check": ("office", "supervisor"),
    "capture_new_goods": ("receiver", "supervisor", "office"),  # Z86: new goods into the queue
    "receive_unexpected": ("receiver", "supervisor", "office"),  # goods not on a receipt: into the queue (ERP) or received
    "resolve_new_goods": ("office",),                         # item, code, photos, receipt (save_item + learn_barcode)
    "reject_new_goods": ("office", "supervisor"),
    # counting and signals
    "create_count": ("counter", "supervisor"),
    "count_scan": ("counter", "supervisor"),
    "finish_location": ("counter", "supervisor"),
    "recount_list": ("counter", "supervisor"),
    "close_count": ("supervisor",),                          # B3.5: the office stops a round
    "count_checks": ("counter", "supervisor"),               # B3.5: a round for the open stock checks
    "answer_check": FLOOR,
    "report_signal": FLOOR,
    "found_here": FLOOR,
    # waves, runs and picking rules (docs/behaviour.md 3.5)
    "set_setting": ("office", "supervisor", "admin"),
    "reset_setting": ("office", "supervisor", "admin"),          # B4: back to the profile / default
    "set_pick_rules": ("office", "supervisor", "admin"),
    "upsert_wave_template": ("office", "supervisor", "admin"),
    "set_carrier_departures": ("office", "supervisor", "admin"),
    "upsert_cart_type": ("office", "supervisor", "admin"),
    "set_work_scope": ("supervisor", "admin"),
    "create_wave": ("office", "supervisor"),
    "release_wave": ("office", "supervisor"),
    "unrelease_wave": ("office", "supervisor"),
    "cancel_wave": ("office", "supervisor"),
    "wave_tick": ("integration", "office", "supervisor", "admin"),
    "take_next_run": ("picker", "supervisor"),
    "start_run": ("picker", "supervisor"),
    "leave_run": ("picker", "supervisor"),
    "assign_run": ("supervisor",),
    "unassign_run": ("supervisor",),
    # space model (docs/behaviour.md 3.5)
    "upsert_travel_mode": ("supervisor", "admin"),
    "import_space_model": ("supervisor", "admin"),
    "generate_layout": ("supervisor", "admin"),
    "derive_walk_seq": ("supervisor", "admin"),
    # administration from the app (Z80)
    "create_location": ("locations", "admin"),
    "create_locations": ("locations", "admin"),
    "update_location": ("locations", "supervisor", "admin"),  # B3.6: code, zone, walk, retired
    "save_user": ("admin",),
    "set_pick_area": ("supervisor", "admin"),                 # V-D1: zone → picking area
    # printing labels (Z88)
    "upsert_printer": ("office", "supervisor", "admin"),
    "set_label_template": ("office", "supervisor", "admin"),
    "print_parcel_labels": ("office", "supervisor", "packer", "picker"),
    "print_labels": ("office", "supervisor", "receiver", "packer"),
    "reprint_job": ("office", "supervisor", "packer"),
    # carriers (Z89)
    "upsert_carrier": ("office", "supervisor", "admin"),
    "request_carrier_labels": ("office", "supervisor", "packer"),
    "set_parcel_tracking": ("office", "supervisor", "packer"),
    "cancel_carrier_shipment": ("office", "supervisor"),
    "close_carrier_day": ("office", "supervisor", "packer"),
}

# quantity and measure: finite, at most 3 decimal places like the columns NUMERIC(…, 3) (K1); range and sign
# are checked by the domain (core.quantity), the same check applies to the inbox and scripts
QTY = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=15, decimal_places=3)]
INT = Annotated[int, Field(ge=-2**63, le=2**63 - 1)]      # M12: a whole number in the BIGINT range (otherwise 500)
DOC_LINE = tuple[str, str, QTY]              # (line in the ERP, item code in the ERP, quantity)


class IssueLine(BaseModel):
    """A line of an issue without a document (Z63); hold = a hold code, if held stock is issued."""
    model_config = ConfigDict(extra="forbid")
    location_id: INT
    item_id: INT
    qty: QTY
    hold: str | None = None


class FreeReceiptLine(BaseModel):
    """A line of receiving without a document in a warehouse without an ERP (Z70); per_piece None = by the item;
    location_id None = the receipt location of the warehouse (Z92, review v19 S3) — the answer says where it went."""
    model_config = ConfigDict(extra="forbid")
    item_id: INT
    qty: QTY
    location_id: INT | None = None
    per_piece: bool | None = None
    tag_code: str | None = None
    adopt: bool = False
    best_before: date | None = None


class IssuedTagLine(BaseModel):
    """A tag issued in the original system (Z82); item_code = SKU or item code in the ERP."""
    model_config = ConfigDict(extra="forbid")
    code: str
    item_code: str
    qty: QTY
    issued_on: date
    issued_to: str | None = None


class DifferenceCategory(BaseModel):
    """Category of a line of a count difference batch (Z69); category None deletes it."""
    model_config = ConfigDict(extra="forbid")
    stock_difference_id: INT
    category: str | None = None


class Photo(BaseModel):
    """A photo of new goods (Z86): image/jpeg, image/png or image/webp in base64."""
    model_config = ConfigDict(extra="forbid")
    content_type: str
    data_base64: str


class CheckCount(BaseModel):
    """What the warehouse worker scanned at a parcel check (V-C1); qty is compared only in mode qty."""
    model_config = ConfigDict(extra="forbid")
    item_id: INT
    qty: QTY


# lists with an upper bound (K24): the size of the request and the number of SQL parameters (SQL Server at most 2,100)
MAX_LIST = 1000


def _list(t, n=MAX_LIST):
    return Annotated[t, Field(max_length=n)]


PARAMS = {
    "count_id": INT, "count_location_id": INT, "device_id": INT, "erp_system_id": INT,
    "inbound_line_id": INT, "item_id": INT, "location_id": INT, "migration_id": INT, "order_id": INT,
    "parcel_id": INT, "part_id": INT, "request_id": INT, "stock_id": INT, "task_id": INT,
    "to_location_id": INT, "warehouse_id": INT, "shipment_id": INT, "carrier_doc_no": str,
    "count": INT, "limit": INT, "priority": INT, "erp_version": INT,
    "send_no": INT,
    "qty": QTY, "from_qty": QTY, "seen_qty": QTY,
    "erp_doc_id": str, "erp_doc_no": str, "tag_code": str, "sscc": str, "parcel_type_code": str, "reason": str,
    "note": str, "kind": str, "mode": str, "scope": str, "question": str, "entry_method": str,
    # Q4: the key stays a text — the shape of the key and value is checked by the domain (dispatch.tracking_numbers), so that "05" and "5"
    # are not silently the same parcel; S4: the length of the value too (one code invalid_value for a too long number)
    "tracking": Annotated[dict[str, str], Field(max_length=MAX_LIST)],
    "hold_on_receipt": str, "erp_code": str, "sku": str, "name": str, "uom": str,
    "code": str, "condition": str, "orig_doc_no": str, "hold": str, "barcode": str,
    "weight_kg": QTY, "volume_l": QTY, "min_qty": QTY, "category": str,
    "project": str, "project_required": bool, "external_ref": str,
    "ok": bool, "confirm_discrepancies": bool, "tag_tracked": bool, "is_active": bool, "fragile": bool,
    "close_open": bool, "adopt": bool,                         # AI review v19 #2 A3: a foreign code confirmed as a label
    "keep": bool,                                             # B4: a new profile of a warehouse keeps the values now
    # names in other languages and photos of an item (V-K6)
    "names": Annotated[dict[str, str | None], Field(max_length=50)],
    "seq": INT, "content_type": str, "data_base64": str,
    "pack_qty": QTY, "critical": bool,                        # V-P1/V-P2
    "short_reason": str,                                      # P4.2: shortage reason from the code list
    "other_codes": Annotated[dict[str, list[str]], Field(max_length=50)],     # P3.3: {kind: [codes]}
    "fifo_date": date, "best_before": date,
    "lines": _list(list[DOC_LINE]),
    "line_notes": Annotated[dict[str, str | None], Field(max_length=MAX_LIST)],    # P1.4: {line in the ERP: note}
    "issue_lines": _list(list[IssueLine], 100), "recipient": str,
    "receipt_lines": _list(list[FreeReceiptLine], 100), "supplier": str, "delivery_note": str,
    "loan_id": INT, "borrower_id": INT, "owner_id": INT, "ident": str, "due_on": date,
    "barcodes": _list(list[str]), "codes": _list(list[str]), "source": str,
    "location_ids": _list(list[INT]),
    "issued_lines": _list(list[IssuedTagLine]), "tag_return_id": INT,
    # vlny a priestor (docs/behaviour.md 3.5)
    "wave_id": INT, "run_id": INT, "user_id": INT, "slots": INT, "min_orders": INT, "max_wait_min": INT,
    "lead_min": INT,
    "value": str, "release_mode": str, "times": str, "days": str, "carrier_code": str, "template_code": str,
    "travel_mode": str, "cart_code": str, "cart_location_id": INT,
    "max_volume_l": QTY, "max_weight_kg": QTY, "max_qty": QTY, "set_capacity": bool,     # B1 variant 4: capacity
    "min_volume_l": QTY, "min_weight_kg": QTY, "abc": str, "rule_id": INT,     # B1 variant 3: putaway zones
    "release": bool, "partial": bool,
    "valid_from": datetime, "due_at": datetime,
    "customer_ref": str, "channel": str,
    "ship_to": dict, "attrs": dict,
    "rules": _list(list[dict]),
    "order_ids": _list(list[INT]),
    "zone_codes": _list(list[str]), "space_codes": _list(list[str]),
    "speed_mps": Annotated[Decimal, Field(allow_inf_nan=False)], "model": dict, "csv": dict[str, str],
    "template": dict, "parent_code": str, "start_code": str,
    "step": INT,
    # count difference batch (Z69)
    "batch_id": INT, "until": datetime, "categories": _list(list[DifferenceCategory]),
    "version": Annotated[str, Field(max_length=64)],          # AI review v19 V6: the version of the batch checked
    # administration (Z80)
    "zone_code": str, "space_code": str, "login": str, "roles": _list(list[str], 20), "preview": bool,
    "refused_step_id": INT,                                   # Z104
    "dropped_step": UUID, "dropped_command": str, "dropped_time": datetime, "dropped_args": dict,   # Z108
    "told_settled": bool,
    "warehouse_ids": _list(list[INT], 100),                   # B3.4: the warehouses of a person
    "code_prefix": str, "walk_seq": INT, "clear_walk_seq": bool,   # B3.5, B3.6: rounds by aisle, places
    "pick_area": str,                                         # V-D1, V-D3: picking area
    "new_goods_id": INT, "photos": _list(list[Photo], 5),     # Z86: new goods
    "inbound_order_id": INT,                                  # goods not on a receipt: the receipt they came with
    "check_id": INT, "counts": _list(list[CheckCount]),       # V-C1: parcel check
    "address": str, "dpi": INT, "printer_code": str, "body": str | dict, "job_id": INT,   # Z88: printing
    "item_ids": _list(list[INT]),
    "adapter": str, "config": dict, "label_on": str, "tracking_no": str,   # Z89: carriers
}

# U13: parameters only for tests in the process (scheduler time) — over HTTP a future time would return runs in progress
# and fire templates prematurely
LOCAL_ONLY = {"now"}

AREA = {"refusals": "stock", "items": "master data", "orders": "ERP documents", "receipt": "receiving", "free_receipt": "receiving", "returns": "returns", "issues": "issue without a document", "loans": "loans", "stockops": "stock", "putaway": "stock", "tagreturn": "stock", "holds": "stock", "outbound": "picking", "carts": "picking",
        "dispatch": "dispatch", "shipments": "dispatch", "parcel_checks": "dispatch", "new_goods": "receiving", "counting": "counting", "differences": "counting", "signals": "signals",
        "waves": "waves and runs", "space": "space and route", "admin": "administration", "printing": "printing", "carriers": "dispatch"}


def allowed_commands(roles):
    return sorted(name for name, r in ROLES.items() if roles & set(r))


# the ERP system of the target document: an ERP adapter may change only documents of its own system
ERP_TARGET = {
    "change_outbound_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "cancel_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "ack_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                        "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
    "reject_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                           "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
}


def check_erp_scope(db, who, name, roles, kw):
    """A token bound to an ERP system may only documents of that system; whoever may call a command only as integration
    must have a bound token (otherwise the adapter of one ERP would change documents of another)."""
    if who.erp_system_id is None and (who.roles & roles) != {"integration"}:
        return
    target, looked_up = kw.get("erp_system_id"), False
    if target is None and name in ERP_TARGET:
        with db.connect() as c:
            target, looked_up = c.scalar(ERP_TARGET[name], kw), True
    if target is None:
        if looked_up:                            # U17: a non-existing document (or without an ERP) the same as a foreign one
            raise ApiError(404, "not_found", "The document does not exist")
        return                                   # a command without an ERP system
    if who.erp_system_id is None:
        raise ApiError(403, "erp_binding_required", "The adapter token is not bound to an ERP system (service --erp)")
    if target != who.erp_system_id:
        log.warning("refused: %s foreign ERP system %s (token %s)", name, target, who.erp_system_id)
        if looked_up:                            # M22: a foreign document as a non-existing one (the same as reading)
            raise ApiError(404, "not_found", "The document does not exist")
        raise ApiError(403, "forbidden", "The adapter may only documents of its own ERP system")


# required over HTTP although the domain has a default: "Not found" applies to the place where the picker stands —
# without location_id it would apply to the first place of the task, which they might not have seen yet (M21, the rest of K15)
REQUIRED = {"pick_short": {"location_id"}}


def request_model(name, fn):
    fields = {"step_id": (UUID, ...), "client_time": (datetime | None, None), "step_item_id": (INT | None, None)}
    for p in list(inspect.signature(fn).parameters.values())[2:]:
        if p.name in LOCAL_ONLY:
            continue
        typ = PARAMS[p.name]
        if p.default is inspect.Parameter.empty or p.name in REQUIRED.get(name, ()):
            fields[p.name] = (typ, ...)
        else:
            fields[p.name] = (typ | None if p.default is None else typ, p.default)
    camel = "".join(x.capitalize() for x in name.split("_"))
    return create_model(f"{camel}Request", __config__=ConfigDict(extra="forbid"), **fields)


def _refused(db, who, ctx, name, fn, kw, code, msg, odd=None, ran=False):
    """Z104: a refused step of a person on a scanner is kept for the office (not of an ERP adapter); odd = arguments
    that do not fit the command. The places of one refused before run() are checked here (A1), before it is kept."""
    if who.session_id is None or code in refusals.NOT_KEPT:
        return
    if not ran:
        late_refused(db, ctx, name, kw)
    try:
        wh = warehouse_scope.warehouse_of(db, who, fn, kw)
    except Exception:  # noqa: BLE001 — the scanner gets its refusal in any case
        log.exception("the warehouse of a refused step: %s", name)
        wh = None
    refusals.keep(db, ctx, name, {**ctx.named(kw), **({"invalid": odd} if odd else {})}, code, msg, wh)


PREFIX = "/v1/commands"
ENVELOPE = {"step_id", "client_time", "step_item_id"}
_UUID, _TIME = TypeAdapter(UUID), TypeAdapter(datetime)


def _parsed(typ, value):
    try:
        return typ.validate_python(value)
    except ValidationError:
        return None


def keep_invalid(request, e):
    """Z104: a step whose data do not fit the command (e.g. another version of the app) never reaches the endpoint.
    The arguments that do not fit are kept apart, as text (args["invalid"])."""
    name, who, body = request.scope["path"].rsplit("/", 1)[-1], getattr(request.state, "who", None), e.body
    if request.scope["path"] != f"{PREFIX}/{name}" or name not in COMMANDS or who is None or who.user_id is None \
            or not isinstance(body, dict):
        return
    step_id = _parsed(_UUID, body.get("step_id"))
    if step_id is None:
        return
    bad = {err["loc"][1] for err in e.errors() if len(err["loc"]) > 1}
    good = {k: v for k, v in body.items() if k not in bad and k not in ENVELOPE}
    odd = {str(k)[:40]: str(v)[:80] for k, v in body.items() if k in bad and k not in ENVELOPE}
    ctx = who.ctx(step_id, _parsed(_TIME, body.get("client_time")), row_id(body.get("step_item_id")))
    _refused(request.app.state.db, who, ctx, name,
             COMMANDS[name], good, "invalid_request", Msg(BAD_REQUEST), odd)


def _endpoint(name, model, roles, fn):
    def handler(body: model, request: Request, who: Principal = Depends(user)):
        db, ctx = request.app.state.db, who.ctx(body.step_id, body.client_time, body.step_item_id)
        kw = body.model_dump(exclude=ENVELOPE)
        try:
            if not who.roles & roles:            # also a role taken away while the scanner was offline
                log.warning("refused: %s user=%s roles=%s", name, who.user_id, sorted(who.roles))
                raise ApiError(403, "forbidden", "Command {name} needs one of the roles {roles}", name=name,
                               roles=", ".join(sorted(roles)))
            check_erp_scope(db, who, name, roles, kw)
            warehouse_scope.check_command(db, who, name, fn, kw)    # B3.4
            result = run(db, ctx, name, **kw)
        except (ApiError, DomainError) as e:
            _refused(db, who, ctx, name, fn, kw, e.code, e.msg, ran=isinstance(e, DomainError))
            raise
        except (Overloaded, Unavailable):        # not a refusal: the scanner keeps the step and sends it again
            raise
        except Exception as e:                   # the scanner gives up a step the server keeps failing on
            _, code, message = answer_of(e)
            _refused(db, who, ctx, name, fn, kw, code, Msg(message))
            raise
        status = 202 if isinstance(result, dict) and result.get("status") == "pending_replan" else 200
        if status == 202:                    # not written either: the order is planned again first (Z38)
            _refused(db, who, ctx, name, fn, kw, result["code"], from_json(result["message_i18n"]), ran=True)
        return JSONResponse(localize(result, request_lang(request)), status_code=status)
    handler.__name__ = name
    return handler


router = APIRouter(prefix=PREFIX)
for _name, _fn in sorted(COMMANDS.items()):
    _roles = frozenset(ROLES[_name])
    _doc = inspect.getdoc(_fn) or ""
    router.add_api_route(
        f"/{_name}", _endpoint(_name, request_model(_name, _fn), _roles, _fn), methods=["POST"], name=_name,
        tags=[AREA[_fn.__module__.rsplit(".", 1)[-1]]], summary=_name,
        description=f"{_doc}\n\nRoly: {', '.join(sorted(_roles))}".strip())
