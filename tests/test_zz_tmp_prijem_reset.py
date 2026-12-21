"""DOČASNÉ (necommitovať): overenie make_receipts + reset zo Stowmesh-private/build/pilot/papierovy_test_prijem.py."""
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, r"C:\Sources8\Stowmesh-private")
sys.path.insert(0, r"C:\Sources8\Stowmesh-private\build\pilot")
_env = dict(os.environ)
import papierovy_test_prijem as T  # noqa: E402
os.environ.clear()
os.environ.update(_env)

S = "stowmesh"


def test_receipts_and_reset(world):
    w = world
    db = w.db
    with db.connect() as c:
        owner = c.scalar(f"SELECT MIN(id) FROM {S}.owner")
    r = lambda i, sku, place: NS(item_id=i, sku=sku, owner_id=owner, place=place, name=sku, barcode="")  # noqa: E731
    chosen = [(1, 4, r(w.x, "X-100", "A-01"), "P1", ""), (1, 2, r(w.y, "Y-200", "A-02"), "P3", ""),
              (2, 4, r(w.x, "X-100", "A-01"), "P5", "")]
    wh = T.setup(db)
    ids = T.make_receipts(db, wh, chosen)
    with db.connect() as c:
        ramp = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": T.RAMP})
        quar = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": T.QUARANTINE})
        lines = {(o, ln.line_no): ln.id for o in ids.values() for ln in c.all(
            f"SELECT id, line_no FROM {S}.inbound_line WHERE order_id = %(o)s", {"o": o})}
    a = w.do("receive", inbound_line_id=lines[(ids[1], 1)], qty=4, location_id=ramp)
    w.do("receive", inbound_line_id=lines[(ids[1], 2)], qty=3, location_id=ramp)
    w.do("receive", inbound_line_id=lines[(ids[2], 1)], qty=1, location_id=quar, condition="damaged")
    w.do("receive", inbound_line_id=lines[(ids[2], 1)], qty=3, location_id=ramp)
    w.do("putaway", stock_id=a["stock_id"], qty=4, to_location_id=w.a1)
    w.do("close_receipt", order_id=ids[1], confirm_discrepancies=True)
    with db.connect() as c:
        before = c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE item_id IN (%(x)s, %(y)s)", {"x": w.x, "y": w.y})
    T.reset(db)
    T.reset(db)
    with db.connect() as c:
        left = c.scalar(f"""SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.lot lt ON lt.id = s.lot_id
                              JOIN {S}.inbound_line l ON l.id = lt.inbound_line_id
                             WHERE l.order_id IN (%(a)s, %(b)s)""", {"a": ids[1], "b": ids[2]})
        after = c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE item_id IN (%(x)s, %(y)s)", {"x": w.x, "y": w.y})
        st = c.column(f"SELECT status FROM {S}.inbound_order WHERE id IN (%(a)s, %(b)s) ORDER BY id",
                      {"a": ids[1], "b": ids[2]})
    assert left == 0 and before - after == 11 and st == ["closed", "closed"]
