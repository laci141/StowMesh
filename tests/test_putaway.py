"""Suggested places of a move (Z91) and a cart as an ordinary location of a move, the receipt location (Z92)."""
import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.ddl import upgrade_putaway
from stowmesh.domain import DomainError, _insert
from stowmesh.putaway import carts, suggest

S = "stowmesh"


@pytest.fixture(scope="module")
def cw(world):
    """Carts K1, K2; A-01 walk 30, A-02 walk 10, A-03 walk 20; X lies 5 at A-01 and 2 at A-02; Y lies 3 at A-03."""
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        w.k1 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="K1", kind="cart"))
        w.k2 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="K2", kind="cart"))
        for loc, seq in ((w.a1, 30), (w.a2, 10), (w.a3, 20)):
            c.execute(f"UPDATE {S}.location SET walk_seq = %(s)s WHERE id = %(l)s", {"s": seq, "l": loc})
    w.received_stock("X100", 5, to=w.a1)
    w.received_stock("X100", 2, to=w.a2)
    w.received_stock("Y200", 3, to=w.a3)
    return w


def _ramp(w, item_code, qty, **kw):
    return w.received_stock(item_code, qty, **kw)["stock_id"]


def _sug(w, items, exclude=None):
    with w.db.connect() as c:
        return suggest(c, w.wh, items, exclude)


def _carts(w):
    with w.db.connect() as c:
        return [(r.cart_code, r.item_count) for r in carts(c, w.wh)]


def _on(w, loc, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(id) FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                        {"l": loc, "i": item})


def test_a_cart_is_an_ordinary_location_of_a_move(cw):
    """Ramp → cart → places by the ordinary move (also a whole tag); a cart with goods is in the overview."""
    w = cw
    (tag,) = w.tags(1)
    sx = _ramp(w, "X100", 4)
    _ramp(w, "Y200", 2, tag_code=tag)
    w.do("putaway", stock_id=sx, qty=4, to_location_id=w.k1)
    w.do("tag_move", tag_code=tag, to_location_id=w.k1)
    assert w.stock(w.k1, w.x) == (4, 0) and _carts(w) == [("K1", 2)]
    s = _sug(w, [w.x, w.y], exclude=w.k1)
    # X goes where most of it lies (A-01, not A-02), Y to A-03
    assert (s[w.x]["location_code"], s[w.x]["rule"], s[w.y]["location_code"]) == ("A-01", "same_item", "A-03")
    assert [o["location_code"] for o in s[w.x]["others"]] == ["A-02"]
    w.do("putaway", stock_id=_on(w, w.k1, w.x), qty=4, to_location_id=w.a2)
    w.do("tag_move", tag_code=tag, to_location_id=w.a3)
    assert w.stock(w.a2, w.x)[0] == 6 and _carts(w) == []


def test_the_source_is_not_suggested(cw):
    """Moving from a place: the item's other place is suggested, not the place it lies on."""
    w = cw
    s = _sug(w, [w.x], exclude=w.a2)
    assert s[w.x]["location_code"] == "A-01" and "A-02" not in [o["location_code"] for o in s[w.x]["others"]]
    assert _sug(w, [w.y], exclude=w.a3)[w.y]["rule"] != "same_item"


def test_full_place_is_skipped_until_goods_leave_it(cw):
    w = cw
    best = _sug(w, [w.x])[w.x]
    w.do("mark_full", location_id=best["location_id"], item_id=w.x)
    after = _sug(w, [w.x])[w.x]
    assert after["location_code"] != best["location_code"] and after["location_code"] in ("A-01", "A-02")
    assert best["location_code"] not in [o["location_code"] for o in after["others"]]
    w.do("putaway", stock_id=_on(w, best["location_id"], w.x), qty=1, to_location_id=w.a3)   # a piece leaves it
    again = _sug(w, [w.x])[w.x]
    assert best["location_code"] in [again["location_code"]] + [o["location_code"] for o in again["others"]]
    w.do("putaway", stock_id=_on(w, w.a3, w.x), qty=1, to_location_id=best["location_id"])


