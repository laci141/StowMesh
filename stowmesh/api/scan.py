"""GET /v1/scan — what a scanned code is (review v19 H1, M6, M7).

One rule on the server instead of each screen of the scanner deciding by itself (the shape of a tag, then /v1/items, then
/v1/locations — in a different order on each screen): one call per scan answers the kind of the code with everything the
screen needs. The app keeps the shape of a tag only as a quick guess without the network; the server wins.

kind:
  tag       a tag in the system (location of kind tag) — `location` is its row
  location  a place (any other kind of location) — `location`
  item      an item by SKU or barcode — `items` (more rows = more items)
  new_tag   a tag code of this system not yet in the warehouse: a printed TG…, an adopted foreign code (Z72) or the shape
            of the labels of the warehouse (Z93, `adopt` = it will be adopted on its first use)
  bad_tag   the form of an own tag (TG + 10 digits) with a wrong check digit or never printed — `reason`
  unknown   nothing of the above (reason warehouse_required: a place code of more warehouses — `warehouses`; the screen
            asks again with warehouse_id, nothing is chosen by chance, review v19 V11)
A valid EAN/GTIN or an exact SKU/barcode is never corrected (O/0, I/1) to a similar tag or place (review v19 V4). The
code is always classified as scanned; the only code that differs by O/0 or I/1 is returned apart (`suggested`, with
`suggestion` = its kind and row) — the screen asks before it takes it (#2 A2; `corrected_from` stays null). A code in
tag_import is never corrected. Without warehouse_id the patterns of labels (Z93) apply only on a server of one warehouse
(#2 A9).
`gs1` (#2 A11): the GS1 data of the code — {gtin, lot, expiry (ISO date), serial, count, sscc} — or null.
`matches` lists every kind the code has (a code may be an item and a place); `kind` is the first by `context`:
  place  tag, location, new_tag, bad_tag, item      (a step "scan the place")
  item   item, tag, new_tag, location, bad_tag      (a step "scan the goods": a tag stands for its goods)
  any    tag, location, item, new_tag, bad_tag
"""
import gzip
import json
import re
import threading
import time
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from .. import gs1
from ..core import (S, _FOREIGN_CODE, barcode_candidates, foreign_tag_shape, gtin_valid, normalize_code, raw_scan,
                    scanned_code, tag_check_digit)
from ..i18n import localize
from .auth import Principal, staff, user
from .codes import BUCKETS, ITEM_COLUMNS, LOCATION_COLUMNS, code_buckets, warehouse_codes
from .errors import ApiError, request_lang
from .warehouse_scope import check_asked, mine
from .loans import BORROWER, BORROWER_FROM, PEOPLE_ROLES
from .reads import find_items, find_locations, row_out

router = APIRouter(prefix="/v1", tags=["reading"], dependencies=[Depends(staff)])

ORDER = {"place": ("tag", "location", "new_tag", "bad_tag", "item"),
         "item": ("item", "tag", "new_tag", "location", "bad_tag"),
         "any": ("tag", "location", "item", "new_tag", "bad_tag")}
_OWN = re.compile(r"TG[0-9]{10}")


def _own_tag(c, code):
    """None = not the form of an own tag; '' = a printed own tag; otherwise why it is not one."""
    if not _OWN.fullmatch(code):
        return None
    if tag_check_digit(code[2:11]) != code[11]:
        return "check_digit"
    n = int(code[2:11])
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_print WHERE first_no <= %(n)s AND last_no >= %(n)s", {"n": n}):
        return "not_printed"
    return ""


