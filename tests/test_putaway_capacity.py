"""B1 variant 4 (Z100): the capacity of a place — the suggestion of a move skips a place the goods do not fit to (the sum
of the quantities, the volume and the weight by the item master data); no data = no limit."""
from decimal import Decimal

import pytest

from stowmesh.ddl import upgrade_web
from stowmesh.domain import DomainError, _insert
from stowmesh.putaway import suggest, suggest_from

S = "stowmesh"


@pytest.fixture(scope="module")
def cap(world):
    """X lies 5 at A-01 and 2 at A-02 (A-01 first: the most of it); the empty places E-01, E-02 next to them."""
    w = world
    w.received_stock("X100", 5, to=w.a1)
    w.received_stock("X100", 2, to=w.a2)
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        w.e1 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="A-04", kind="storage", walk_seq=1))
        w.e2 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="A-05", kind="storage", walk_seq=2))
    w.ramp = w.dock                                             # received_stock receives here
    return w


def _limit(w, loc, **kw):
    w.do("update_location", ctx=w.boss_ctx, location_id=loc, set_capacity=True, **kw)


def _measures(w, item, volume_l=None, weight_kg=None):
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET volume_l = %(v)s, weight_kg = %(k)s WHERE id = %(i)s",
                  {"v": volume_l, "k": weight_kg, "i": item})


def _to(w, item=None):
    """The suggested place for the goods of the item on the ramp."""
    item = item or w.x
    with w.db.connect() as c:
        return suggest(c, w.wh, [item], sources={item: w.ramp})[item]


def _clear(w):
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.location SET max_qty = NULL, max_volume_l = NULL, max_weight_kg = NULL")
        c.execute(f"DELETE FROM {S}.putaway_full")
    _measures(w, w.x)


def test_a_place_the_quantity_does_not_fit_to_is_skipped(cap):
    w = cap
    w.received_stock("X100", 4)                                 # 4 X on the ramp
    assert _to(w)["location_code"] == "A-01"                    # no capacity = no limit
    _limit(w, w.a1, max_qty=Decimal(8))                         # 5 + 4 > 8
    got = _to(w)
    assert (got["location_code"], got["rule"]) == ("A-02", "same_item") and got["others"] == []
    _limit(w, w.a1, max_qty=Decimal(9))                         # 5 + 4 = 9 fits
    assert _to(w)["location_code"] == "A-01"
    _limit(w, w.a1)                                             # set_capacity with nothing = the limit is gone
    with w.db.connect() as c:
        assert c.scalar(f"SELECT max_qty FROM {S}.location WHERE id = %(l)s", {"l": w.a1}) is None
    _clear(w)


def test_volume_and_weight_by_the_item_data_and_other_items_on_the_place(cap):
    """The volume of the place counts all items on it; an item without the measure is not limited by it."""
    w = cap
    _measures(w, w.x, volume_l=Decimal(2))
    _limit(w, w.a1, max_volume_l=Decimal(20))                   # 5 × 2 = 10 now, + 4 × 2 = 18 fits
    assert _to(w)["location_code"] == "A-01"
    w.received_stock("Y200", 2, to=w.a1)
    _measures(w, w.y, volume_l=Decimal("1.5"))                  # + 3 l of Y on the place: 21 > 20
    assert _to(w)["location_code"] == "A-02"
    _measures(w, w.x)                                           # X without a volume: the volume does not limit it
    assert _to(w)["location_code"] == "A-01"
    _measures(w, w.x, weight_kg=Decimal(3))
    _limit(w, w.a1, max_weight_kg=Decimal(25))                  # 5 × 3 + 4 × 3 = 27 kg > 25
    assert _to(w)["location_code"] == "A-02"
    _limit(w, w.a1, max_weight_kg=Decimal(27))
    assert _to(w)["location_code"] == "A-01"
    _clear(w)


def test_no_own_place_fits_an_empty_place_that_fits(cap):
    """The goods fit to none of the item's places: an empty place near them, one too small for the goods is skipped."""
    w = cap
    _limit(w, w.a1, max_qty=Decimal(7))                         # 5 X and 2 Y
    _limit(w, w.a2, max_qty=Decimal(2))                         # both full
    got = _to(w)
    assert (got["location_code"], got["rule"]) == ("A-04", "empty_near")
    _limit(w, w.e1, max_qty=Decimal(3))                         # 4 X do not fit to the empty A-04
    assert _to(w)["location_code"] == "A-05"
    _limit(w, w.e1, max_qty=Decimal(4))
    assert _to(w)["location_code"] == "A-04"
    _measures(w, w.x, weight_kg=Decimal(10))
    _limit(w, w.e1, max_weight_kg=Decimal(30))                  # 40 kg > 30
    _limit(w, w.e2, max_weight_kg=Decimal(30))
    assert _to(w)["location_code"] == "A-03"                    # the next empty place without a capacity
    _limit(w, w.a3, max_weight_kg=Decimal(39))
    assert _to(w)["location_code"] is None                      # no place takes it: the worker scans a place
    _clear(w)


