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
        found.update(c.column(f"SELECT sku FROM {S}.item WHERE id IN ({ids})", p))
        found.update(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id IN ({ids})", p))
    for k in range(0, len(places), 500):
        p = {}
        ids = in_list("l", places[k:k + 500], p)
        found.update(c.column(f"SELECT code FROM {S}.location WHERE id IN ({ids}) OR parent_id IN ({ids}) "
                              f"OR id IN (SELECT parent_id FROM {S}.location WHERE id IN ({ids}))", p))
    return sorted(found)[:CODES_MAX]
