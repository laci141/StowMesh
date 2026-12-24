"""B3.5–B3.6 (review v19 #2): the office ends a count round, counts a whole zone or aisle (no limit of 500 codes),
counts the open stock checks, and changes a place (code, zone = building, walk order, retired)."""
import json
import re
from decimal import Decimal

import pytest

from stowmesh.core import S, DomainError

from .conftest import ins
from .test_web import Web
from .test_web_office import _step, _supervisor


def _zone(w, code):
    with w.db.begin() as c:
        z = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s", {"w": w.wh, "z": code})
        return z or ins(c, "zone", warehouse_id=w.wh, code=code, name=code)


def _places(w, zone_code, codes, **kw):
    z = _zone(w, zone_code)
    with w.db.begin() as c:
        return [ins(c, "location", warehouse_id=w.wh, zone_id=z, code=x, kind="storage", **kw) for x in codes]


def _round(w, count_id):
    with w.db.connect() as c:
        doc = c.one(f"SELECT status, cancel_reason FROM {S}.count_doc WHERE id = %(c)s", {"c": count_id})
        places = c.all(f"SELECT location_id, status FROM {S}.count_location WHERE count_id = %(c)s "
                       "AND parent_id IS NULL", {"c": count_id})
    return doc, {p.location_id: p.status for p in places}


@pytest.fixture(scope="module")
def big(world):
    """A zone of 600 places (B-0001 … B-0600) and one retired place in it."""
    ids = _places(world, "BIG", [f"B-{i:04d}" for i in range(1, 601)])
    _places(world, "BIG", ["B-0999"], is_active=False)
    return ids


def test_a_round_by_zone_has_no_limit_of_500_and_skips_covered_places(world, big):
    r = world.do("create_count", warehouse_id=world.wh, zone_code="big")
    assert len(r["count_location_ids"]) == 600              # the retired B-0999 is not counted
    with pytest.raises(DomainError) as e:                   # every place is in an open round already
        world.do("create_count", warehouse_id=world.wh, zone_code="BIG")
    assert e.value.code == "not_found"
    end = world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="po zónach")
    assert end == {"count_id": r["count_id"], "count_status": "cancelled", "places_done": 0, "places_cancelled": 600}
    doc, places = _round(world, r["count_id"])
    assert doc.status == "cancelled" and doc.cancel_reason == "po zónach" and set(places.values()) == {"cancelled"}


def test_a_round_by_aisle(world, big):
    r = world.do("create_count", warehouse_id=world.wh, code_prefix="b-01")
    _, places = _round(world, r["count_id"])
    assert len(places) == 100                               # B-0100 … B-0199
    r2 = world.do("create_count", warehouse_id=world.wh, zone_code="BIG", code_prefix="B-02")
    assert len(r2["count_location_ids"]) == 100
    for x in (r, r2):
        world.do("close_count", ctx=world.boss_ctx, count_id=x["count_id"], reason="test")
    with pytest.raises(DomainError) as e:
        world.do("create_count", warehouse_id=world.wh, zone_code="NOPE")
    assert e.value.code == "not_found"
    with pytest.raises(DomainError) as e:                   # places and an area at once
        world.do("create_count", warehouse_id=world.wh, location_ids=[world.a1], zone_code="BIG")
    assert e.value.code == "invalid_value"


def test_closing_a_round_keeps_the_finished_places(world):
    a, b = _places(world, "A", ["CC-01", "CC-02"])
    world.received_stock("X100", Decimal(5), to=a)
    r = world.do("create_count", warehouse_id=world.wh, location_ids=[a, b])
    world.do("count_scan", count_id=r["count_id"], location_id=a, item_id=world.x, qty=Decimal(4))
    world.do("finish_location", count_id=r["count_id"], location_id=a)
    world.do("count_scan", count_id=r["count_id"], location_id=b, item_id=world.y, qty=Decimal(1))  # entered, not finished
    with pytest.raises(DomainError) as e:                   # a counter does not end a round
        world.do("close_count", count_id=r["count_id"], reason="x")
    assert e.value.code == "forbidden"
    with pytest.raises(DomainError) as e:
        world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="  ")
    assert e.value.code == "reason_required"
    end = world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="koniec dňa")
    assert end["count_status"] == "closed" and end["places_done"] == 1 and end["places_cancelled"] == 1
    doc, places = _round(world, r["count_id"])
    assert doc.status == "closed" and places == {a: "done", b: "cancelled"}
    assert world.stock(a, world.x)[0] == 4 and world.stock(b, world.y)[0] == 0    # what was not finished changes nothing
    with pytest.raises(DomainError) as e:
        world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="znova")
    assert e.value.code == "bad_state"


