"""The codes a document for the scanner expects (B2, design 20 chapter 3) and the codes of a whole warehouse the scanner
keeps to read a scan without the network (design 20 chapter 5)."""
import hashlib
import json
import re
import unicodedata
import zlib

from .. import gs1
from ..core import S, barcode_candidates, in_list, normalize_code, raw_scan, scanned_code
from .reads import row_out

CODES_MAX = 2000
BUCKETS = 64                        # the warehouse codes in parts: a change sends again only the parts it touches
_OWN = re.compile(r"TG[0-9]{10}")


def task_codes(c, item_ids=(), location_ids=(), codes=()):
    """The codes a task expects (B2, design 20 chapter 3): the SKUs and barcodes of its items, the codes of its places,
    of the places they lie on and of the tags on them, and [codes]. The scanner asks GET /v1/scan/batch for them ahead
    and then reads them without a call and without the network — the answers are the server's own (classify), the app
    has no rule of its own. At most CODES_MAX (a code beyond is asked when scanned, as before)."""
    found = {x for x in codes if x}
    items, places = sorted({i for i in item_ids if i is not None}), sorted({x for x in location_ids if x is not None})
    # Plain lookups joined by UNION ALL, not one with OR: SQL Server plans "id IN (…) OR parent_id IN (…)" over 500 ids
    # as a scan (the workshop move list of 1 600 rows: 7.7 s on one statement). One round trip for up to 500 items and
    # 500 places: the move list read by 20 workers at once took twice as long with three (A4)
    for k in range(0, max(len(items), len(places)), 500):
        p, parts = {}, []
        if items[k:k + 500]:
            i = in_list("i", items[k:k + 500], p)
            parts += [f"SELECT sku AS code FROM {S}.item WHERE id IN ({i})",
                      f"SELECT barcode FROM {S}.item_barcode WHERE item_id IN ({i})"]
        if places[k:k + 500]:
            l = in_list("l", places[k:k + 500], p)  # noqa: E741
            parts += [f"SELECT code FROM {S}.location WHERE id IN ({l})",
                      f"SELECT code FROM {S}.location WHERE parent_id IN ({l})",        # the tags on the places
                      f"SELECT x.code FROM {S}.location y JOIN {S}.location x ON x.id = y.parent_id "
                      f"WHERE y.id IN ({l})"]                                             # the places they lie on
        found.update(c.column(" UNION ALL ".join(parts), p))
    return sorted(found)[:CODES_MAX]


def _fold(s):
    """A code as a database comparing case, accents or trailing spaces (SQL Server, MariaDB) may see it."""
    if s.isascii():
        return s.rstrip().casefold()
    s = unicodedata.normalize("NFKD", s.rstrip())
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()


def _index(pairs):
    exact, folded = {}, {}
    for key, value in pairs:
        exact.setdefault(key, set()).add(value)
        folded.setdefault(_fold(key), set()).add(value)
    return exact, folded


