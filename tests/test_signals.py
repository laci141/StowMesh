"""Z30 — catching errors during normal work: signals, suspicion score with decay, the other side of an error,
the daily recount list and continuous counting alongside picking. The same test on PostgreSQL and SQL Server.

All tests in the module share one database, so each has its own items, locations and (where it matters)
its own warehouse worker — the "item swap" score is tied to a person."""
from datetime import timedelta
from decimal import Decimal

import pytest

from stowmesh.core import S, Ctx, DomainError
from stowmesh.domain import _insert
from stowmesh.signals import _now_utc, scores
from tests.dbs import shifted

S = "stowmesh"


def _sscc(w):
    w.doc += 1
    return f"97{w.doc:016d}"


def _loc(w, code, walk=None, wh=None, zone=None):
    with w.db.begin() as c:
        zone = zone or c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=wh or w.wh, zone_id=zone, code=code, kind="storage",
                                           walk_seq=walk))


def _item(w, sku, tagged=False):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        item = _insert(c, "item", dict(owner_id=owner, sku=sku, name=sku, tag_tracked=tagged))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=sku.replace("-", ""),
                                        item_id=item), returning=False)
    return item, sku.replace("-", "")


def _user(w, login, *roles):
    with w.db.begin() as c:
        uid = _insert(c, "app_user", dict(login=login, display_name=login))
        for r in roles:
            _insert(c, "user_role", dict(user_id=uid, role=r), returning=False)
    return Ctx(user_id=uid, device_id=w.device)


def _ready(w, code, qty, ctx=None):
    """Order allocated, released, parcel opened; returns (parcel, first open allocation)."""
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("SG"),
               erp_doc_no="SG", lines=[("1", code, qty)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    w.do("release", order_id=oid)
    pid = w.do("open_parcel", ctx, order_id=oid, sscc=_sscc(w))["parcel_id"]
    return pid, _alloc(w, oid)


def _alloc(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})


def _signals(w, loc, item, kind=None):
    with w.db.connect() as c:
        return c.all(f"SELECT kind, weight, user_id, note FROM {S}.stock_signal WHERE location_id = %(l)s "
                     "AND item_id = %(i)s" + (" AND kind = %(k)s" if kind else "") + " ORDER BY id",
                     {"l": loc, "i": item, "k": kind})


def _open_recount(w, loc, item):
    with w.db.connect() as c:
        return c.all(f"SELECT id, scope, item_id FROM {S}.count_location WHERE location_id = %(l)s "
                     "AND status IN ('pending', 'counting') AND (scope = 'full' OR item_id = %(i)s)",
                     {"l": loc, "i": item})


def _scores(w, wh=None, days=0):
    with w.db.connect() as c:
        return scores(c, wh or w.wh, as_of=_now_utc(c) + timedelta(days=days) if days else None)


# ------------------------------------------------------------------ layer 2: scanner questions

def test_empty_question_denied_is_signal_and_recount(world):
    w = world
    item, code = _item(w, "SG-E1")
    loc = _loc(w, "SG-E1")
    w.received_stock(code, 2, to=loc)
    pid, aid = _ready(w, code, 2)
    out = w.do("pick", task_id=w.task(aid), qty=2, parcel_id=pid)
    assert out["ask"] == {"question": "empty", "location_id": loc, "item_id": item}

    assert w.do("answer_check", location_id=loc, item_id=item, question="empty", ok=True) == {"signal": None}
    assert _signals(w, loc, item) == []

    res = w.do("answer_check", location_id=loc, item_id=item, question="empty", ok=False, seen_qty=3)
    assert res["signal"] == "empty_denied"
    sig = _signals(w, loc, item)
    assert [(s.kind, float(s.weight), s.user_id, s.note) for s in sig] == [("empty_denied", 3.0, w.worker, "videl 3")]
    rc = _open_recount(w, loc, item)
    assert [(r.id, r.scope, r.item_id) for r in rc] == [(res["count_location_id"], "item", item)]
    assert w.stock(loc, item) == (0, 0)                          # a signal does not change stock


def test_low_remaining_question(world):
    w = world
    item, code = _item(w, "SG-L1")
    loc = _loc(w, "SG-L1")
    w.received_stock(code, 5, to=loc)
    pid, aid = _ready(w, code, 3)
    out = w.do("pick", task_id=w.task(aid), qty=3, parcel_id=pid)
    assert out["ask"]["question"] == "remaining" and Decimal(out["ask"]["qty"]) == 2
    res = w.do("answer_check", location_id=loc, item_id=item, question="remaining", ok=False, seen_qty=4)
    assert res["signal"] == "low_qty_mismatch"
    assert w.stock(loc, item) == (2, 0)


