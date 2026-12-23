"""B1 variant 3 (AI review v19 #2, 22.12.2026): putaway zones. The first active rule of the warehouse fitting an
item without a free place of its own (category, ABC class by picks and issues, volume, weight) gives it an empty place of
the rule's zone — a new item the one nearest to the ramp. No rule fits, or the zone has no free place = the suggestion
as without zones; an item lying nowhere then gets none (putaway_new_item none) or the nearest empty place (nearest)."""
import re

import pytest

from stowmesh import putaway as putaway_mod
from stowmesh.domain import DomainError, _insert
from stowmesh.putaway import abc_classes, hold, suggest
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def zw(world):
    """Zones F (fast: F-01 walk 100, F-02 walk 50), SL (slow: SL-01), BG (bulky: BG-01) and EZ (no place); new items
    N1 (category Filtre), N2 (no category), N3 (120 l), N4 (Filtre); G1, G2, G3 lie at A-01, A-02, A-03."""
    w = world
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        w.z, w.p = {}, {}
        for code, places in (("F", (("F-01", 100), ("F-02", 50))), ("SL", (("SL-01", 10),)), ("BG", (("BG-01", 5),)),
                             ("EZ", ())):
            w.z[code] = _insert(c, "zone", dict(warehouse_id=w.wh, code=code, name=f"Zóna {code}"))
            for loc, seq in places:
                w.p[loc] = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=w.z[code], code=loc, kind="storage",
                                                       walk_seq=seq))
        w.it = {}
        for sku, extra in (("N1", dict(category="Filtre")), ("N2", {}), ("N3", dict(volume_l=120)),
                           ("N4", dict(category="Filtre")), ("G1", {}), ("G2", {}), ("G3", {})):
            w.it[sku] = _insert(c, "item", dict(owner_id=owner, sku=f"ZON-{sku}", name=f"Artikel {sku}", **extra))
            _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=f"ZON{sku}",
                                            item_id=w.it[sku]), returning=False)
    for sku, loc in (("G1", w.a1), ("G2", w.a2), ("G3", w.a3)):
        w.received_stock(f"ZON{sku}", 20, to=loc)
    w.set("putaway_reserve_min", "0")
    return w


def _one(w, item, source=None):
    with w.db.connect() as c:
        return suggest(c, w.wh, [item], sources={item: source or w.dock})[item]


def _rule(w, seq, zone, **kw):
    return w.do("save_putaway_rule", w.clerk_ctx, warehouse_id=w.wh, seq=seq, zone_code=zone, **kw)["rule_id"]


@pytest.fixture
def clean(zw):
    yield zw
    with zw.db.begin() as c:
        c.execute(f"DELETE FROM {S}.putaway_zone_rule")
        c.execute(f"DELETE FROM {S}.putaway_full")
        c.execute(f"DELETE FROM {S}.putaway_reserve")
    zw.set("putaway_new_item", "none")
    putaway_mod._ABC.clear()


def test_without_rules_a_new_item_gets_no_place_or_the_nearest(clean):
    """Without rules a new item lying nowhere has no suggestion (the worker scans a place), as before; with
    putaway_new_item nearest the empty place nearest to its goods — in the building (zone) of the ramp, which has none
    here, so the first empty place in the walk order (BG-01, 5)."""
    w = clean
    got = _one(w, w.it["N1"])
    assert (got["location_id"], got["rule"]) == (None, None)
    w.set("putaway_new_item", "nearest")
    got = _one(w, w.it["N1"])
    assert (got["rule"], got["location_code"]) == ("empty_near", "BG-01")


