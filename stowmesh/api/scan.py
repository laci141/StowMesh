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
  unknown   nothing of the above
`matches` lists every kind the code has (a code may be an item and a place); `kind` is the first by `context`:
  place  tag, location, new_tag, bad_tag, item      (a step "scan the place")
  item   item, tag, new_tag, location, bad_tag      (a step "scan the goods": a tag stands for its goods)
  any    tag, location, item, new_tag, bad_tag
"""
import re

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, _FOREIGN_CODE, foreign_tag_shape, scanned_code, tag_check_digit
from .auth import Principal, staff, user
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
    rows, found, corrected = find_locations(c, asked, {"c": asked})
    here = [r for r in rows if warehouse_id is None or r.warehouse_id == warehouse_id]
    loc = (here or rows or [None])[0]
    items = find_items(c, code)
    matches, reason, adopt = [], None, False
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
        elif own is None and found and loc is None and not items:
            if c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = %(c)s", {"c": found}):
                matches.append("new_tag")
            elif _FOREIGN_CODE.fullmatch(found) and foreign_tag_shape(c, found, warehouse_id):
                matches.append("new_tag")
                adopt = True
    kind = next((k for k in ORDER[context] if k in matches), "unknown")
    issued = issued_tag(c, found) if kind in ("tag", "new_tag", "unknown") else None
    return {"code": found, "corrected_from": corrected, "kind": kind, "matches": matches,
            "location": row_out(loc) if loc is not None else None,
            "other_warehouse": bool(loc is not None and warehouse_id is not None and loc.warehouse_id != warehouse_id),
            "items": [row_out(r) for r in items], "adopt": adopt, "reason": reason,
            "issued": row_out(issued) if issued is not None else None}


@router.get("/scan", summary="What a scanned code is: a tag, a place, an item, a new tag or unknown (one rule for "
                             "every screen of the scanner)")
def scan(request: Request, code: str = Query(..., min_length=1, max_length=200), warehouse_id: int | None = None,
         context: str = Query("any", pattern="^(any|place|item)$"), who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        return classify(c, code, warehouse_id, context)