def test_all_places_full_suggests_the_nearest_empty_place_by_code(cw):
    """All places of X and Y are full: each gets another empty place, the nearest by the code (A-09 shares "A-0" with
    the places of the items, A-15 "A-", B-01 nothing); an empty place is suggested to one item only."""
    w = cw
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        empty = {code: _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))
                 for code in ("B-01", "A-15", "A-09")}
    for loc, item in ((w.a1, w.x), (w.a2, w.x), (w.a3, w.x), (w.a3, w.y)):
        w.do("mark_full", location_id=loc, item_id=item)
    s = _sug(w, [w.x, w.y])
    assert {v["rule"] for v in s.values()} == {"empty_near"}
    assert sorted(v["location_code"] for v in s.values()) == ["A-09", "A-15"]
    x_at = s[w.x]["location_code"]
    w.do("mark_full", location_id=empty[x_at], item_id=w.x)       # X does not fit there: the next empty place
    assert _sug(w, [w.x, w.y])[w.x]["location_code"] not in (x_at, None)
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.putaway_full")


def _client(w):
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    token = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                        headers={"Authorization": f"Bearer {device}"}).json()["token"]
    return client, {"Authorization": f"Bearer {token}"}


def test_http_rows_with_suggestions_in_route_order(cw):
    """The ramp (or one source) with the suggested place of each row, in the route order of the suggestions."""
    w = cw
    client, h = _client(w)
    sy = _ramp(w, "Y200", 1)
    sx = _ramp(w, "X100", 2)
    rows = client.get("/v1/work/putaway", headers=h, params={"warehouse_id": w.wh}).json()["rows"]
    mine = [r for r in rows if r["stock_id"] in (sx, sy)]
    # X goes where most of it lies (A-02 since the first test); by the route A-02 (10) before A-03 (20), though Y came first
    assert [(r["sku"], r["suggestion"]["location_code"]) for r in mine] == [("X-100", "A-02"), ("Y-200", "A-03")]
    w.do("putaway", stock_id=sx, qty=2, to_location_id=w.k2)
    rows = client.get("/v1/work/putaway", headers=h, params={"location_id": w.k2}).json()["rows"]
    assert [(r["sku"], r["place_code"], r["place_kind"], r["suggestion"]["rule"]) for r in rows] == [
        ("X-100", "K2", "cart", "same_item")]
    assert client.get("/v1/work/putaway-carts", headers=h).json()["rows"][0]["cart_code"] == "K2"
    w.do("putaway", stock_id=rows[0]["stock_id"], qty=2, to_location_id=w.a1)
    w.do("putaway", stock_id=sy, qty=1, to_location_id=w.a3)


def test_receipt_without_a_place_goes_to_the_receipt_location(cw):
    w = cw
    doc = w.next_doc("PRL")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "X100", 3)])
    line = o["lines"][0]["line_id"]
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=line, qty=1)
    assert e.value.code == "place_required"
    client, h = _client(w)
    assert client.get(f"/v1/inbound-orders/{o['order_id']}", headers=h).json()["receipt_location"] is None
    assert client.get("/v1/auth/me", headers=h).json()["receipt_locations"] == []
    w.set("receipt_location", "PRIJEM")
    try:                                             # the scanner offers the receipt location as the place
        assert client.get(f"/v1/inbound-orders/{o['order_id']}", headers=h).json()["receipt_location"] == {
            "location_id": w.dock, "code": "PRIJEM"}
        me = client.get("/v1/auth/me", headers=h).json()           # the receipt without a document preselects it
        assert me["receipt_locations"] == ([{"warehouse_id": w.wh, "location_id": w.dock, "code": "PRIJEM"}]
                                           if "receive_free" in me["commands"] else [])
        r = w.do("receive", inbound_line_id=line, qty=1)
        w.do("receive", inbound_line_id=line, qty=2, location_id=w.a1)       # a scanned place still wins
    finally:
        w.set("receipt_location", "")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT location_id FROM {S}.stock WHERE id = %(s)s", {"s": r["stock_id"]}) == w.dock


