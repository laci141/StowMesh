"""The codes a document for the scanner expects (B2, design 20 chapter 3)."""
from ..core import S, in_list

CODES_MAX = 2000


def task_codes(c, item_ids=(), location_ids=(), codes=()):
    """The codes a task expects (B2, design 20 chapter 3): the SKUs and barcodes of its items, the codes of its places,
    of the places they lie on and of the tags on them, and [codes]. The scanner asks GET /v1/scan/batch for them ahead
    and then reads them without a call and without the network — the answers are the server's own (classify), the app
    has no rule of its own. At most CODES_MAX (a code beyond is asked when scanned, as before)."""
    found = {x for x in codes if x}
    items, places = sorted({i for i in item_ids if i is not None}), sorted({x for x in location_ids if x is not None})
    for k in range(0, len(items), 500):
        p = {}
        ids = in_list("i", items[k:k + 500], p)
        found.update(c.column(f"SELECT sku FROM {S}.item WHERE id IN ({ids}) "
                              f"UNION ALL SELECT barcode FROM {S}.item_barcode WHERE item_id IN ({ids})", p))
    # Plain lookups joined by UNION ALL, not one with OR: SQL Server plans "id IN (…) OR parent_id IN (…)" over 500 ids
    # as a scan (the workshop move list of 1 600 rows: 7.7 s on one statement); one round trip each (A4: 20 at once)
    parents = set()
    for k in range(0, len(places), 500):
        p = {}
        ids = in_list("l", places[k:k + 500], p)
        for r in c.all(f"SELECT code, parent_id FROM {S}.location WHERE id IN ({ids}) "
                       f"UNION ALL SELECT code, NULL FROM {S}.location WHERE parent_id IN ({ids})", p):
            found.add(r.code)
            if r.parent_id is not None:
                parents.add(r.parent_id)
    parents = sorted(parents - set(places))
    for k in range(0, len(parents), 500):
        p = {}
        found.update(c.column(f"SELECT code FROM {S}.location WHERE id IN ({in_list('l', parents[k:k + 500], p)})", p))
    return sorted(found)[:CODES_MAX]
