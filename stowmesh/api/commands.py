"""Zapisujúce príkazy domény cez HTTP: POST /v1/commands/<príkaz>.

Každý príkaz domény (domain.COMMANDS) má vlastný koncový bod a vlastný model požiadavky, odvodený z podpisu
funkcie a typov v PARAMS — popis API (OpenAPI) tak ukazuje presné polia každého príkazu. Telo požiadavky:
    {"step_id": "<UUID>", "client_time": "…", <argumenty príkazu>}
step_id je povinné vždy (B2, Z8): opakovanie s rovnakými údajmi vráti pôvodný výsledok s "replayed": true,
rovnaké step_id s inými údajmi je chyba step_conflict. Neznáme pole = chyba (nič sa potichu neignoruje).

Mapa rola → príkaz je tu; doména navyše sama overuje roly
pri inventúre (Z1, Z5). Výsledok „čaká na preplánovanie“ (Z38) vráti 202 — klient po spracovaní
požiadaviek (process_replan) zopakuje krok s tým istým step_id.
"""
import inspect
import logging
from datetime import date, datetime
from typing import Annotated
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, create_model

from ..core import S
from ..domain import COMMANDS, run
from .auth import Principal, user
from .errors import ApiError

log = logging.getLogger("stowmesh.api")

FLOOR = ("picker", "receiver", "counter", "packer", "supervisor")   # všetci v sklade
ROLES = {
    # doklady z ERP a kancelária
    "upsert_item": ("integration", "office"),
    "add_item_barcodes": ("integration", "office"),
    "set_item_image": ("integration", "office"),              # V-K6: fotky artikla z ERP
    "save_item": ("office", "admin"),
    "set_item_handling": ("office", "supervisor", "admin"),   # V-P3: kusy v balení, kritická (web)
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
    # príjem a zásoba
    "receive": ("receiver", "supervisor"),
    "correct_receipt": ("receiver", "supervisor"),
    "close_receipt_part": ("receiver", "supervisor"),
    "close_receipt": ("receiver", "supervisor", "office"),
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
    "print_tags": ("receiver", "packer", "supervisor"),
    "import_tags": ("office", "admin"),
    "opening": ("admin",),
    "import_issued_tags": ("integration", "office", "admin"),
    "tag_return": FLOOR,
    "cancel_tag_return": ("office", "supervisor"),
    # vychystanie a expedícia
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
    "unpick": ("picker", "packer", "supervisor"),
    "close_parcel": ("picker", "packer", "supervisor"),
    "reopen_parcel": ("picker", "packer", "supervisor"),       # V-B6: omylom uzavretý balík
    "cancel_parcel": ("packer", "supervisor"),
    "pack_order": ("packer", "supervisor"),
    "ship_order": ("packer", "supervisor"),
    "ship_shipment": ("packer", "supervisor"),
    "assign_parcel_check": ("office", "supervisor"),          # V-C1: kontrola balíka
    "finish_parcel_check": FLOOR + ("office",),
    "resolve_parcel_check": ("office", "supervisor"),
    "capture_new_goods": ("receiver", "supervisor", "office"),  # Z86: nový tovar do frontu
    "resolve_new_goods": ("office",),                         # artikel, kód, fotky, príjem (save_item + learn_barcode)
    "reject_new_goods": ("office", "supervisor"),
    # inventúra a signály
    "create_count": ("counter", "supervisor"),
    "count_scan": ("counter", "supervisor"),
    "finish_location": ("counter", "supervisor"),
    "recount_list": ("counter", "supervisor"),
    "answer_check": FLOOR,
    "report_signal": FLOOR,
    "found_here": FLOOR,
    # vlny, jazdy a pravidlá vychystávania (docs/behaviour.md 3.5)
    "set_setting": ("office", "supervisor", "admin"),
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
    # priestorový model (docs/behaviour.md 3.5)
    "upsert_travel_mode": ("supervisor", "admin"),
    "import_space_model": ("supervisor", "admin"),
    "generate_layout": ("supervisor", "admin"),
    "derive_walk_seq": ("supervisor", "admin"),
    # správa z aplikácie (Z80)
    "create_location": ("locations", "admin"),
    "create_locations": ("locations", "admin"),
    "save_user": ("admin",),
    "set_pick_area": ("supervisor", "admin"),                 # V-D1: zóna → celok vychystávania
}