def test_no_question_above_threshold(world):
    w = world
    item, code = _item(w, "SG-L2")
    loc = _loc(w, "SG-L2")
    w.received_stock(code, 10, to=loc)
    pid, aid = _ready(w, code, 3)
    assert "ask" not in w.do("pick", task_id=w.task(aid), qty=3, parcel_id=pid)


# ------------------------------------------------------------------ "Not found", "Later", "Found here"

def test_not_found_stops_reserving_location_until_recount(world):
    w = world
    item, code = _item(w, "SG-N1")
    l1, l2 = _loc(w, "SG-N1A"), _loc(w, "SG-N1B")
    w.received_stock(code, 4, to=l1)
    w.received_stock(code, 4, to=l2)
    pid, aid = _ready(w, code, 3)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT location_id FROM {S}.stock s JOIN {S}.allocation a ON a.stock_id = s.id "
                        "WHERE a.id = %(a)s", {"a": aid}) == l1
    res = w.do("pick_short", task_id=w.task(aid), reason="not_found")
    assert (Decimal(res["reallocated"]), Decimal(res["short"])) == (3, 0)         # line rest from 2nd location
    assert [s.kind for s in _signals(w, l1, item)] == ["not_found"]
    assert w.stock(l1, item) == (4, 0)                           # nothing was written off
    assert _open_recount(w, l1, item)

    # the next order does not allocate from l1 until the recount finishes
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("SG"),
               erp_doc_no="SG", lines=[("1", code, 2)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "short"
    assert w.stock(l1, item) == (4, 0) and w.stock(l2, item) == (4, 4)


def test_later_from_three_people_flags_location(world):
    w = world
    item, code = _item(w, "SG-K1")
    loc = _loc(w, "SG-K1")
    w.received_stock(code, 6, to=loc)
    _, aid = _ready(w, code, 2)
    people = [w.ctx, _user(w, "sg_k2", "picker"), _user(w, "sg_k3", "picker")]
    r = w.do("pick_later", people[0], task_id=w.task(aid))
    r = w.do("pick_later", people[0], task_id=w.task(aid))        # the same person is not counted twice
    assert (r["later_by"], r["recount"]) == (1, None)
    r = w.do("pick_later", people[1], task_id=w.task(aid))
    assert (r["later_by"], r["recount"]) == (2, None)
    assert _signals(w, loc, item) == []
    r = w.do("pick_later", people[2], task_id=w.task(aid))
    assert r["later_by"] == 3 and r["recount"]
    assert [s.kind for s in _signals(w, loc, item)] == ["later_repeated"]


def test_later_older_than_a_day_does_not_count(world):
    w = world
    item, code = _item(w, "SG-K2")
    loc = _loc(w, "SG-K2")
    w.received_stock(code, 6, to=loc)
    _, aid = _ready(w, code, 2)
    old = shifted(w.dialect, "now", -25, "hour")
    with w.db.begin() as c:
        for u in (_user(w, "sg_k4", "picker"), _user(w, "sg_k5", "picker")):
            c.execute(f"INSERT INTO {S}.event_log (occurred_at, event_type, user_id, payload) "
                      f"VALUES ({old}, 'pick_later', %(u)s, %(p)s)",
                      {"u": u.user_id, "p": f'{{"location_id": {loc}, "item_id": {item}, "allocation_id": {aid}}}'})
    r = w.do("pick_later", task_id=w.task(aid))
    assert (r["later_by"], r["recount"]) == (1, None)


def test_found_here_signal_and_item_recount(world):
    w = world
    item, _ = _item(w, "SG-F1")
    loc = _loc(w, "SG-F1")
    res = w.do("found_here", location_id=loc, item_id=item, qty=2)
    assert [(s.kind, float(s.weight), s.note) for s in _signals(w, loc, item)] == [("found_here", 3.0, "videl 2")]
    rc = _open_recount(w, loc, item)
    assert [(r.id, r.scope) for r in rc] == [(res["count_location_id"], "item")]
    assert w.stock(loc, item) == (0, 0)


def test_scan_of_empty_tag_is_signal_even_when_rejected(world):
    w = world
    w.set("tags_enabled", 1)
    try:
        item, code = _item(w, "SG-T1", tagged=True)
        loc = _loc(w, "SG-T1")
        t1, t2 = w.tags(2)
        w.received_stock(code, 2, to=loc, tag_code=t1)
        w.received_stock(code, 2, to=loc, tag_code=t2)
        pid, aid = _ready(w, code, 2)
        w.do("pick", task_id=w.task(aid), qty=2, parcel_id=pid, tag_code=t1)
        pid, aid = _ready(w, code, 2)
        with pytest.raises(DomainError) as e:
            w.do("pick", task_id=w.task(aid), qty=2, parcel_id=pid, tag_code=t1)
        assert e.value.code == "empty_tag"
        assert "inactive_tag_scan" in [s.kind for s in _signals(w, loc, item)]
        w.do("pick", task_id=w.task(aid), qty=2, parcel_id=pid, tag_code=t2)
    finally:
        w.set("tags_enabled", 0)


# ------------------------------------------------------------------ score: decay and the other side of an error

def test_score_decays_by_half_life(world):
    w = world
    item, _ = _item(w, "SG-D1")
    loc = _loc(w, "SG-D1")
    w.do("report_signal", w.boss_ctx, location_id=loc, kind="found_here", item_id=item)
    assert _scores(w)[(loc, item)] == pytest.approx(3.0, rel=0.01)
    assert _scores(w, days=14)[(loc, item)] == pytest.approx(1.5, rel=0.01)     # half-life 14 days
    assert _scores(w, days=28)[(loc, item)] == pytest.approx(0.75, rel=0.01)
    assert (loc, item) not in _scores(w, days=14 * 7)                          # after 6 half-lives it is not counted


def test_score_counts_signal_stamped_just_after_now(world):
    """SQL Server clock on Linux (CI) need not be monotonic between sessions: a signal written just before
    the computation may have occurred_at slightly later than "now" read afterwards. Score without as_of must count it
    at full weight (not more)."""
    w = world
    item, _ = _item(w, "SG-D2")
    loc = _loc(w, "SG-D2")
    w.do("report_signal", w.boss_ctx, location_id=loc, kind="found_here", item_id=item)
    later = shifted(w.dialect, "now", 2, "second")
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.stock_signal SET occurred_at = {later} WHERE location_id = %(l)s", {"l": loc})
    assert _scores(w)[(loc, item)] == pytest.approx(3.0, abs=1e-9)


def test_shortage_suspects_neighbouring_locations(world):
    """Shortage at L for item A: half the weight to neighbours in the same zone (±2 by walk order) —
    the goods may have ended up one spot over (wrong putaway)."""
    w = world
    item, _ = _item(w, "SG-S1")
    l100, l101, l102, l103, l98 = (_loc(w, f"SG-S{n}", walk=n) for n in (100, 101, 102, 103, 98))
    w.do("report_signal", w.boss_ctx, location_id=l100, kind="not_found", item_id=item)
    sc = _scores(w)
    assert sc[(l100, item)] == pytest.approx(3.0, rel=0.01)
    assert sc[(l101, item)] == pytest.approx(1.5, rel=0.01)
    assert sc[(l102, item)] == pytest.approx(1.5, rel=0.01)
    assert sc[(l98, item)] == pytest.approx(1.5, rel=0.01)
    assert (l103, item) not in sc


def test_shortage_suspects_what_the_same_person_picked_nearby_in_time(world):
    """Shortage of item A that the picker was picking: half the weight to items the same person took ±30 min —
    they may have taken B instead of A (item swap)."""
    w = world
    jozo = _user(w, "sg_jozo", "picker")
    a, a_code = _item(w, "SG-Z1")
    b, b_code = _item(w, "SG-Z2")
    la, lb = _loc(w, "SG-Z1"), _loc(w, "SG-Z2")
    w.received_stock(a_code, 5, to=la)
    w.received_stock(b_code, 5, to=lb)
    pid, aid = _ready(w, b_code, 1, ctx=jozo)
    w.do("pick", jozo, task_id=w.task(aid), qty=1, parcel_id=pid)
    _, aid = _ready(w, a_code, 1, ctx=jozo)
    w.do("pick_short", jozo, task_id=w.task(aid), reason="short")
    sc = _scores(w)
    assert sc[(la, a)] == pytest.approx(3.0, rel=0.01)
    assert sc[(lb, b)] == pytest.approx(1.5, rel=0.01)
    assert (lb, a) not in sc


# ------------------------------------------------------------------ daily recount list

@pytest.fixture(scope="module")
def wh2(world):
    """Second warehouse without stock: the list contains only what follows from signals."""
    w = world
    with w.db.begin() as c:
        wh = _insert(c, "warehouse", dict(code="W2", name="Sklad 2"))
        zone = _insert(c, "zone", dict(warehouse_id=wh, code="B", name="Regály B"))
    return wh, [_loc(w, f"W2-{i}", wh=wh, zone=zone) for i in range(5)]


def test_recount_list_ranks_by_score_threshold_and_skips_busy(world, wh2):
    w = world
    wh, (l1, l2, l3, l4, _) = wh2
    with w.db.begin() as c:
        for loc, item, weight in ((l1, w.x, 5), (l2, w.x, 2), (l3, w.y, 0.5), (l4, w.x, 9), (l2, w.y, 1.5)):
            _insert(c, "stock_signal", dict(warehouse_id=wh, location_id=loc, item_id=item, kind="manual_entry",
                                            weight=weight), returning=False)
    w.do("create_count", w.boss_ctx, warehouse_id=wh, location_ids=[l4], scope="item", item_id=w.x)

    res = w.do("recount_list", w.boss_ctx, warehouse_id=wh)
    got = [(r["location_id"], r["item_id"], r["scope"], r["score"]) for r in res["items"]]
    # l4 has an open round; l3 is below threshold 1; on l2 only the item with the higher score (one round per location)
    assert got == [(l1, w.x, "item", pytest.approx(5, rel=0.01)), (l2, w.x, "item", pytest.approx(2, rel=0.01))]
    assert w.do("recount_list", w.boss_ctx, warehouse_id=wh)["items"] == []   # already planned


def test_recount_list_rest_of_capacity_is_cyclic_by_coverage(world):
    w = world
    w.set("recount_min_score", 1000000)
    try:
        res = w.do("recount_list", w.boss_ctx, warehouse_id=w.wh, limit=3)
    finally:
        w.set("recount_min_score", 1)
    assert len(res["items"]) == 3
    assert all(r["scope"] == "full" and r["item_id"] is None for r in res["items"])
    with w.db.connect() as c:
        for r in res["items"]:
            assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock WHERE location_id = %(l)s AND qty > 0",
                            {"l": r["location_id"]})