def test_a_category_rule_sends_a_new_item_to_its_zone_nearest_to_the_ramp(clean):
    """N1 (Filtre) goes to zone F: the ramp has no walk order, so the start of the walk — F-02 (50) before F-01 (100);
    the category matches without regard to case. N2 has no category: no rule fits, no suggestion. Two new items of the
    zone in one list get two places; from a source in the walk order the nearest place to it."""
    w = clean
    _rule(w, 10, "f", category="filtre")
    got = _one(w, w.it["N1"])
    assert (got["location_code"], got["rule"]) == ("F-02", "zone")
    assert _one(w, w.it["N2"])["location_id"] is None
    with w.db.connect() as c:
        both = suggest(c, w.wh, [w.it["N1"], w.it["N4"]], sources={w.it["N1"]: w.dock, w.it["N4"]: w.dock})
    assert sorted(v["location_code"] for v in both.values()) == ["F-01", "F-02"]
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.location SET walk_seq = 95 WHERE id = %(l)s", {"l": w.dock})
    try:
        assert _one(w, w.it["N1"])["location_code"] == "F-01"
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET walk_seq = NULL WHERE id = %(l)s", {"l": w.dock})


def test_the_first_fitting_rule_decides_and_an_inactive_one_does_not(clean):
    """N3 (120 l): the volume rule (seq 5, from 100 l) sends it to BG before the catch-all rule (seq 50, every item →
    SL); N2 has no volume — the volume rule does not fit it, the catch-all does. An inactive rule is skipped."""
    w = clean
    big = _rule(w, 5, "BG", min_volume_l="100")
    _rule(w, 50, "SL")
    assert _one(w, w.it["N3"])["location_code"] == "BG-01"
    assert _one(w, w.it["N2"])["location_code"] == "SL-01"
    w.do("save_putaway_rule", w.clerk_ctx, warehouse_id=w.wh, seq=5, zone_code="BG", min_volume_l="100",
         is_active=False, rule_id=big)
    assert _one(w, w.it["N3"])["location_code"] == "SL-01"


def test_a_zone_without_a_free_place_is_as_without_zones(clean):
    """The rule's zone EZ has no place: a new item gets no suggestion (putaway_new_item none) or the nearest empty place
    (nearest); an item whose places are full gets the empty place near them as without zones."""
    w = clean
    _rule(w, 10, "EZ")
    assert _one(w, w.it["N1"])["location_id"] is None
    w.set("putaway_new_item", "nearest")
    assert _one(w, w.it["N1"])["rule"] == "empty_near"
    w.do("mark_full", location_id=w.a1, item_id=w.it["G1"])
    got = _one(w, w.it["G1"])
    assert got["rule"] == "empty_near" and got["location_id"] is not None


def test_abc_by_picks_and_issues_sends_full_items_to_their_zone(clean):
    """G1 issued in 8 lines, G2 in 1, G3 never: with the split 80,95 G1 is A, G2 B, G3 C. Rules A → F, C → SL: with
    all its places full G1 gets an empty place of F, G3 of SL; G2 (B) fits no rule — the empty place near its place."""
    w = clean
    w.do("upsert_issue_reason", w.clerk_ctx, code="DIELNA", name="Dielňa")
    for sku, n in (("G1", 8), ("G2", 1)):
        loc = w.a1 if sku == "G1" else w.a2
        for _ in range(n):
            w.do("issue_stock", w.clerk_ctx, warehouse_id=w.wh, reason="DIELNA",
                 issue_lines=[{"location_id": loc, "item_id": w.it[sku], "qty": 1}])
    putaway_mod._ABC.clear()
    with w.db.connect() as c:
        got = abc_classes(c, w.wh)
    assert (got.get(w.it["G1"]), got.get(w.it["G2"]), got.get(w.it["G3"], "C")) == ("A", "B", "C")
    _rule(w, 10, "F", abc="A")
    _rule(w, 20, "SL", abc="c")
    for sku, loc in (("G1", w.a1), ("G2", w.a2), ("G3", w.a3)):
        w.do("mark_full", location_id=loc, item_id=w.it[sku])
    assert (_one(w, w.it["G1"])["location_code"], _one(w, w.it["G1"])["rule"]) == ("F-02", "zone")
    assert _one(w, w.it["G3"])["location_code"] == "SL-01"
    assert _one(w, w.it["G2"])["rule"] == "empty_near"
    assert _one(w, w.it["G1"], source=w.a2)["rule"] == "zone"
    # a place of the item that is not full is still suggested first — zones only choose empty places
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.putaway_full WHERE item_id = %(i)s", {"i": w.it["G1"]})
    assert _one(w, w.it["G1"])["rule"] == "same_item"