# množstvo a miera: konečné, najviac 3 desatinné miesta ako stĺpce NUMERIC(…, 3) (K1); rozsah a znamienko
# overí doména (core.quantity), tá istá kontrola platí pre inbox a skripty
QTY = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=15, decimal_places=3)]
INT = Annotated[int, Field(ge=-2**63, le=2**63 - 1)]      # M12: celé číslo v rozsahu BIGINT (inak 500)
DOC_LINE = tuple[str, str, QTY]              # (riadok v ERP, kód artikla v ERP, množstvo)


class IssueLine(BaseModel):
    """Riadok výdaja bez dokladu (Z63); hold = kód blokovania, ak sa vydáva blokovaná zásoba."""
    model_config = ConfigDict(extra="forbid")
    location_id: INT
    item_id: INT
    qty: QTY
    hold: str | None = None


class FreeReceiptLine(BaseModel):
    """Riadok príjmu bez dokladu v sklade bez ERP (Z70); per_piece None = podľa artikla."""
    model_config = ConfigDict(extra="forbid")
    item_id: INT
    qty: QTY
    location_id: INT
    per_piece: bool | None = None
    tag_code: str | None = None
    best_before: date | None = None


class IssuedTagLine(BaseModel):
    """Nálepka vydaná v pôvodnom systéme (Z82); item_code = SKU alebo kód artikla v ERP."""
    model_config = ConfigDict(extra="forbid")
    code: str
    item_code: str
    qty: QTY
    issued_on: date
    issued_to: str | None = None


class DifferenceCategory(BaseModel):
    """Kategória riadku dávky rozdielov inventúry (Z69); category None ju zmaže."""
    model_config = ConfigDict(extra="forbid")
    stock_difference_id: INT
    category: str | None = None


class Photo(BaseModel):
    """Fotka nového tovaru (Z86): image/jpeg, image/png alebo image/webp v base64."""
    model_config = ConfigDict(extra="forbid")
    content_type: str
    data_base64: str


class CheckCount(BaseModel):
    """Čo skladník pri kontrole balíka naskenoval (V-C1); qty sa porovnáva iba v režime qty."""
    model_config = ConfigDict(extra="forbid")
    item_id: INT
    qty: QTY


# zoznamy s hornou hranicou (K24): veľkosť požiadavky aj počet parametrov SQL (SQL Server najviac 2 100)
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
    # Q4: kľúč ostáva text — tvar kľúča aj hodnoty overí doména (dispatch.tracking_numbers), aby "05" a "5"
    # neboli potichu ten istý balík; S4: aj dĺžku hodnoty (jeden kód invalid_value pre príliš dlhé číslo)
    "tracking": Annotated[dict[str, str], Field(max_length=MAX_LIST)],
    "hold_on_receipt": str, "erp_code": str, "sku": str, "name": str, "uom": str,
    "code": str, "condition": str, "orig_doc_no": str, "hold": str, "barcode": str,
    "weight_kg": QTY, "volume_l": QTY, "min_qty": QTY, "category": str,
    "project": str, "project_required": bool, "external_ref": str,
    "ok": bool, "confirm_discrepancies": bool, "tag_tracked": bool, "is_active": bool, "fragile": bool,
    "close_open": bool,
    # názvy v iných jazykoch a fotky artikla (V-K6)
    "names": Annotated[dict[str, str | None], Field(max_length=50)],
    "seq": INT, "content_type": str, "data_base64": str,
    "pack_qty": QTY, "critical": bool,                        # V-P1/V-P2
    "short_reason": str,                                      # P4.2: dôvod manka z číselníka
    "other_codes": Annotated[dict[str, list[str]], Field(max_length=50)],     # P3.3: {druh: [kódy]}
    "fifo_date": date, "best_before": date,
    "lines": _list(list[DOC_LINE]),
    "line_notes": Annotated[dict[str, str | None], Field(max_length=MAX_LIST)],    # P1.4: {riadok v ERP: poznámka}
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
    "travel_mode": str, "cart_code": str,
    "max_volume_l": QTY, "max_weight_kg": QTY,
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
    # dávka rozdielov inventúry (Z69)
    "batch_id": INT, "until": datetime, "categories": _list(list[DifferenceCategory]),
    # správa (Z80)
    "zone_code": str, "login": str, "roles": _list(list[str], 20), "preview": bool,
    "pick_area": str,                                         # V-D1, V-D3: celok vychystávania
    "new_goods_id": INT, "photos": _list(list[Photo], 5),     # Z86: nový tovar
    "check_id": INT, "counts": _list(list[CheckCount]),       # V-C1: kontrola balíka
}