def test_recount_list_requires_counting_role(world):
    w = world
    with pytest.raises(DomainError):
        w.do("recount_list", _user(w, "sg_only_picker", "picker"), warehouse_id=w.wh)


# ------------------------------------------------------------------ continuous counting alongside picking

def test_pick_count_offers_most_suspicious_item_on_the_spot(world):
    w = world
    fero = _user(w, "sg_fero", "picker")
    p, p_code = _item(w, "SG-P1")
    q, q_code = _item(w, "SG-P2")
    loc = _loc(w, "SG-P1")
    w.received_stock(p_code, 6, to=loc)
    w.received_stock(q_code, 6, to=loc)
    w.do("report_signal", w.boss_ctx, location_id=loc, kind="wrong_item_scan", item_id=q)

    pid, aid = _ready(w, p_code, 3, ctx=fero)
    w.set("pick_count_pct", 0)
    assert "count_task" not in w.do("pick", fero, task_id=w.task(aid), qty=1, parcel_id=pid)
    w.set("pick_count_pct", 100)
    try:
        out = w.do("pick", fero, task_id=w.task(aid), qty=1, parcel_id=pid)
        assert out["count_task"]["location_id"] == loc
        assert out["count_task"]["item_id"] == q                 # not the picked item but the suspicious one
        assert [r.id for r in _open_recount(w, loc, q)] == [out["count_task"]["count_location_id"]]
        # a count is already waiting at the location — a second one is not offered
        assert "count_task" not in w.do("pick", fero, task_id=w.task(aid), qty=1, parcel_id=pid)
    finally:
        w.set("pick_count_pct", 0)