def classify(c, code, warehouse_id=None, context="any", allowed=None):
    """The answer of GET /v1/scan (see the module). allowed = the warehouses of the person (B3.4; None = every one):
    a place of another warehouse is not theirs to scan."""
    from ..tagreturn import issued_tag
    asked = scanned_code(code)
    items = find_items(c, code)
    # V4: a valid EAN/GTIN or an exact item is never corrected (O/0, I/1) to a similar tag — a scan of a maker's box
    # must not move another box
    rows, found, corrected = find_locations(c, asked, {"c": asked},
                                            fuzzy=not items and not any(gtin_valid(x) for x in barcode_candidates(code)))
    suggested = None
    if allowed is not None:
        there, rows = rows, [r for r in rows if r.warehouse_id in allowed]
        if corrected is not None and there and not rows:
            corrected, found = None, asked             # nor a suggestion of a place of another warehouse
    if corrected is not None:
        # #2 A2: the corrected code is only a suggestion — the code as scanned is classified (6C21K8BO may be a new
        # label next to the old 6C21K8B0); the screen asks before it takes the other code
        suggested = {"code": found, "kind": "tag" if not rows or rows[0].kind == "tag" else "location",
                     "location": row_out(rows[0]) if rows else None}
        rows, found = [], asked
    # #2 A9: without a warehouse the patterns of labels apply only on a server of one warehouse
    pattern_wh = warehouse_id
    if pattern_wh is None:
        whs = c.column(f"SELECT id FROM {S}.warehouse")
        pattern_wh = whs[0] if len(whs) == 1 else None
    here = [r for r in rows if warehouse_id is None or r.warehouse_id == warehouse_id]
    matches, reason, adopt = [], None, False
    if warehouse_id is None and len({r.warehouse_id for r in rows}) > 1:
        # V11: the same place code in two warehouses and the screen did not say which — no first one by chance
        loc, reason = None, "warehouse_required"
    else:
        loc = (here or rows or [None])[0]
    if loc is not None:
        matches.append("tag" if loc.kind == "tag" else "location")
    if items:
        matches.append("item")
    if loc is None or loc.kind != "tag":
        own = _own_tag(c, found)
        if own == "":
            matches.append("new_tag")
        elif own:
            matches.append("bad_tag")
            reason = own
        elif own is None and found and not rows and not items:
            if c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": found}):
                matches.append("new_tag")
            elif (pattern_wh is not None and _FOREIGN_CODE.fullmatch(found)
                  and foreign_tag_shape(c, found, pattern_wh)):
                matches.append("new_tag")
                adopt = True
    kind = next((k for k in ORDER[context] if k in matches), "unknown")
    issued = issued_tag(c, found) if kind in ("tag", "new_tag", "unknown") else None
    return {"code": found, "corrected_from": None, "suggested": suggested and suggested["code"],
            "suggestion": suggested, "kind": kind, "matches": matches,
            "location": row_out(loc) if loc is not None else None,
            "other_warehouse": bool(loc is not None and warehouse_id is not None and loc.warehouse_id != warehouse_id),
            "warehouses": sorted({r.warehouse_id for r in rows}),
            "items": [row_out(r) for r in items], "adopt": adopt, "reason": reason, "gs1": gs1.parse(code),
            "issued": row_out(issued) if issued is not None else None}


@router.get("/scan", summary="What a scanned code is: a tag, a place, an item, a new tag or unknown (one rule for "
                             "every screen of the scanner)")
def scan(request: Request, code: str = Query(..., min_length=1, max_length=200), warehouse_id: int | None = None,
         context: str = Query("any", pattern="^(any|place|item)$"),
         borrower: bool = Query(False, description="also the borrower of this card (Loans; roles of loans)"),
         new_goods: bool = Query(False, description="also how many rows of new goods with this code wait (New goods)"),
         who: Principal = Depends(user)):
    """#2 A21: a screen asks once — Loans with `borrower` (a card or goods), New goods with `new_goods`."""
    if borrower and not who.roles & PEOPLE_ROLES:
        raise ApiError(403, "forbidden", "Loans are seen only by the role {roles}", roles=", ".join(sorted(PEOPLE_ROLES)))
    with request.app.state.db.connect() as c:
        out = classify(c, code, check_asked(request, who, warehouse_id), context, mine(request, who))
        if borrower:
            b = c.one(f"SELECT {BORROWER} {BORROWER_FROM} WHERE b.ident = %(i)s",
                      {"i": normalize_code(code), "today": date.today()})
            out["borrower"] = row_out(b) if b is not None else None
        if new_goods:
            out["new_goods_waiting"] = c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE status = 'waiting' "
                                                "AND barcode = %(b)s", {"b": raw_scan(code)})
    return out


@router.get("/scan/batch", summary="What each of more scanned codes is (Shelf check: the codes of one photo in one call)")
def scan_batch(request: Request, code: list[str] = Query(..., min_length=1, max_length=200),
               warehouse_id: int | None = None, context: str = Query("any", pattern="^(any|place|item)$"),
               who: Principal = Depends(user)):
    """#2 A21: one answer for all codes (each as GET /v1/scan, in the order asked, a repeated code once) — one lost
    answer does not cancel the step and a repetition does not ask every code again."""
    codes = list(dict.fromkeys(code))
    if any(not x.strip() or len(x) > 200 for x in codes):
        raise ApiError(422, "bad_payload", "A code has 1 to 200 characters")
    with request.app.state.db.connect() as c:
        wh, whs = check_asked(request, who, warehouse_id), mine(request, who)
        return {"rows": [{"asked": x, **classify(c, x, wh, context, whs)} for x in codes]}