def warehouse_codes(c, warehouse_id):
    """B2 (design 20 chapter 5): {code: answer} for every code of the warehouse (its places and tags, the SKUs and
    barcodes of items) whose GET /v1/scan in it is plain — one kind (a tag, a place or an item), nothing suggested,
    nothing to adopt, no other warehouse, no GS1 data, no issued tag (a tag with stock only). The answer is the one
    GET /v1/scan gives (code, kind, matches, location, warehouses, items); the scanner reads such a scan without the
    network. A code whose answer could differ by the database (case, accents, trailing spaces) is left out — the scan
    asks the server, without the network "this code I do not know without the network"."""
    locs = c.all(f"""
SELECT l.id AS location_id, l.warehouse_id, l.code, l.kind, l.parent_id, p.code AS parent_code, l.tag_item_id,
       l.walk_seq, l.is_active, ti.sku AS tag_sku, ti.name AS tag_item_name, ti.uom AS tag_uom
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item ti ON ti.id = l.tag_item_id
 ORDER BY l.warehouse_id, l.id""")
    items = {r.item_id: r for r in c.all(f"SELECT i.id AS item_id, i.owner_id, i.sku, i.name, i.uom, i.tag_tracked, "
                                         f"i.is_active FROM {S}.item i ORDER BY i.id")}
    barcodes = c.all(f"SELECT item_id, barcode FROM {S}.item_barcode")
    stocked = set(c.column(f"SELECT DISTINCT s.location_id FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id "
                           f"WHERE l.kind = 'tag' AND l.warehouse_id = %(w)s AND s.qty > 0", {"w": warehouse_id}))
    by_id = {r.location_id: r for r in locs}
    loc_x, loc_f = _index((r.code, r.location_id) for r in locs)
    sku_x, sku_f = _index((r.sku, i) for i, r in items.items())
    bc_x, bc_f = _index((r.barcode, r.item_id) for r in barcodes)
    keys = {r.code for r in locs if r.warehouse_id == warehouse_id} | set(sku_x) | set(bc_x)
    out = {}
    for k in keys:
        if raw_scan(k) != k or gs1.parse(k) is not None:
            continue
        asked = scanned_code(k)
        rows = loc_x.get(asked, set())
        if rows != loc_f.get(_fold(asked), set()):
            continue
        u = normalize_code(k)
        ids = sku_x.get(k, set()) | sku_x.get(u, set())
        folded = sku_f.get(_fold(k), set()) | sku_f.get(_fold(u), set())
        for b in barcode_candidates(k):
            ids |= bc_x.get(b, set())
            folded |= bc_f.get(_fold(b), set())
        if ids != folded or bool(rows) == bool(ids):
            continue                    # not plain: both a place and an item, or neither
        answer = {"code": asked, "warehouses": sorted({by_id[i].warehouse_id for i in rows}), "items": [],
                  "location": None}
        if rows:
            here = [by_id[i] for i in sorted(rows) if by_id[i].warehouse_id == warehouse_id]
            if not here or (here[0].kind == "tag" and here[0].location_id not in stocked):
                continue                # another warehouse; a tag without stock may be an issued one (Z82)
            answer["location"] = row_out(here[0])
            answer["kind"] = "tag" if here[0].kind == "tag" else "location"
        else:
            if _OWN.fullmatch(asked):
                continue                # the form of an own tag: new_tag or bad_tag besides the item
            answer["items"] = [row_out(items[i]) for i in sorted(ids)]
            answer["kind"] = "item"
        answer["matches"] = [answer["kind"]]
        out[k] = answer
    return out


def bucket_of(code):
    return zlib.crc32(code.encode("utf-8")) % BUCKETS


LOCATION_COLUMNS = ("location_id", "warehouse_id", "code", "kind", "parent_id", "parent_code", "tag_item_id", "walk_seq",
                    "is_active", "tag_sku", "tag_item_name", "tag_uom")
ITEM_COLUMNS = ("item_id", "owner_id", "sku", "name", "uom", "tag_tracked", "is_active")


def wire_row(asked, a):
    """An answer in a short form (115 000 codes of a warehouse are 32 MB as dicts): [asked, code, kind, warehouses,
    the place as a list of LOCATION_COLUMNS or the items as lists of ITEM_COLUMNS]; matches = [kind]."""
    if a["kind"] == "item":
        what = [[i[k] for k in ITEM_COLUMNS] for i in a["items"]]
    else:
        what = [a["location"][k] for k in LOCATION_COLUMNS]
    return [asked, a["code"], a["kind"], a["warehouses"], what]


def code_buckets(answers):
    """The answers in BUCKETS parts: {bucket: (hash, wire rows)}; the hash changes when a row of the part does."""
    parts = {}
    for k in sorted(answers):
        parts.setdefault(bucket_of(k), []).append(wire_row(k, answers[k]))
    return {b: (hashlib.sha1(json.dumps(rows, default=str).encode()).hexdigest()[:16], rows)
            for b, rows in parts.items()}
