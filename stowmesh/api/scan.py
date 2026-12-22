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
import re
from datetime import date

from fastapi import APIRouter, Depends, Query, Request

from .. import gs1
from ..core import (S, _FOREIGN_CODE, barcode_candidates, foreign_tag_shape, gtin_valid, normalize_code, raw_scan,
                    scanned_code, tag_check_digit)
from .auth import Principal, staff, user
from .errors import ApiError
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


def classify(c, code, warehouse_id=None, context="any"):
    """The answer of GET /v1/scan (see the module)."""
    from ..tagreturn import issued_tag
    asked = scanned_code(code)
    items = find_items(c, code)
    # V4: a valid EAN/GTIN or an exact item is never corrected (O/0, I/1) to a similar tag — a scan of a maker's box
    # must not move another box
    rows, found, corrected = find_locations(c, asked, {"c": asked},
                                            fuzzy=not items and not any(gtin_valid(x) for x in barcode_candidates(code)))
    suggested = None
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
        out = classify(c, code, warehouse_id, context)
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
        return {"rows": [{"asked": x, **classify(c, x, warehouse_id, context)} for x in codes]}