def test_a_shelf_receipt_location_is_the_ramp_and_never_a_suggestion(cw):
    """Dielňa 21.12.: the receipt location NEZARADENE is an ordinary shelf place; what lies there is on the ramp list
    of the move (scanning the item finds it without scanning the place) and it is never suggested as a target."""
    w = cw
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        nz = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="NEZARADENE", kind="storage"))
    w.received_stock("X100", 2, to=nz)
    sx = _on(w, nz, w.x)
    client, h = _client(w)
    ramp = lambda: [r["stock_id"] for r in client.get("/v1/work/putaway", headers=h).json()["rows"]]  # noqa: E731
    assert sx not in ramp()
    w.set("receipt_location", "NEZARADENE")
    try:
        assert sx in ramp()
        only = client.get("/v1/work/putaway", headers=h, params={"item_id": [w.y, w.x]}).json()["rows"]
        assert sx in [r["stock_id"] for r in only] and {r["item_id"] for r in only} <= {w.x, w.y}
        at = client.get("/v1/work/putaway", headers=h, params={"location_id": nz, "item_id": [w.y]}).json()["rows"]
        assert at == []                            # the item filter holds on one source too
        full = client.get("/v1/work/putaway", headers=h).json()
        cut = client.get("/v1/work/putaway", headers=h, params={"limit": 1}).json()
        assert len(full["rows"]) >= 2 and cut["total"] == full["total"] == len(full["rows"])  # the tile: all, not limit
        assert len(cut["rows"]) == 1
        s = _sug(w, [w.x])[w.x]                    # from another place: NEZARADENE is not where X "lies"
        assert s["location_code"] != "NEZARADENE" and "NEZARADENE" not in [o["location_code"] for o in s["others"]]
        w.do("putaway", stock_id=sx, qty=2, to_location_id=w.a1)
        for loc in (w.a1, w.a2, w.a3):             # all places full: the now empty NEZARADENE is not the empty place
            w.do("mark_full", location_id=loc, item_id=w.x)
        assert _on(w, nz, w.x) is None and _sug(w, [w.x])[w.x]["location_code"] not in ("NEZARADENE", None)
    finally:
        w.set("receipt_location", "")
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full")


def _last_kind(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT kind FROM {S}.stock_movement WHERE id = (SELECT MAX(id) FROM {S}.stock_movement)")


def test_kind_of_a_move_follows_the_source(cw):
    """Review v19 H3 (T5): ramp -> shelf = putaway, shelf -> shelf = move (with or without a reason), the receipt
    location -> shelf = putaway. Movements are immutable: older shelf -> shelf putaways stay as they were written."""
    w = cw
    w.do("putaway", stock_id=_ramp(w, "X100", 2), qty=2, to_location_id=w.a1)
    assert _last_kind(w) == "putaway"
    w.do("putaway", stock_id=_on(w, w.a1, w.x), qty=1, to_location_id=w.a2)
    assert _last_kind(w) == "move"
    w.do("putaway", stock_id=_on(w, w.a2, w.x), qty=1, to_location_id=w.a1, reason="presun")
    assert _last_kind(w) == "move"
    w.set("receipt_location", "A-03")
    try:
        w.do("putaway", stock_id=_on(w, w.a3, w.y), qty=1, to_location_id=w.a1)
        assert _last_kind(w) == "putaway"
    finally:
        w.set("receipt_location", "")


def test_upgrade_putaway(cw):
    w = cw
    with w.db.begin() as c:
        c.execute(f"DROP TABLE {S}.putaway_full")
        c.execute(f"CREATE TABLE {S}.putaway_cart (cart_location_id BIGINT NOT NULL)")
    assert upgrade_putaway(w.db) == ["-putaway_cart", "putaway_full"]
    assert upgrade_putaway(w.db) == []
