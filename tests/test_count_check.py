"""Z81: count with a check — when finishing a place, first decide about the unentered items
(not found / skip for now), then count mismatching quantities once more blind. Three different numbers = uncertain
item: stock does not change and someone else recounts it.

The old WMS silently summed 2 + 3 = 5 when the worker meant to overwrite; here a mismatching sum stops finishing."""
import pytest

from stowmesh.domain import Ctx, DomainError, _insert

S = "stowmesh"


@pytest.fixture
def w(world):
    world.set("count_check", 1)
    return world


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def _counter(w, login):
    with w.db.begin() as c:
        uid = _insert(c, "app_user", dict(login=login, display_name=login))
        _insert(c, "user_role", dict(user_id=uid, role="counter"), returning=False)
    return Ctx(user_id=uid, device_id=w.device)


def _count(w, loc):
    return w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]


def _refused(w, code, command, **kw):
    with pytest.raises(DomainError) as e:
        w.do(command, **kw)
    assert e.value.code == code, e.value
    return e.value


def _entry(w, loc, item):
    with w.db.connect() as c:
        return c.one(f"SELECT e.* FROM {S}.count_entry e JOIN {S}.count_location cl ON cl.id = e.count_location_id "
                     "WHERE cl.location_id = %(l)s AND e.item_id = %(i)s ORDER BY e.id DESC", {"l": loc, "i": item})


def test_matching_count_needs_no_check(w):
    loc = _loc(w, "K-01")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and res["changes"] == [] and res["uncertain"] == []


def test_difference_is_written_only_after_a_matching_second_count(w):
    loc = _loc(w, "K-02")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4)
    e = _refused(w, "count_check", "finish_location", count_id=cid, location_id=loc)
    assert e.data["items"] == [{"item_id": w.y, "sku": "Y-200", "tag_code": None}]       # without quantities (blind)
    assert w.stock(loc, w.y)[0] == 5
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="check")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and [ch["delta"] for ch in res["changes"]] == ["-1"]
    assert w.stock(loc, w.y)[0] == 4


def test_add_instead_of_set_is_caught(w):
    """2 pcs in a box, later the same box found again and 3 entered — added up to 5 although there are 3."""
    loc = _loc(w, "K-03")
    w.received_stock("Y200", 3, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=2)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=3, mode="add", from_qty=2)
    _refused(w, "count_check", "finish_location", count_id=cid, location_id=loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=3, mode="check")   # = book: first was wrong
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 3


def test_three_different_numbers_keep_stock_and_send_someone_else(w):
    loc = _loc(w, "K-04")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=7)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6, mode="check")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "incomplete" and res["changes"] == []
    assert res["uncertain"] == [{"item_id": w.y, "sku": "Y-200", "tag_code": None}]
    assert w.stock(loc, w.y)[0] == 5                                   # stock does not change twice
    e = _entry(w, loc, w.y)
    assert (e.outcome, e.qty_counted, e.check_qty, e.expected_qty) == ("uncertain", 7, 6, 5)   # auxiliary signal
    with w.db.connect() as c:
        rc = c.one(f"SELECT * FROM {S}.count_location WHERE id = %(r)s", {"r": e.recount_location_id})
        kind = c.scalar(f"SELECT kind FROM {S}.count_doc WHERE id = %(d)s", {"d": rc.count_id})
        covered = c.scalar(f"SELECT last_counted_at FROM {S}.location_last_count WHERE location_id = %(l)s", {"l": loc})
    assert (rc.status, rc.scope, rc.item_id, rc.location_id, kind) == ("pending", "item", w.y, loc, "recount")
    assert covered is None                                             # the place is not fully counted
    _refused(w, "other_counter", "count_scan", count_id=rc.count_id, location_id=loc, item_id=w.y, qty=5)
    _refused(w, "other_counter", "finish_location", count_id=rc.count_id, location_id=loc)
    other = _counter(w, "fero")
    w.do("count_scan", ctx=other, count_id=rc.count_id, location_id=loc, item_id=w.y, qty=6)
    w.do("count_scan", ctx=other, count_id=rc.count_id, location_id=loc, item_id=w.y, qty=6, mode="check")
    res = w.do("finish_location", ctx=other, count_id=rc.count_id, location_id=loc)
    assert res["status"] == "done" and [ch["delta"] for ch in res["changes"]] == ["1"]
    assert w.stock(loc, w.y)[0] == 6


def test_supervisor_may_recount_own_uncertain_item(w):
    loc = _loc(w, "K-05")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", ctx=w.boss_ctx, count_id=cid, location_id=loc, item_id=w.y, qty=7)
    w.do("count_scan", ctx=w.boss_ctx, count_id=cid, location_id=loc, item_id=w.y, qty=6, mode="check")
    w.do("finish_location", ctx=w.boss_ctx, count_id=cid, location_id=loc)
    rc = _entry(w, loc, w.y).recount_location_id
    with w.db.connect() as c:
        rcid = c.scalar(f"SELECT count_id FROM {S}.count_location WHERE id = %(r)s", {"r": rc})
    w.do("count_scan", ctx=w.boss_ctx, count_id=rcid, location_id=loc, item_id=w.y, qty=5)
    assert w.do("finish_location", ctx=w.boss_ctx, count_id=rcid, location_id=loc)["status"] == "done"