@router.get("/sync/codes", summary="The codes of a warehouse the scanner reads without the network, in parts with a "
                                   "hash each (B2: a change sends again only the parts it touches)")
def sync_codes(request: Request, warehouse_id: int,
               bucket: list[int] = Query([], description=f"The parts to send (0 to {BUCKETS - 1}); none = only the "
                                                         "hash of each part"),
               who: Principal = Depends(user)):
    """Design 20 chapter 5: without `bucket` the hash of each of the BUCKETS parts ('' = empty); the device asks the
    parts whose hash differs from the one it keeps and gets `parts` {part: {hash, rows}}; the rows of a part replace
    the ones the device kept for it. A row is the answer of GET /v1/scan in a short form (wire_row with
    `location_columns` and `item_columns`). Only recognition — never stock. The rule is the server's
    (warehouse_codes); the device keeps the answers. One reading serves every device for SYNC_TTL seconds (115 000
    codes take seconds); the answer is gzipped when the device takes it."""
    if any(b < 0 or b >= BUCKETS for b in bucket):
        raise ApiError(422, "bad_payload", "A part is a number from 0 to {max}", max=BUCKETS - 1)
    parts = _parts(request.app.state.db, warehouse_id)
    if not bucket:
        out = {"warehouse_id": warehouse_id, "count": sum(len(rows) for _, rows in parts.values()),
               "buckets": [parts[b][0] if b in parts else "" for b in range(BUCKETS)]}
    else:
        out = {"warehouse_id": warehouse_id, "location_columns": LOCATION_COLUMNS, "item_columns": ITEM_COLUMNS,
               "parts": {str(b): {"hash": parts[b][0], "rows": parts[b][1]} if b in parts else {"hash": "", "rows": []}
                         for b in sorted(set(bucket))}}
    body = json.dumps(out, default=str, separators=(",", ":")).encode()
    if "gzip" in request.headers.get("accept-encoding", "") and len(body) > 1000:
        return Response(gzip.compress(body, 5), media_type="application/json", headers={"Content-Encoding": "gzip"})
    return Response(body, media_type="application/json")


@router.get("/sync/steps", summary="Which steps of the scanner the server has written (B2: a step whose answer is late "
                                   "or lost is counted once after a reload)")
def sync_steps(request: Request, step_id: list[UUID] = Query(..., min_length=1, max_length=200), results: bool = False,
               who: Principal = Depends(user)):
    """Review run 256: a step of the queue of the device may be written though its answer has not come (slow or lost).
    The screen loads a document while the queue sends nothing and asks which of its waiting steps are written: those
    are in the totals of the server already, the rest it adds. Only the steps of the asking device and those the person
    sent before the scanner was connected as another device (Z107); a refused step (final = false) is not written.
    results = also the answers of the written ones (review v21 A7): the queue takes there the one that keeps getting lost."""
    ids = list(dict.fromkeys(step_id))
    p = {f"s{i}": x for i, x in enumerate(ids)}
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT k.client_step_id{', k.result' if results else ''} FROM {S}.client_command k LEFT JOIN {S}.work_session w ON w.id = k.session_id "
                     "WHERE k.step_scope <> 0 AND (k.step_scope = %(d)s OR w.user_id = %(u)s) AND k.final = %(t)s "
                     f"AND k.client_step_id IN ({', '.join(f'%({k})s' for k in p)})",
                     {"d": who.device_id, "u": who.user_id, "t": True, **p})
    written = {str(r.client_step_id).lower() for r in rows}
    out = {"written": [str(x) for x in ids if str(x) in written]}
    if results:
        out["results"] = {str(r.client_step_id).lower(): localize(json.loads(r.result), request_lang(request)) for r in rows}
    return out


SYNC_TTL = 60.0
_SYNC = {}          # (database, warehouse) -> (when, parts)
_SYNC_LOCK = threading.Lock()


def _parts(db, warehouse_id):
    key = (id(db), warehouse_id)
    with _SYNC_LOCK:                    # 40 devices at once read the warehouse once
        hit = _SYNC.get(key)
        if hit is not None and time.monotonic() - hit[0] < SYNC_TTL:
            return hit[1]
        with db.connect() as c:
            parts = code_buckets(warehouse_codes(c, warehouse_id))
        _SYNC[key] = (time.monotonic(), parts)
        return parts