# U13: parametre iba pre skúšky v procese (čas plánovača) — cez HTTP by budúci čas vrátil rozrobené jazdy
# a vystrelil šablóny predčasne
LOCAL_ONLY = {"now"}

AREA = {"items": "kmeňové dáta", "orders": "ERP doklady", "receipt": "príjem", "free_receipt": "príjem", "returns": "vratky", "issues": "výdaj bez dokladu", "loans": "výpožičky", "stockops": "zásoba", "tagreturn": "zásoba", "holds": "zásoba", "outbound": "vychystanie", "carts": "vychystanie",
        "dispatch": "expedícia", "shipments": "expedícia", "parcel_checks": "expedícia", "new_goods": "príjem", "counting": "inventúra", "differences": "inventúra", "signals": "signály",
        "waves": "vlny a jazdy", "space": "priestor a trasa", "admin": "správa"}


def allowed_commands(roles):
    return sorted(name for name, r in ROLES.items() if roles & set(r))


# systém ERP cieľového dokladu: adaptér ERP smie meniť iba doklady svojho systému
ERP_TARGET = {
    "change_outbound_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "cancel_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "ack_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                        "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
    "reject_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                           "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
}


def check_erp_scope(db, who, name, roles, kw):
    """Token viazaný na systém ERP smie iba doklady toho systému; kto príkaz smie iba ako integration,
    musí mať token viazaný (inak by adaptér jedného ERP menil doklady iného)."""
    if who.erp_system_id is None and (who.roles & roles) != {"integration"}:
        return
    target, looked_up = kw.get("erp_system_id"), False
    if target is None and name in ERP_TARGET:
        with db.connect() as c:
            target, looked_up = c.scalar(ERP_TARGET[name], kw), True
    if target is None:
        if looked_up:                            # U17: neexistujúci doklad (alebo bez ERP) rovnako ako cudzí
            raise ApiError(404, "not_found", "Doklad neexistuje")
        return                                   # príkaz bez systému ERP
    if who.erp_system_id is None:
        raise ApiError(403, "erp_binding_required", "Token adaptéra nie je viazaný na systém ERP (service --erp)")
    if target != who.erp_system_id:
        log.warning("zamietnuté: %s cudzí systém ERP %s (token %s)", name, target, who.erp_system_id)
        if looked_up:                            # M22: cudzí doklad ako neexistujúci (rovnako ako čítanie)
            raise ApiError(404, "not_found", "Doklad neexistuje")
        raise ApiError(403, "forbidden", "Adaptér smie iba doklady svojho systému ERP")


# povinné cez HTTP, hoci doména má predvolenú hodnotu: „Nenašiel som“ platí pre miesto, kde skladník stojí —
# bez location_id by sa uplatnilo na prvé miesto úlohy, ktoré mohol ešte nevidieť (M21, zvyšok K15)
REQUIRED = {"pick_short": {"location_id"}}


def request_model(name, fn):
    fields = {"step_id": (UUID, ...), "client_time": (datetime | None, None)}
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


def _endpoint(name, model, roles):
    def handler(body: model, request: Request, who: Principal = Depends(user)):
        if not who.roles & roles:
            log.warning("zamietnuté: %s používateľ=%s roly=%s", name, who.user_id, sorted(who.roles))
            raise ApiError(403, "forbidden", f"Príkaz {name} vyžaduje rolu {' alebo '.join(sorted(roles))}")
        kw = body.model_dump(exclude={"step_id", "client_time"})
        check_erp_scope(request.app.state.db, who, name, roles, kw)
        result = run(request.app.state.db, who.ctx(body.step_id, body.client_time), name, **kw)
        status = 202 if isinstance(result, dict) and result.get("status") == "pending_replan" else 200
        return JSONResponse(result, status_code=status)
    handler.__name__ = name
    return handler


router = APIRouter(prefix="/v1/commands")
for _name, _fn in sorted(COMMANDS.items()):
    _roles = frozenset(ROLES[_name])
    _doc = inspect.getdoc(_fn) or ""
    router.add_api_route(
        f"/{_name}", _endpoint(_name, request_model(_name, _fn), _roles), methods=["POST"], name=_name,
        tags=[AREA[_fn.__module__.rsplit(".", 1)[-1]]], summary=_name,
        description=f"{_doc}\n\nRoly: {', '.join(sorted(_roles))}".strip())
