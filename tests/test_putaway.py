"""Suggested places of a move (Z91) and a cart as an ordinary location of a move, the receipt location (Z92)."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from stowmesh import putaway as putaway_mod
from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.core import receipt_location_id
from stowmesh.ddl import upgrade_putaway
from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check
from stowmesh.pickrules import db_now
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


def test_a_lost_receipt_location_is_refused_with_its_reason(cw):
    """Review v19 T11: the receipt location renamed or deactivated outside Stowmesh — a receipt without a place says why,
    the nightly invariant reports the warehouse and the setting cannot be pointed at an inactive location."""
    w = cw
    doc = w.next_doc("PRL")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "X100", 3)])
    line = o["lines"][0]["line_id"]
    w.set("receipt_location", "PRIJEM")
    try:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET code = 'PRIJEM-STARY' WHERE id = %(l)s", {"l": w.dock})
        with pytest.raises(DomainError) as e:
            w.do("receive", inbound_line_id=line, qty=1)
        assert e.value.code == "bad_setting" and "PRIJEM" in str(e.value)
        with w.db.connect() as c:
            assert check(c)["24_receipt_location"] == [w.wh]
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET code = 'PRIJEM', is_active = %(f)s WHERE id = %(l)s",
                      {"f": False, "l": w.dock})
        with w.db.connect() as c:
            assert check(c)["24_receipt_location"] == [w.wh]
        with pytest.raises(DomainError) as e:                           # #2 A27: deactivated = no receipt location
            w.do("receive", inbound_line_id=line, qty=1)
        assert e.value.code == "bad_setting" and "PRIJEM" in str(e.value)
        with w.db.connect() as c:
            assert receipt_location_id(c, w.wh) is None
        with pytest.raises(DomainError) as e:
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="receipt_location", value="PRIJEM")
        assert e.value.code == "bad_setting"
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET code = 'PRIJEM', is_active = %(t)s WHERE id = %(l)s",
                      {"t": True, "l": w.dock})
        w.set("receipt_location", "")
    with w.db.connect() as c:
        assert "24_receipt_location" not in check(c)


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


def _login(w, login, device):
    """A worker logged in on his own scanner (another user for the race of two workers)."""
    with w.db.begin() as c:
        if not c.scalar(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login}):
            uid = _insert(c, "app_user", dict(login=login, display_name=login.title()))
            _insert(c, "user_role", dict(user_id=uid, role="receiver"), returning=False)
    if login != "jano":
        register_device(w.db, device)
    set_pin(w.db, login, "123456")
    client = TestClient(create_app(w.db))
    token = client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                        headers={"Authorization": f"Bearer {issue_token(w.db, device)}"}).json()["token"]
    return client, {"Authorization": f"Bearer {token}"}


def _codes(w, *codes):
    with w.db.connect() as c:
        return {r.code: r.id for r in c.all(f"SELECT id, code FROM {S}.location WHERE warehouse_id = %(w)s", {"w": w.wh})
                if r.code in codes}


def _ramp_sug(client, h, w, item):
    """The worker takes the ramp row of the item (review v19 V5: the list only reads, taking the row holds the place)."""
    rows = client.get("/v1/work/putaway", headers=h, params={"warehouse_id": w.wh, "item_id": [item]}).json()["rows"]
    r = client.post("/v1/work/putaway/hold", headers=h, json={"stock_id": rows[0]["stock_id"]})
    assert r.status_code == 200, r.text
    return r.json()["suggestion"]


def test_T4_two_workers_do_not_get_the_same_empty_place(cw):
    """Review v19 M3 (T4): all places of X and Y are full and the nearest empty place of both is A-09. Jano opens the
    ramp with X and gets A-09; Fero opening it with Y meanwhile gets A-15, not A-09 again. The reservation keeps the
    place of X when Jano opens the list again, it ends by the move onto the place and by its expiry."""
    w = cw
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    e = _codes(w, "A-09", "A-15")
    sx, sy = _ramp(w, "X100", 1), _ramp(w, "Y200", 1)
    for loc in (w.a1, w.a2, w.a3):
        for item in (w.x, w.y):
            w.do("mark_full", location_id=loc, item_id=item)
    try:
        assert _sug(w, [w.x])[w.x]["location_code"] == _sug(w, [w.y])[w.y]["location_code"] == "A-09"
        assert _ramp_sug(jano, hj, w, w.x)["location_code"] == "A-09"
        assert _ramp_sug(fero, hf, w, w.y)["location_code"] == "A-15"          # not the place held for X
        assert _ramp_sug(jano, hj, w, w.x)["location_code"] == "A-09"          # Jano again: the same place
        assert _ramp_sug(fero, hf, w, w.x)["location_code"] == "A-09"          # the place is held for the item
        w.do("putaway", stock_id=sx, qty=1, to_location_id=e["A-09"])          # the move ends the reservation
        with w.db.connect() as c:
            assert c.column(f"SELECT location_id FROM {S}.putaway_reserve WHERE item_id = %(i)s", {"i": w.x}) == []
        with w.db.begin() as c:                                                # Y's reservation expired
            c.execute(f"UPDATE {S}.putaway_reserve SET expires_at = %(t)s", {"t": db_now(c) - timedelta(minutes=1)})
        w.do("putaway", stock_id=_on(w, e["A-09"], w.x), qty=1, to_location_id=w.a1)   # A-09 empty again
        sx = _ramp(w, "X100", 1)
        assert _ramp_sug(jano, hj, w, w.x)["location_code"] == "A-09"
        w.set("putaway_reserve_min", "0")                                      # not held: Fero gets A-09 too
        assert _ramp_sug(fero, hf, w, w.y)["location_code"] == "A-09"
    finally:
        w.set("putaway_reserve_min", "15")
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full")
            c.execute(f"DELETE FROM {S}.putaway_reserve")
    w.do("putaway", stock_id=sx, qty=1, to_location_id=w.a1)
    w.do("putaway", stock_id=sy, qty=1, to_location_id=w.a3)


def test_T4_a_concurrent_reservation_wins_and_the_list_suggests_again(cw, monkeypatch):
    """Two requests read the reservations at once: the other one has just held A-09 for Y, so the insert of X onto
    A-09 hits the unique key — nothing of X is written and the suggestion is computed again with A-09 taken."""
    w = cw
    e = _codes(w, "A-09")
    for loc in (w.a1, w.a2, w.a3):
        for item in (w.x, w.y):
            w.do("mark_full", location_id=loc, item_id=item)
    reads = []
    real = putaway_mod._held

    def stale(c, wh, now):                     # the first read does not see the reservation of the other request
        reads.append(1)
        return {} if len(reads) == 1 else real(c, wh, now)
    try:
        with w.db.begin() as c:
            _insert(c, "putaway_reserve", dict(location_id=e["A-09"], warehouse_id=w.wh, item_id=w.y,
                                               reserved_by=w.worker, expires_at=db_now(c) + timedelta(minutes=5)),
                    returning=False)
        monkeypatch.setattr(putaway_mod, "_held", stale)
        with w.db.connect() as c:
            got = putaway_mod.hold(c, w.wh, w.x, None, w.worker)
        assert len(reads) == 2 and got["location_code"] not in ("A-09", None) and got["held"]
        with w.db.connect() as c:
            assert {r.item_id: r.location_id for r in c.all(f"SELECT item_id, location_id FROM {S}.putaway_reserve")} \
                == {w.y: e["A-09"], w.x: got["location_id"]}
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full")
            c.execute(f"DELETE FROM {S}.putaway_reserve")


def test_M1_the_place_in_the_building_of_the_source_first(cw):
    """Review v19 M1: X lies a little in hall A and much in hall 9. From the ramp of hall A the place in hall A is
    suggested, from the ramp of hall 9 the one in hall 9 — the quantity decides only within the same distance."""
    w = cw
    with w.db.begin() as c:
        za = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        z9 = _insert(c, "zone", dict(warehouse_id=w.wh, code="H9", name="Hala 9"))
        ra = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=za, code="A-RAMPA", kind="receiving"))
        r9 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z9, code="H9-RAMPA", kind="receiving"))
        h9 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z9, code="H9-01", kind="storage"))
    w.received_stock("X100", 50, to=h9)
    with w.db.connect() as c:
        near_a = suggest(c, w.wh, [w.x], sources={w.x: ra})[w.x]
        near_9 = suggest(c, w.wh, [w.x], sources={w.x: r9})[w.x]
        anywhere = suggest(c, w.wh, [w.x])[w.x]
    assert near_a["location_code"].startswith("A-") and "H9-01" in [o["location_code"] for o in near_a["others"]]
    assert near_9["location_code"] == anywhere["location_code"] == "H9-01"
    w.do("putaway", stock_id=_on(w, h9, w.x), qty=50, to_location_id=w.a1)


def test_M1_with_a_space_model_the_way_decides(cw):
    """With a space model: the same building first, then the way. X lies 9 in building 2 and 1 at each of two places of
    building 1; from the dock of building 1 the nearer of them (S1A, 10 m) — not building 2 with the most."""
    w = cw
    with w.db.begin() as c:
        za = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        L = {code: _insert(c, "location", dict(warehouse_id=w.wh, zone_id=za, code=code, kind=kind))
             for code, kind in (("S-DOCK", "receiving"), ("S2-DOCK", "receiving"), ("S1A", "storage"),
                                ("S1B", "storage"), ("S2A", "storage"))}
    w.do("import_space_model", w.boss_ctx, warehouse_id=w.wh, model=SITE)
    for code, qty in (("S2A", 9), ("S1B", 1), ("S1A", 1)):
        w.received_stock("X100", qty, to=L[code])
    with w.db.connect() as c:
        b1 = suggest(c, w.wh, [w.x], sources={w.x: L["S-DOCK"]})[w.x]
        b2 = suggest(c, w.wh, [w.x], sources={w.x: L["S2-DOCK"]})[w.x]
    assert b1["location_code"] == "S1A" and [o["location_code"] for o in b1["others"]][:1] == ["S1B"]
    assert b2["location_code"] == "S2A"


SITE = {
    "travel_modes": [{"code": "walk", "name": "pešo", "speed_mps": 1}, {"code": "car", "name": "auto", "speed_mps": 5}],
    "spaces": [
        {"code": "AREAL", "name": "Areál", "level": "areál"},
        {"code": "B1", "name": "Budova 1", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
        {"code": "B2", "name": "Budova 2", "level": "budova", "parent": "AREAL", "inner_rule": "coords"},
    ],
    "nodes": [
        {"code": "B1-DOOR", "space": "B1", "kind": "door", "entry": True, "x": 30, "y": 0},
        {"code": "B2-DOOR", "space": "B2", "kind": "door", "entry": True, "x": 0, "y": 0},
        {"code": "PARK1", "space": "AREAL", "kind": "parking", "transfer_s": 60},
        {"code": "PARK2", "space": "AREAL", "kind": "parking", "transfer_s": 60},
    ],
    "edges": [
        {"from": "B1-DOOR", "to": "PARK1", "meters": 20, "modes": ["walk"]},
        {"from": "PARK1", "to": "PARK2", "meters": 1000, "modes": ["car"]},
        {"from": "PARK2", "to": "B2-DOOR", "meters": 20, "modes": ["walk"]},
    ],
    "locations": [
        {"code": "S-DOCK", "space": "B1", "x": 0, "y": 0},
        {"code": "S1A", "space": "B1", "x": 10, "y": 0},
        {"code": "S1B", "space": "B1", "x": 25, "y": 0},
        {"code": "S2-DOCK", "space": "B2", "x": 2, "y": 0},
        {"code": "S2A", "space": "B2", "x": 5, "y": 0},
    ],
}


def test_V5_the_list_holds_nothing_taking_a_row_holds_the_place(world):
    """Review v19 V5: the counter of the home tile and the list only read — no reservation before the worker takes a
    row; taking it holds the empty place for the item (read back: holder, item, expiry)."""
    from tests.test_fefo import _item
    w = world
    code, item = _item(w)
    w.received_stock(code, 1, to=w.a1)
    stock = w.received_stock(code, 1)["stock_id"]
    w.do("mark_full", location_id=w.a1, item_id=item)
    client, headers = _client(w)
    held = f"SELECT location_id, reserved_by FROM {S}.putaway_reserve WHERE item_id = %(i)s"
    try:
        r = client.get("/v1/work/putaway", headers=headers)
        assert r.status_code == 200 and r.json()["total"] >= 1
        listed = next(x for x in r.json()["rows"] if x["stock_id"] == stock)["suggestion"]
        with w.db.connect() as c:
            assert c.all(held, {"i": item}) == []
        r = client.post("/v1/work/putaway/hold", headers=headers, json={"stock_id": stock})
        got = r.json()["suggestion"]
        assert r.status_code == 200 and got["held"] and got["rule"] == "empty_near"
        assert got["location_id"] == listed["location_id"]
        with w.db.connect() as c:
            jano = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = 'jano'")
            assert [(x.location_id, x.reserved_by) for x in c.all(held, {"i": item})] == [(got["location_id"], jano)]
        assert client.post("/v1/work/putaway/hold", headers=headers, json={"stock_id": 10 ** 9}).status_code == 404
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_reserve")
            c.execute(f"DELETE FROM {S}.putaway_full WHERE item_id = %(i)s", {"i": item})


def test_V5_a_place_not_secured_is_not_suggested(world, monkeypatch):
    """Review v19 V5: every attempt of the short write lost (a concurrent reservation, a deadlock) — the last place is
    not given as held; no empty place is suggested and the worker scans one."""
    from tests.test_fefo import _item
    w = world
    code, item = _item(w)
    w.received_stock(code, 1, to=w.a1)
    w.do("mark_full", location_id=w.a1, item_id=item)
    tries = []
    monkeypatch.setattr(putaway_mod, "_hold", lambda *a: tries.append(1) and False)
    try:
        with w.db.connect() as c:
            assert putaway_mod.suggest(c, w.wh, [item])[item]["rule"] == "empty_near"
            got = putaway_mod.hold(c, w.wh, item, None, w.worker)
        assert len(tries) == 3 and (got["location_id"], got["rule"], got["held"]) == (None, None, False)
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full WHERE item_id = %(i)s", {"i": item})


def test_S1_one_item_on_two_ramps_keeps_both_routes(world):
    """Review v19 S1: the suggestion is by the warehouse, the source and the item — the same item on the ramp of hall A
    and of hall S1 goes to A-01 from the first and to S1H-01 from the second, in one list as in two."""
    from tests.conftest import ins
    from tests.test_fefo import _item
    w = world
    code, item = _item(w)
    with w.db.begin() as c:
        z = ins(c, "zone", warehouse_id=w.wh, code="S1H", name="Hall S1")
        other = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="S1H-RAMP", kind="receiving")
        shelf = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="S1H-01", kind="storage")
    for to in (w.a1, shelf, other, None):
        w.received_stock(code, 1, to=to)
    client, headers = _client(w)

    def suggestions(**params):
        r = client.get("/v1/work/putaway", params={"item_id": item, **params}, headers=headers)
        assert r.status_code == 200
        return {x["place_code"]: x["suggestion"]["location_code"] for x in r.json()["rows"]}
    by_source = {**suggestions(location_id=w.dock), **suggestions(location_id=other)}
    assert by_source == {"PRIJEM": "A-01", "S1H-RAMP": "S1H-01"}
    assert suggestions() == by_source


def test_S2_does_not_fit_ends_when_the_item_was_put_there(world):
    """Review v19 S2: "it does not fit" marked on an empty place is disproved when goods of the item are put there;
    after they leave, the nearer empty place is suggested again (not the farther A-03)."""
    from tests.conftest import ins
    from tests.test_fefo import _item
    w = world
    code, item = _item(w)
    original = w.received_stock(code, 1, to=w.a2)
    w.do("mark_full", location_id=w.a2, item_id=item)
    with w.db.begin() as c:
        z = c.scalar(f"SELECT zone_id FROM {S}.location WHERE code = 'A-01'")
        loc = ins(c, "location", warehouse_id=w.wh, zone_id=z, code="A-020", kind="storage", walk_seq=1)
    w.do("mark_full", location_id=loc, item_id=item)
    try:
        with w.db.connect() as c:
            assert suggest(c, w.wh, [item])[item]["location_id"] != loc
        mid = w.do("putaway", stock_id=original["to_stock_id"], qty=1, to_location_id=loc)
        w.do("putaway", stock_id=mid["to_stock_id"], qty=1, to_location_id=w.a2)
        with w.db.connect() as c:
            assert suggest(c, w.wh, [item])[item]["location_id"] == loc
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full WHERE item_id = %(i)s", {"i": item})
            c.execute(f"UPDATE {S}.location SET is_active = %(f)s WHERE id = %(l)s", {"f": False, "l": loc})


def test_upgrade_putaway(cw):
    w = cw
    with w.db.begin() as c:
        c.execute(f"DROP TABLE {S}.putaway_full")
        c.execute(f"DROP TABLE {S}.putaway_reserve")
        c.execute(f"DROP TABLE {S}.putaway_zone_rule")
        c.execute(f"CREATE TABLE {S}.putaway_cart (cart_location_id BIGINT NOT NULL)")
    assert upgrade_putaway(w.db) == ["-putaway_cart", "putaway_full", "putaway_reserve", "putaway_zone_rule"]
    assert upgrade_putaway(w.db) == []


def test_upgrade_putaway_rule_to_an_area(cw):
    """A database with the putaway rules of 22.12. (zone only, capability review 284) gets space_id: a rule then goes
    to a zone or an area, never both and never neither."""
    import re

    from stowmesh.ddl import FILES, _statement
    w = cw
    old = _statement(FILES[w.db.dialect].read_text(encoding="utf-8"), "CREATE TABLE stowmesh.putaway_zone_rule ")
    old = re.sub(r"\n    space_id [^\n]*|\n    CONSTRAINT putaway_zone_rule_(target_check|space_id_warehouse_id_fkey) [^\n]*",
                 "", old)
    old = re.sub(r"\n    zone_id INTEGER( NULL)?,", "\n    zone_id INTEGER NOT NULL,", old)
    assert "space_id" not in old and "zone_id INTEGER NOT NULL" in old
    with w.db.begin() as c:
        c.execute(f"DROP TABLE {S}.putaway_zone_rule")
        c.execute(old)
    assert upgrade_putaway(w.db) == ["putaway_zone_rule.space_id"]
    assert upgrade_putaway(w.db) == []
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        space = c.scalar(f"SELECT MIN(id) FROM {S}.space WHERE warehouse_id = %(w)s", {"w": w.wh})
        if space is None:
            space = _insert(c, "space", dict(warehouse_id=w.wh, code="UPG", name="Oblasť", level_name="hala"))
        _insert(c, "putaway_zone_rule", dict(warehouse_id=w.wh, seq=9001, space_id=space), returning=False)
        _insert(c, "putaway_zone_rule", dict(warehouse_id=w.wh, seq=9002, zone_id=zone), returning=False)
    for bad in (dict(seq=9003), dict(seq=9004, zone_id=zone, space_id=space)):
        with pytest.raises(Exception):
            with w.db.begin() as c:
                _insert(c, "putaway_zone_rule", dict(warehouse_id=w.wh, **bad), returning=False)
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.putaway_zone_rule WHERE seq > 9000")
        c.execute(f"DELETE FROM {S}.space WHERE code = 'UPG' AND warehouse_id = %(w)s", {"w": w.wh})


def test_A4_the_home_tile_is_one_count(cw):
    """AI review v19 #2 A4: the home tile asks GET /v1/work/putaway/count — the same total as the list, nothing held;
    the list gives suggestions only for its page."""
    w = cw
    sx = _ramp(w, "X100", 1)
    client, h = _client(w)
    try:
        n = client.get("/v1/work/putaway/count", headers=h).json()
        listed = client.get("/v1/work/putaway", headers=h).json()
        assert n == {"total": listed["total"]} and n["total"] >= 1
        assert client.get("/v1/work/putaway/count", headers=h, params={"location_id": w.a1}).json()["total"] == \
            client.get("/v1/work/putaway", headers=h, params={"location_id": w.a1}).json()["total"]
        with w.db.connect() as c:
            assert not c.scalar(f"SELECT COUNT(*) FROM {S}.putaway_reserve")
    finally:
        w.do("putaway", stock_id=sx, qty=1, to_location_id=w.a1)


def test_A5_goods_on_the_receipt_location_wait_for_the_move(cw):
    """AI review v19 #2 A5: the receipt location may be a shelf place (Dielňa NEZARADENE). Its goods are not allocated;
    an allocation made there before (an ordinary shelf then) goes with the goods to their place, and leaving it is a
    putaway — a short order of the item is allocated on the goods put away (refill_short)."""
    w = cw
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        nz = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="NEZ-A5", kind="storage"))
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        z = _insert(c, "item", dict(owner_id=owner, sku="Z-500", name="Ventil Z"))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code="Z500", item_id=z),
                returning=False)
    sz = w.received_stock("Z500", 4, to=nz)["to_stock_id"]
    orders = []

    def order(qty):
        doc = w.next_doc("A5O")
        o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "Z500", qty)])
        orders.append(o["order_id"])
        w.do("allocate", order_id=o["order_id"])
        with w.db.connect() as c:
            return c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": o["order_id"]})

    try:
        assert order(1) == "allocated" and w.stock(nz, z) == (4, 1)     # an ordinary shelf yet
        w.set("receipt_location", "NEZ-A5")
        assert order(2) == "short" and w.stock(nz, z) == (4, 1)         # not allocated on the receipt location
        r = w.do("putaway", stock_id=sz, qty=4, to_location_id=w.a1)    # all four, the allocated piece too
        assert len(r["moved_allocations"]) == 1 and r["refilled"]
        assert _last_kind(w) == "putaway"
        assert w.stock(nz, z) == (0, 0) and w.stock(w.a1, z) == (4, 3)
    finally:
        w.set("receipt_location", "")
        for o in orders:
            w.do("cancel_order", ctx=w.boss_ctx, order_id=o, reason="test")


def test_A7_an_empty_place_in_the_building_of_the_source_first(cw):
    """AI review v19 #2 A7: Q lies full in hall H1 (by the ramp) and in hall H6 (250 m further). Empty are H1-05-01 and
    H6-01-02. From the ramp of H1 the empty place of H1, from the ramp of H6 the one of H6; without a source the
    buildings of its places (the code decides between them), never another building."""
    w = cw
    with w.db.begin() as c:
        z1 = _insert(c, "zone", dict(warehouse_id=w.wh, code="H1", name="Hala 1"))
        z6 = _insert(c, "zone", dict(warehouse_id=w.wh, code="H6", name="Hala 6"))
        L = {code: _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind))
             for code, zone, kind in (("H1-RAMPA", z1, "receiving"), ("H6-RAMPA", z6, "receiving"),
                                      ("H1-01-01", z1, "storage"), ("H1-05-01", z1, "storage"),
                                      ("H6-01-01", z6, "storage"), ("H6-01-02", z6, "storage"))}
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        q = _insert(c, "item", dict(owner_id=owner, sku="Q-700", name="Hadica Q"))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code="Q700", item_id=q),
                returning=False)
    for code in ("H1-01-01", "H6-01-01"):
        w.received_stock("Q700", 1, to=L[code])
        w.do("mark_full", location_id=L[code], item_id=q)
    try:
        with w.db.connect() as c:
            from_h1 = suggest(c, w.wh, [q], sources={q: L["H1-RAMPA"]})[q]
            from_h6 = suggest(c, w.wh, [q], sources={q: L["H6-RAMPA"]})[q]
            anywhere = suggest(c, w.wh, [q])[q]
        assert (from_h1["location_code"], from_h1["rule"]) == ("H1-05-01", "empty_near")
        assert from_h6["location_code"] == "H6-01-02"
        assert anywhere["location_code"] == "H6-01-02"                  # the longest prefix of its places
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full WHERE item_id = %(i)s", {"i": q})