def test_hold_keeps_the_zone_place_for_the_item(clean):
    """The worker takes the row of N1: F-02 is held for it, N4 (also Filtre) gets F-01 meanwhile."""
    w = clean
    w.set("putaway_reserve_min", "15")
    try:
        _rule(w, 10, "F", category="Filtre")
        with w.db.connect() as c:
            got = hold(c, w.wh, w.it["N1"], w.dock, w.worker)
        assert (got["location_code"], got["rule"], got["held"]) == ("F-02", "zone", True)
        assert _one(w, w.it["N4"])["location_code"] == "F-01"
        assert _one(w, w.it["N1"])["location_code"] == "F-02"
    finally:
        w.set("putaway_reserve_min", "0")


@pytest.mark.parametrize("kw, code", [
    (dict(zone_code="NOPE"), "not_found"), (dict(seq=0), "bad_payload"), (dict(abc="D"), "bad_payload"),
    (dict(min_weight_kg="5", max_weight_kg="2"), "bad_payload"), (dict(max_volume_l="-1"), "bad_payload"),
    (dict(min_volume_l="abc"), "bad_payload"), (dict(category="x" * 41), "bad_payload")])
def test_a_wrong_rule_is_refused(clean, kw, code):
    w = clean
    with pytest.raises(DomainError) as e:
        w.do("save_putaway_rule", w.clerk_ctx, **{"warehouse_id": w.wh, "seq": 10, "zone_code": "F", **kw})
    assert e.value.code == code


def test_rules_need_the_office_and_an_order_of_their_own(clean):
    w = clean
    with pytest.raises(DomainError):
        w.do("save_putaway_rule", warehouse_id=w.wh, seq=10, zone_code="F")             # a picker may not
    rid = _rule(w, 10, "F")
    with pytest.raises(DomainError) as e:
        _rule(w, 10, "SL")
    assert e.value.code == "duplicate"
    w.do("delete_putaway_rule", w.clerk_ctx, rule_id=rid)
    _rule(w, 10, "SL")


def _step(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def test_the_office_sets_the_rules_on_the_web(clean):
    w = clean
    web = Web(w)
    client = web.client()
    assert web.login(client, "web_kancel", "246810").status_code == 303
    page = client.get(f"/web/putaway-rules?warehouse={w.wh}").text
    assert 'href="/web/putaway-rules"' in page and 'id="rule-form"' in page and "F-01" not in page
    form = {"csrf": client.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "what": "save",
            "seq": "10", "category": "Filtre", "abc": "", "min_volume_l": "", "max_volume_l": "",
            "min_weight_kg": "0,5", "max_weight_kg": "", "target": "zone:F", "is_active": "1"}
    r = client.post("/web/putaway-rules", data=form)
    assert (r.status_code, r.headers["location"]) == (303, f"/web/putaway-rules?warehouse={w.wh}&done=saved")
    bad = client.post("/web/putaway-rules", data={**form, "step": _step(client.get("/web/putaway-rules").text),
                                                   "seq": "11", "min_weight_kg": "9", "max_weight_kg": "1"})
    assert bad.status_code == 400 and 'value="9"' in bad.text
    with w.db.connect() as c:
        (rule,) = c.all(f"SELECT * FROM {S}.putaway_zone_rule")
    assert (rule.category, float(rule.min_weight_kg), rule.zone_id) == ("Filtre", 0.5, w.z["F"])
    page = client.get(f"/web/putaway-rules?warehouse={w.wh}&edit={rule.id}").text
    assert f'name="rule" value="{rule.id}"' in page and "Filtre" in page
    r = client.post("/web/putaway-rules", data={"csrf": client.cookies.get("sm_csrf"), "step": _step(page),
                                                "warehouse": str(w.wh), "rule": str(rule.id), "what": "delete"})
    assert r.status_code == 303
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.putaway_zone_rule")