def test_a_round_for_the_open_checks(world):
    a, = _places(world, "A", ["CK-01"])
    with world.db.begin() as c:
        c.execute(f"UPDATE {S}.stock_check SET status = 'closed', result = 'superseded', closed_at = opened_at "
                  "WHERE status = 'open'")
        ins(c, "stock_check", warehouse_id=world.wh, location_id=a, item_id=world.x, reason="not_found",
            opened_by=world.worker)
    r = world.do("count_checks", warehouse_id=world.wh)
    with world.db.connect() as c:
        rows = c.all(f"SELECT location_id, scope, item_id FROM {S}.count_location WHERE count_id = %(c)s",
                     {"c": r["count_id"]})
    assert [(x.location_id, x.scope, x.item_id) for x in rows] == [(a, "item", world.x)]
    with pytest.raises(DomainError) as e:                   # the check has its round now
        world.do("count_checks", warehouse_id=world.wh)
    assert e.value.code == "not_found"
    world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="test")


def test_changing_a_place(world):
    a, b = _places(world, "A", ["CH-01", "CH-02"])
    with pytest.raises(DomainError) as e:                   # the code of another place
        world.do("update_location", ctx=world.boss_ctx, location_id=a, code="ch-02")
    assert e.value.code == "duplicate"
    with pytest.raises(DomainError) as e:                   # the office worker does not change places
        world.do("update_location", ctx=world.clerk_ctx, location_id=a, code="CH-11")
    assert e.value.code == "forbidden"
    r = world.do("update_location", ctx=world.boss_ctx, location_id=a, code="ch-11", zone_code="H2", walk_seq=40)
    assert r["changed"] == ["code", "walk_seq", "zone_id"] and r["zone_created"] is True
    with world.db.connect() as c:
        loc = c.one(f"SELECT l.code, l.walk_seq, z.code AS zone FROM {S}.location l JOIN {S}.zone z ON z.id = l.zone_id "
                    "WHERE l.id = %(l)s", {"l": a})
    assert (loc.code, loc.walk_seq, loc.zone) == ("CH-11", 40, "H2")
    assert world.do("update_location", ctx=world.boss_ctx, location_id=a, code="CH-11", zone_code="H2")["changed"] == []
    assert world.do("update_location", ctx=world.boss_ctx, location_id=a, clear_walk_seq=True)["changed"] == ["walk_seq"]
    with pytest.raises(DomainError) as e:
        world.do("update_location", ctx=world.boss_ctx, location_id=a, walk_seq=-1)
    assert e.value.code == "invalid_value"

    world.received_stock("Y200", Decimal(2), to=b)
    with pytest.raises(DomainError) as e:                   # a place with stock is not retired
        world.do("update_location", ctx=world.boss_ctx, location_id=b, is_active=False)
    assert e.value.code == "bad_state"
    r = world.do("create_count", warehouse_id=world.wh, location_ids=[a])
    with pytest.raises(DomainError) as e:                   # nor one in an open round
        world.do("update_location", ctx=world.boss_ctx, location_id=a, is_active=False)
    assert e.value.code == "location_busy"
    world.do("close_count", ctx=world.boss_ctx, count_id=r["count_id"], reason="test")
    assert world.do("update_location", ctx=world.boss_ctx, location_id=a, is_active=False)["is_active"] is False
    with pytest.raises(DomainError):                        # nothing is put on a retired place
        world.do("putaway", stock_id=world.received_stock("X100", Decimal(1))["stock_id"], to_location_id=a,
                 qty=Decimal(1))
    assert world.do("update_location", ctx=world.boss_ctx, location_id=a, is_active=True)["changed"] == ["is_active"]