def test_pick_count_without_suspicion_counts_whole_location_with_cooldown(world):
    """Without suspicion the whole location is offered (finds goods the system does not expect — 06: 59 % of diffs),
    but not again until the cooldown since the last full count has passed."""
    w = world
    item, code = _item(w, "SG-P3")
    loc = _loc(w, "SG-P3")
    w.received_stock(code, 6, to=loc)
    picker = _user(w, "sg_p3", "picker")
    pid, aid = _ready(w, code, 3, ctx=picker)
    w.set("pick_count_pct", 100)
    try:
        out = w.do("pick", picker, task_id=w.task(aid), qty=1, parcel_id=pid)
        task = out["count_task"]
        assert (task["location_id"], task["item_id"], task["scope"]) == (loc, None, "full")
        assert "count_task" not in w.do("pick", picker, task_id=w.task(aid), qty=1, parcel_id=pid)   # already waiting

        with w.db.connect() as c:
            cid = c.scalar(f"SELECT count_id FROM {S}.count_location WHERE id = %(i)s", {"i": task["count_location_id"]})
        w.do("count_scan", count_id=cid, location_id=loc, item_id=item, qty=4)
        assert w.do("finish_location", count_id=cid, location_id=loc)["status"] == "done"
        assert "count_task" not in w.do("pick", picker, task_id=w.task(aid), qty=1, parcel_id=pid)   # cooldown 90 d
    finally:
        w.set("pick_count_pct", 0)
    assert w.stock(loc, item) == (3, 0)


