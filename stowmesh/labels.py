"""Z76: labels into a PDF (labels_pdf) — tags of pieces and parcels, item labels and QR labels of locations. Read only:
numbers of new tags are assigned by print_tags, here codes the system knows are printed (again too)."""
from .core import S, DomainError, in_list, normalize_code, parse_tag
from .labels_pdf import MAX_LABELS, Label, Line


def _date(v):
    return f"{v.day}. {v.month}. {v.year}" if v else ""


def _codes(codes):
    out = list(dict.fromkeys(normalize_code(x) for x in codes or () if str(x).strip()))
    if not out:
        raise DomainError("bad_payload", "Give at least one code")
    if len(out) > MAX_LABELS:
        raise DomainError("bad_payload", "At most {n} labels at once", n=MAX_LABELS)
    return out


def tag_codes(c, codes):
    """The codes of tag labels, every one a tag code of this system (issued or adopted) — the same check for the PDF
    and the ZPL of a printer (AI review v19 S7), so no label comes out that a scan then refuses."""
    codes = _codes(codes)
    bad = []
    for code in codes:
        try:
            parse_tag(c, code)
        except DomainError:
            bad.append(code)
    if bad:
        raise DomainError("bad_tag", "These are not tag codes of this system: {codes}", codes=", ".join(bad[:20]), data={"codes": bad})
    return codes


def tag_labels(c, codes):
    """Tags by codes (TG… from printing or adopted, Z72) in the given order: QR + code, and if the tag already carries
    goods, the SKU, name and date of the first receipt. An unused tag (without goods yet) has only the QR and code."""
    codes = tag_codes(c, codes)
    p = {}
    rows = {r.code: r for r in c.all(f"""
SELECT l.code, i.sku, i.name,
       (SELECT MIN(lt.received_at) FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id
         WHERE st.location_id = l.id) AS received_at
  FROM {S}.location l LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE l.kind = 'tag' AND l.code IN ({in_list('c', codes, p)})""", p)}
    out = []
    for code in codes:
        r = rows.get(code)
        lines = [Line(code, 11, True)]
        if r is not None and r.sku is not None:
            lines += [Line(r.sku, 9), Line(r.name, 8, wrap=2), Line(_date(r.received_at), 7)]
        out.append(Label(code, lines))
    return out


def item_labels(c, item_ids):
    """Item labels (e.g. on a crate with free stock): QR = SKU (a scan finds it as an item), SKU, name,
    the first barcode."""
    ids = list(dict.fromkeys(int(x) for x in item_ids or ()))
    if not ids or len(ids) > MAX_LABELS:
        raise DomainError("bad_payload", "Give 1 to {n} items", n=MAX_LABELS)
    p = {}
    rows = {r.id: r for r in c.all(f"""
SELECT i.id, i.sku, i.name, (SELECT MIN(b.barcode) FROM {S}.item_barcode b WHERE b.item_id = i.id) AS barcode
  FROM {S}.item i WHERE i.id IN ({in_list('i', ids, p)})""", p)}
    missing = [x for x in ids if x not in rows]
    if missing:
        raise DomainError("not_found", "The items do not exist: {ids}", ids=", ".join(map(str, missing[:20])))
    return [Label(rows[i].sku, [Line(rows[i].sku, 11, True), Line(rows[i].name, 8, wrap=2),
                                Line(rows[i].barcode or "", 7)]) for i in ids]


def location_labels(c, warehouse_id, codes=None, prefix=None):
    """QR labels of the warehouse's locations (shelves, places): the given codes in their order, otherwise all active locations (not
    tags) by code, optionally only with a code starting with prefix. QR = location code, large code, zone name."""
    p = {"w": warehouse_id}
    where = "l.warehouse_id = %(w)s AND l.kind <> 'tag'"
    if codes:
        codes = _codes(codes)
        where += f" AND l.code IN ({in_list('c', codes, p)})"
    else:
        where += " AND l.is_active = %(t)s"
        p["t"] = True
        if prefix:
            where += " AND LEFT(l.code, %(n)s) = %(pre)s"         # not LIKE (counting._places)
            p["pre"] = normalize_code(prefix)
            p["n"] = len(p["pre"])
    rows = c.all(f"""
SELECT l.code, z.name AS zone FROM {S}.location l LEFT JOIN {S}.zone z ON z.id = l.zone_id
 WHERE {where} ORDER BY l.code""", p)
    if codes:
        found = {r.code: r for r in rows}
        missing = [x for x in codes if x not in found]
        if missing:
            raise DomainError("not_found", "The locations are not in the warehouse: {codes}", codes=", ".join(missing[:20]),
                              data={"codes": missing})
        rows = [found[x] for x in codes]
    if not rows:
        raise DomainError("not_found", "No location to print")
    if len(rows) > MAX_LABELS:
        raise DomainError("bad_payload", "At most {n} labels at once — narrow the choice (prefix)", n=MAX_LABELS)
    return [Label(r.code, [Line(r.code, 20, True), Line(r.zone or "", 8)]) for r in rows]