def test_without_a_source_the_place_must_take_one_piece(cap):
    w = cap
    _limit(w, w.a1, max_qty=Decimal(7))                         # full: 5 X and 2 Y
    with w.db.connect() as c:
        assert suggest(c, w.wh, [w.x])[w.x]["location_code"] == "A-02"
    _limit(w, w.a1, max_qty=Decimal(8))
    with w.db.connect() as c:
        assert suggest(c, w.wh, [w.x])[w.x]["location_code"] == "A-01"
    _clear(w)


def test_capacity_is_checked_and_only_for_a_shelf_place(cap):
    w = cap
    for bad in (Decimal(0), Decimal(-1), Decimal("1000000000.001")):
        with pytest.raises(DomainError) as e:
            _limit(w, w.a1, max_qty=bad)
        assert e.value.code == "invalid_value"
    with pytest.raises(DomainError) as e:
        _limit(w, w.ramp, max_qty=Decimal(1))
    assert e.value.code == "bad_location"
    _limit(w, w.ramp)                                           # no limit on a ramp is fine
    got = w.do("update_location", ctx=w.boss_ctx, location_id=w.a1, set_capacity=True, max_qty=Decimal("12.5"),
               max_volume_l=Decimal(100), max_weight_kg=Decimal("250.25"))
    assert got["changed"] == ["max_qty", "max_volume_l", "max_weight_kg"]
    with pytest.raises(DomainError) as e:
        w.do("update_location", ctx=w.ctx, location_id=w.a1, set_capacity=True)      # a worker does not change places
    w.do("update_location", ctx=w.boss_ctx, location_id=w.a1, code="A-01")            # without set_capacity: kept
    with w.db.connect() as c:
        r = c.one(f"SELECT max_qty, max_volume_l, max_weight_kg FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
    assert (r.max_qty, r.max_volume_l, r.max_weight_kg) == (Decimal("12.5"), Decimal(100), Decimal("250.25"))
    _clear(w)


def test_upgrade_web_adds_the_steps_waiting_on_a_device(cap):
    w = cap
    with w.db.begin() as c:
        for col in ("queue_steps", "queue_since"):
            c.execute(f"ALTER TABLE {S}.device DROP COLUMN {col}")
    assert upgrade_web(w.db) == ["device.queue_steps"]
    assert upgrade_web(w.db) == []


def test_upgrade_web_adds_the_capacity(cap):
    w = cap
    with w.db.begin() as c:
        for col in ("max_qty", "max_volume_l", "max_weight_kg"):
            c.execute(f"ALTER TABLE {S}.location DROP CONSTRAINT location_{col}_check")
            c.execute(f"ALTER TABLE {S}.location DROP COLUMN {col}")
    assert upgrade_web(w.db) == ["location.max_qty, location.max_volume_l, location.max_weight_kg"]
    assert upgrade_web(w.db) == []
    with pytest.raises(DomainError):
        _limit(w, w.a1, max_qty=Decimal(0))
    with pytest.raises(Exception):                              # the check of the column is back
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET max_volume_l = 0 WHERE id = %(l)s", {"l": w.a1})
    _limit(w, w.a1, max_qty=Decimal(12))                        # 5 X + 2 Y + 4 X on the ramp
    assert _to(w)["location_code"] == "A-01"
    _clear(w)


def _list(w, keys):
    """The suggested place codes of the rows of one list (a cart, a ramp, two ramps)."""
    with w.db.connect() as c:
        got = suggest_from(c, w.wh, keys)
    return [got[k]["location_code"] for k in keys]


def test_two_items_of_one_list_do_not_fill_a_place_over_its_capacity(cap):
    """Review run 274: X and Y from one ramp both lie at A-01; each fits alone, both together do not."""
    w = cap
    w.received_stock("Y200", 2)                                 # the ramp: 4 X and 2 Y
    keys = [(w.x, w.ramp), (w.y, w.ramp)]
    assert _list(w, keys) == ["A-01", "A-01"]                   # no capacity
    _limit(w, w.a1, max_qty=Decimal(12))                        # 5 X + 2 Y + 4 X = 11 fits, + 2 Y = 13 does not
    x, y = _list(w, keys)
    assert x == "A-01" and y not in ("A-01", None)
    _limit(w, w.a1, max_qty=Decimal(13))
    assert _list(w, keys) == ["A-01", "A-01"]
    _measures(w, w.x, weight_kg=Decimal(2))
    _measures(w, w.y, weight_kg=Decimal(3))
    _limit(w, w.a1, max_weight_kg=Decimal(24))                  # 10 + 6 kg there, + 8 kg of X = 24, + 6 kg of Y over
    x, y = _list(w, keys)
    assert x == "A-01" and y not in ("A-01", None)
    _measures(w, w.y)
    _clear(w)


def test_one_item_from_two_sources_does_not_fill_one_empty_place_over_its_capacity(cap):
    """Review run 274: X from two ramps gets one empty place only when the goods of both fit there."""
    w = cap
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        ramp2 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="PRIJEM2", kind="receiving"))
    w.received_stock("X100", 3, to=ramp2)                       # 4 X on the ramp, 3 X on the second ramp
    _limit(w, w.a1, max_qty=Decimal(7))                         # the places of X are full: an empty place
    _limit(w, w.a2, max_qty=Decimal(2))
    keys = [(w.x, w.ramp), (w.x, ramp2)]
    _limit(w, w.e1, max_qty=Decimal(7))                         # 4 + 3 fit to A-04
    assert _list(w, keys) == ["A-04", "A-04"]
    _limit(w, w.e1, max_qty=Decimal(5))                         # each fits alone, both do not
    got = _list(w, keys)
    assert got.count("A-04") == 1 and None not in got
    _clear(w)