def test_settings_naming_a_place_follow_its_new_code_and_keep_it_from_retiring(world):
    """receipt_location, route_start and route_end name a place by its code: a renamed place stays in them (with the
    history of the setting), a place named there is not retired (receiving would lose its place)."""
    w = world
    a, = _places(w, "A", ["RL-01"])
    for name in ("receipt_location", "route_start"):
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name=name, value="RL-01")
    try:
        r = w.do("update_location", ctx=w.boss_ctx, location_id=a, code="rl-02")
        assert r["settings"] == ["receipt_location", "route_start"]
        with w.db.connect() as c:
            got = {x.name: x.value for x in c.all(f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s "
                                                  "AND name IN ('receipt_location', 'route_start')", {"w": w.wh})}
            logs = [x if isinstance(x, dict) else json.loads(x)
                    for x in c.column(f"SELECT payload FROM {S}.event_log WHERE event_type = 'setting'")]
        moved = sum(1 for x in logs if x["to"] == "RL-02" and x["from"] == "RL-01")
        assert got == {"receipt_location": "RL-02", "route_start": "RL-02"} and moved == 2
        with pytest.raises(DomainError) as e:
            w.do("update_location", ctx=w.boss_ctx, location_id=a, is_active=False)
        assert e.value.code == "bad_state" and "receipt_location" in str(e.value.msg)
    finally:
        for name in ("receipt_location", "route_start"):
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name=name, value="")
    assert w.do("update_location", ctx=w.boss_ctx, location_id=a, is_active=False)["is_active"] is False

@pytest.fixture(scope="module")
def sc(world):
    """The supervisor signed in to the office web."""
    world.web = Web(world)
    return _supervisor(world)


def _form(sc, page, **kw):
    return {"csrf": sc.cookies.get("sm_csrf"), "step": _step(page), **kw}