def test_missing_items_must_be_decided_first(w):
    loc = _loc(w, "K-06")
    w.received_stock("X100", 3, to=loc)
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4)
    e = _refused(w, "count_open", "finish_location", count_id=cid, location_id=loc)    # krok 1 pred krokom 2
    assert e.data["items"] == [{"item_id": w.x, "sku": "X-100", "tag_code": None}]
    _refused(w, "bad_qty", "count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=1, mode="not_found")
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=0, mode="not_found")
    _refused(w, "bad_state", "count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=0, mode="not_found")
    e = _refused(w, "count_check", "finish_location", count_id=cid, location_id=loc)   # „not found“ is a check
    assert [i["item_id"] for i in e.data["items"]] == [w.y]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="check")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done"
    assert sorted(ch["delta"] for ch in res["changes"]) == ["-1", "-3"]
    assert w.stock(loc, w.x)[0] == 0 and w.stock(loc, w.y)[0] == 4


def test_partial_count_skips_items_without_any_trace(w):
    """Need not count the whole place — all pieces of the selected items suffice, the rest is skipped for now."""
    loc = _loc(w, "K-07")
    w.received_stock("X100", 3, to=loc)
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    res = w.do("finish_location", count_id=cid, location_id=loc, partial=True)
    assert (res["status"], res["skipped"], res["recount_count_location_id"], res["changes"]) == ("incomplete", 1, None, [])
    assert w.stock(loc, w.x)[0] == 3
    assert _entry(w, loc, w.x).outcome == "skipped"
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s", {"l": loc})
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.stock_signal WHERE location_id = %(l)s", {"l": loc})
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE location_id = %(l)s "
                            "AND status IN ('pending', 'counting')", {"l": loc})


def test_skipped_item_of_a_recount_round_gets_a_new_round(w):
    loc = _loc(w, "K-08")
    w.received_stock("Y200", 5, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc], kind="recount", scope="item",
               item_id=w.y)["count_id"]
    res = w.do("finish_location", count_id=cid, location_id=loc, partial=True)
    assert res["skipped"] == 1 and res["recount_count_location_id"]


def test_check_after_a_movement_means_counting_the_item_again(w):
    loc, other = _loc(w, "K-09"), _loc(w, "K-09B")
    w.received_stock("Y200", 5, to=loc)
    with w.db.connect() as c:
        sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND qty > 0", {"l": loc})
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=1)
    assert w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="check")["needs_recount"]
    e = _refused(w, "count_open", "finish_location", count_id=cid, location_id=loc)
    assert [i["item_id"] for i in e.data["items"]] == [w.y]
    _refused(w, "bad_state", "count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=3, mode="check")
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=3, mode="recount")   # fyzicky 5 − 1 − 1
    _refused(w, "count_check", "finish_location", count_id=cid, location_id=loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=3, mode="check")
    assert [ch["delta"] for ch in w.do("finish_location", count_id=cid, location_id=loc)["changes"]] == ["-1"]
    assert w.stock(loc, w.y)[0] == 3


def test_new_entry_after_check_needs_a_new_check(w):
    loc = _loc(w, "K-10")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="check")
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=8, mode="set", from_qty=4)
    _refused(w, "count_check", "finish_location", count_id=cid, location_id=loc)


def test_tag_not_found(w):
    w.set("tags_enabled", 1)
    loc, away = _loc(w, "K-11"), _loc(w, "K-11B")
    k1, k2 = w.tags(2)
    w.received_stock("Y200", 4, to=loc, tag_code=k1)
    w.received_stock("Y200", 6, to=loc, tag_code=k2)
    k3, = w.tags(1)
    w.received_stock("X100", 2, to=away, tag_code=k3)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, tag_code=k1, qty=4)
    e = _refused(w, "count_open", "finish_location", count_id=cid, location_id=loc)
    assert e.data["items"] == [{"item_id": w.y, "sku": "Y-200", "tag_code": k2}]
    _refused(w, "bad_state", "count_scan", count_id=cid, location_id=loc, tag_code=k3, qty=0, mode="not_found")
    w.do("count_scan", count_id=cid, location_id=loc, tag_code=k2, qty=0, mode="not_found")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and [ch["delta"] for ch in res["changes"]] == ["-6"]


def test_api_hides_uncertain_recount_from_who_counted_twice(w):
    from fastapi.testclient import TestClient

    from stowmesh.api import create_app
    from stowmesh.api.auth import issue_token, set_pin
    loc = _loc(w, "K-13")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=7)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6, mode="check")
    w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        rcid = c.scalar(f"SELECT count_id FROM {S}.count_location WHERE id = %(r)s",
                        {"r": _entry(w, loc, w.y).recount_location_id})
    _counter(w, "zuzka")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")

    def rows(login):
        set_pin(w.db, login, "123456")
        tok = client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                          headers={"Authorization": f"Bearer {device}"}).json()["token"]
        auth = {"Authorization": f"Bearer {tok}"}
        r = client.get("/v1/work/count", params={"count_id": rcid}, headers=auth).json()["rows"]
        return r, [client.get(f"/v1/work/count/{x['count_location_id']}", headers=auth).json() for x in r]

    assert rows("jano") == ([], [])
    (row,), (detail,) = rows("zuzka")
    assert row["uncertain"] is True and row["sku"] == "Y-200"
    assert detail["check"] is True and [e["sku"] for e in detail["entries"]] == ["Y-200"]


def test_setting_off_keeps_one_count(w):
    w.set("count_check", 0)
    loc = _loc(w, "K-12")
    w.received_stock("Y200", 5, to=loc)
    cid = _count(w, loc)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4)
    assert [ch["delta"] for ch in w.do("finish_location", count_id=cid, location_id=loc)["changes"]] == ["-1"]