def test_a_row_whose_only_place_the_row_before_fills_gets_an_empty_place(cap):
    """Review run 276: P and Q lie only at A-06 and nowhere else; each fits there alone, both do not — Q gets an empty
    place near it, as when asked alone, not no suggestion."""
    w = cap
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        a6 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="A-06", kind="storage", walk_seq=3))
        p = _insert(c, "item", dict(owner_id=owner, sku="P-300", name="Tesnenie P"))
        q = _insert(c, "item", dict(owner_id=owner, sku="Q-400", name="Hadica Q"))
        for code, item in (("P300", p), ("Q400", q)):
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=item),
                    returning=False)
    for code in ("P300", "Q400"):
        w.received_stock(code, 1, to=a6)
        w.received_stock(code, 2)                               # 2 of each on the ramp
    keys = [(p, w.ramp), (q, w.ramp)]
    _limit(w, a6, max_qty=Decimal(4))                           # 1 P + 1 Q + 2 P = 4 fits, + 2 Q = 6 does not
    with w.db.connect() as c:
        got = suggest_from(c, w.wh, keys)
    assert got[keys[0]]["location_code"] == "A-06"
    assert got[keys[1]]["location_code"] not in ("A-06", None) and got[keys[1]]["rule"] == "empty_near"
    _limit(w, a6, max_qty=Decimal(3))                           # alone: 1 + 1 + 2 Q > 3
    alone = _to(w, q)
    assert alone["location_code"] not in ("A-06", None) and alone["rule"] == "empty_near"
    _clear(w)


def test_a_row_whose_only_place_the_row_before_fills_gets_its_zone(cap):
    """Review run 277: as run 276, but a putaway rule sends Q (category Hadice) to zone HZ — in the list Q gets the empty
    place of its zone, as when asked alone, not the nearest empty place of any zone."""
    w = cap
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        a7 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="A-07", kind="storage", walk_seq=4))
        hz = _insert(c, "zone", dict(warehouse_id=w.wh, code="HZ", name="Zóna hadíc"))
        _insert(c, "location", dict(warehouse_id=w.wh, zone_id=hz, code="HZ-01", kind="storage", walk_seq=90))
        p = _insert(c, "item", dict(owner_id=owner, sku="R-500", name="Tesnenie R"))
        q = _insert(c, "item", dict(owner_id=owner, sku="T-600", name="Hadica T", category="Hadice"))
        for code, item in (("R500", p), ("T600", q)):
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=item),
                    returning=False)
    for code in ("R500", "T600"):
        w.received_stock(code, 1, to=a7)
        w.received_stock(code, 2)
    w.do("save_putaway_rule", w.clerk_ctx, warehouse_id=w.wh, seq=10, zone_code="HZ", category="hadice")
    keys = [(p, w.ramp), (q, w.ramp)]
    try:
        _limit(w, a7, max_qty=Decimal(4))
        with w.db.connect() as c:
            got = suggest_from(c, w.wh, keys)
        assert got[keys[0]]["location_code"] == "A-07"
        assert (got[keys[1]]["location_code"], got[keys[1]]["rule"]) == ("HZ-01", "zone")
        _limit(w, a7, max_qty=Decimal(3))
        alone = _to(w, q)
        assert (alone["location_code"], alone["rule"]) == ("HZ-01", "zone")
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_zone_rule")
        _clear(w)