def test_surplus_suspects_other_locations_of_the_item(world):
    """Surplus at B ("Found here"): the item is likely missing where the system records it (06: 54 % of found goods)."""
    w = world
    item, code = _item(w, "SG-O1")
    home, other, empty = _loc(w, "SG-O1A"), _loc(w, "SG-O1B"), _loc(w, "SG-O1C")
    w.received_stock(code, 3, to=home)
    w.do("report_signal", w.boss_ctx, location_id=other, kind="found_here", item_id=item)
    sc = _scores(w)
    assert sc[(other, item)] == pytest.approx(3.0, rel=0.01)
    assert sc[(home, item)] == pytest.approx(1.5, rel=0.01)
    assert (empty, item) not in sc


def test_count_shortage_suspects_neighbours(world):
    w = world
    item, _ = _item(w, "SG-C1")
    l200, l201, l205 = (_loc(w, f"SG-C{n}", walk=n) for n in (200, 201, 205))
    w.do("report_signal", w.boss_ctx, location_id=l200, kind="count_difference", item_id=item, note="-2")
    sc = _scores(w)
    assert sc[(l201, item)] == pytest.approx(1.0, rel=0.01)
    assert (l205, item) not in sc
    assert (l200, item) not in sc                 # the corrected location itself is not suspicious (06: 2.5 % vs 12 %)


def test_shortage_suspects_other_locations_of_the_item(world):
    """Shortage at L: the item may lie at another of its locations (06: difference in 16 % vs 12 % average)."""
    w = world
    item, code = _item(w, "SG-O2")
    here, other, empty = _loc(w, "SG-O2A"), _loc(w, "SG-O2B"), _loc(w, "SG-O2C")
    w.received_stock(code, 3, to=other)
    w.do("report_signal", w.boss_ctx, location_id=here, kind="not_found", item_id=item)
    sc = _scores(w)
    assert sc[(here, item)] == pytest.approx(3.0, rel=0.01)
    assert sc[(other, item)] == pytest.approx(1.5, rel=0.01)
    assert (empty, item) not in sc


# ------------------------------------------------------------------ score cost during picking (finding #115)

def _statements(w, fn):
    from stowmesh import db as dbmod
    n, orig = [0], dbmod.Conn._run

    def counted(self, sql, params, fetch):
        n[0] += 1
        return orig(self, sql, params, fetch)
    dbmod.Conn._run = counted
    try:
        with w.db.connect() as c:
            fn(c)
    finally:
        dbmod.Conn._run = orig
    return n[0]


def test_location_score_equals_warehouse_slice(world):
    """Score of one location (during picking) = slice of the warehouse-wide score — for all scenarios of this module
    (direct signals, neighbours, item swap, surplus elsewhere)."""
    w = world
    with w.db.connect() as c:
        now = _now_utc(c)
        full = scores(c, w.wh, as_of=now)
        locs = {k[0] for k in full}
        assert len(locs) > 10
        for loc in locs:
            one = scores(c, w.wh, as_of=now, location_id=loc)
            want = {k: v for k, v in full.items() if k[0] == loc}
            assert one.keys() == want.keys(), loc
            for k, v in want.items():
                assert one[k] == pytest.approx(v, rel=1e-9), k


def test_pick_count_scoring_cost_does_not_grow_with_signals(world):
    """Continuous counting runs in the picking transaction: the number of SQL statements for location and warehouse
    score is constant, independent of the number of shortage signals (previously 1 query per signal with a user)."""
    from stowmesh.core import signal
    from stowmesh.signals import suspicion_at
    w = world
    item, _ = _item(w, "SG-COST")
    loc = _loc(w, "SG-COST", walk=900)
    picker = _user(w, "sg_cost", "picker")

    def cost():
        return (_statements(w, lambda c: suspicion_at(c, w.wh, loc)),
                _statements(w, lambda c: scores(c, w.wh)))

    before = cost()
    with w.db.begin() as c:
        for _ in range(150):
            signal(c, picker, w.wh, loc, item, "pick_short")
    assert cost() == before
    assert before[0] <= 8