def test_web_round_by_zone_end_it_and_count_the_checks(world, sc):
    w = world
    _places(w, "WZ", [f"WZ-{i:04d}" for i in range(1, 702)])
    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    assert 'name="zone"' in page and '<option value="WZ"' in page and 'name="prefix"' in page
    r = sc.post("/web/counts", data=_form(sc, page, warehouse=str(w.wh), action="count", codes="", zone="WZ",
                                          prefix="WZ-06"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/counts?warehouse={w.wh}&done=count")
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT MAX(id) FROM {S}.count_doc")
    _, places = _round(w, cid)
    assert len(places) == 100                               # WZ-0600 … WZ-0699
    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    r = sc.post("/web/counts", data=_form(sc, page, warehouse=str(w.wh), action="count", codes="", zone="WZ"))
    assert r.status_code == 303                             # the rest of the zone: 601 places, more than 500 codes
    with w.db.connect() as c:
        cid2 = c.scalar(f"SELECT MAX(id) FROM {S}.count_doc")
    assert len(_round(w, cid2)[1]) == 601

    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    row = re.search(rf'<tr id="count-{cid}".*?</tr>', page, re.S).group(0)
    assert "Ukončiť kolo" in row and 'name="reason"' in row
    close = {"csrf": sc.cookies.get("sm_csrf"), "step": _step(row), "warehouse": str(w.wh), "action": "close",
             "count": str(cid), "reason": ""}
    assert sc.post("/web/counts", data=close).status_code == 409                 # without a reason
    r = sc.post("/web/counts", data={**close, "step": _step(sc.get(f"/web/counts?warehouse={w.wh}").text),
                                     "reason": "zlá ulička"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/counts?warehouse={w.wh}&done=closed")
    assert _round(w, cid)[0].status == "cancelled"
    office = w.web.client()
    assert w.web.login(office, "web_kancel", "246810").status_code == 303
    assert "Ukončiť kolo" not in office.get(f"/web/counts?warehouse={w.wh}").text   # the office only sees the rounds
    w.do("close_count", ctx=w.boss_ctx, count_id=cid2, reason="test")

    a, = _places(w, "A", ["WK-01"])
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.stock_check SET status = 'closed', result = 'superseded', closed_at = opened_at "
                  "WHERE status = 'open'")
        ins(c, "stock_check", warehouse_id=w.wh, location_id=a, item_id=w.y, reason="incomplete_count",
            opened_by=w.worker)
    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    checks = page[page.index('id="checks"'):]
    assert "WK-01" in checks and "Y-200" in checks and "nedokončená inventúra" in checks
    assert "Spočítať otvorené kontroly" in checks
    r = sc.post("/web/counts", data={"csrf": sc.cookies.get("sm_csrf"), "step": _step(checks),
                                     "warehouse": str(w.wh), "action": "checks"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/counts?warehouse={w.wh}&done=checks")
    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    checks = page[page.index('id="checks"'):]
    assert "Spočítať otvorené kontroly" not in checks and 'href="#count-' in checks     # the check has its round
    with w.db.connect() as c:
        cid3 = c.scalar(f"SELECT MAX(id) FROM {S}.count_doc")
    w.do("close_count", ctx=w.boss_ctx, count_id=cid3, reason="test")


def test_web_change_a_place(world, sc):
    w = world
    a, = _places(w, "A", ["WE-01"])
    page = sc.get(f"/web/location/{a}").text
    assert f'href="/web/location/{a}/edit"' in page
    page = sc.get(f"/web/location/{a}/edit").text
    assert 'name="code" value="WE-01"' in page and 'name="zone" value="A"' in page and 'name="is_active" value="1" checked' in page
    form = _form(sc, page, code="we-02", zone="H3", walk_seq="x", is_active="1")
    assert sc.post(f"/web/location/{a}/edit", data=form).status_code == 400   # not a number
    r = sc.post(f"/web/location/{a}/edit", data={**form, "walk_seq": "7"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/location/{a}?done=location_saved")
    with w.db.connect() as c:
        loc = c.one(f"SELECT l.code, l.walk_seq, l.is_active, z.code AS zone FROM {S}.location l "
                    f"JOIN {S}.zone z ON z.id = l.zone_id WHERE l.id = %(l)s", {"l": a})
    assert (loc.code, loc.walk_seq, bool(loc.is_active), loc.zone) == ("WE-02", 7, True, "H3")
    assert "Miesto je uložené" in sc.get(f"/web/location/{a}?done=location_saved").text
    page = sc.get(f"/web/location/{a}/edit").text
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, page, code="WE-02", zone="H3", walk_seq=""))
    assert r.status_code == 303                             # unticked = retired, empty walk = none
    with w.db.connect() as c:
        loc = c.one(f"SELECT walk_seq, is_active FROM {S}.location WHERE id = %(l)s", {"l": a})
    assert (loc.walk_seq, bool(loc.is_active)) == (None, False)
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, sc.get(f"/web/location/{a}/edit").text, code="A-01",
                                                       zone="H3", walk_seq="", is_active="1"))
    assert r.status_code == 409 and "A-01" in r.text      # the code of another place
    office = w.web.client()
    assert w.web.login(office, "web_kancel", "246810").status_code == 303
    assert 'name="code"' not in office.get(f"/web/location/{a}/edit").text      # the office does not change places
    assert sc.get("/web/location/999999/edit").status_code == 404


def test_web_capacity_of_a_place(world, sc):
    """B1 variant 4: the capacity of a shelf place on its page; empty = no limit, a ramp has no capacity fields."""
    w = world
    a, = _places(w, "A", ["WC-01"])
    page = sc.get(f"/web/location/{a}/edit").text
    assert 'name="max_qty" value=""' in page and 'name="max_weight_kg"' in page and "Kapacita: objem (l)" in page
    base = dict(code="WC-01", zone="A", walk_seq="", is_active="1")
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, page, **base, max_qty="x", max_volume_l="", max_weight_kg=""))
    assert r.status_code == 400 and "Kapacita: množstvo" in r.text
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, page, **base, max_qty="0", max_volume_l="", max_weight_kg=""))
    assert r.status_code == 409 and "číslo väčšie ako 0" in r.text
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, page, **base, max_qty="40", max_volume_l="120,5",
                                                       max_weight_kg=""))
    assert r.status_code == 303
    with w.db.connect() as c:
        loc = c.one(f"SELECT max_qty, max_volume_l, max_weight_kg FROM {S}.location WHERE id = %(l)s", {"l": a})
    assert (loc.max_qty, loc.max_volume_l, loc.max_weight_kg) == (Decimal(40), Decimal("120.5"), None)
    page = sc.get(f"/web/location/{a}/edit").text
    assert 'name="max_qty" value="40"' in page and 'name="max_volume_l" value="120.5"' in page
    r = sc.post(f"/web/location/{a}/edit", data=_form(sc, page, **base, max_qty="", max_volume_l="", max_weight_kg=""))
    assert r.status_code == 303
    with w.db.connect() as c:
        assert c.scalar(f"SELECT max_volume_l FROM {S}.location WHERE id = %(l)s", {"l": a}) is None
    assert 'name="max_qty"' not in sc.get(f"/web/location/{w.dock}/edit").text
