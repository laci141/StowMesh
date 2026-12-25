"""B2 (design 20 chapter 5): the codes of a warehouse the scanner keeps to read a scan without the network —
GET /v1/sync/codes in parts with a hash each. Every kept answer must be what GET /v1/scan says in any context."""
import uuid

import pytest

from stowmesh.api import scan
from stowmesh.api.auth import issue_token
from stowmesh.api.codes import BUCKETS, bucket_of
from stowmesh.domain import _insert
from tests.test_api_reads import st  # noqa: F401 (fixture)
from tests.test_e4 import _item
from tests.test_review_v4e import _loc, _order, _start_pick
from tests.test_task_codes import _plain

S = "stowmesh"


@pytest.fixture(scope="module")
def edge(st):  # noqa: F811
    """Codes the device must not read by itself: an SKU that is also a place, SKUs differing only by case, an SKU of
    the form of an own tag, a tag without stock (it may be an issued one)."""
    rd, s = st
    w = rd.w
    (empty,) = w.tags(1)
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        # ABC-LOW next to abc-low only where the database compares case (the others refuse it as a duplicate)
        for sku in ("A-01", "abc-low", "TG0000000019", "PLAIN-1") + (("ABC-LOW",) if w.dialect == "postgresql" else ()):
            _insert(c, "item", dict(owner_id=owner, sku=sku, name=f"Item {sku}"))
        _insert(c, "location", dict(warehouse_id=w.wh, code=empty, kind="tag", parent_id=w.a1,
                                    parent_kind="storage", tag_item_id=w.x))
    return rd, {**s, "empty": empty}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(scan, "SYNC_TTL", 0)          # every call reads the database again


def _expand(got, row):
    """The short row as the app expands it (WarehouseCodes in app/lib/warehouse_codes.dart)."""
    asked, code, kind, warehouses, what = row
    if kind == "item":
        loc, items = None, [dict(zip(got["item_columns"], i)) for i in what]
    else:
        loc, items = dict(zip(got["location_columns"], what)), []
    return {"asked": asked, "code": code, "kind": kind, "matches": [kind], "warehouses": warehouses, "location": loc,
            "items": items}


def _all(rd, wh=None):
    got = rd.get("/v1/sync/codes", warehouse_id=wh or rd.w.wh, bucket=list(range(BUCKETS))).json()
    rows = [_expand(got, r) for p in got["parts"].values() for r in p["rows"]]
    assert all(bucket_of(r[0]) == int(b) for b, p in got["parts"].items() for r in p["rows"])
    return rows


def test_every_kept_answer_is_what_the_scan_says(edge):
    rd, s = edge
    w = rd.w
    rows = {r["asked"]: r for r in _all(rd)}
    assert {"A-02", "A-03", s["tag"], "X-100", "8580001234567", "PLAIN-1", "abc-low"} <= set(rows)
    # the SKU of a place, an SKU another database reads as another one too, the form of an own tag, a tag without stock
    assert not {"A-01", "ABC-LOW", "TG0000000019", s["empty"]} & set(rows)
    if w.dialect == "postgresql":
        assert len(rows["abc-low"]["items"]) == 2                 # as scanned and in upper case (review v19 S4)
    for code, r in rows.items():
        for context in ("any", "place", "item"):
            one = rd.get("/v1/scan", code=code, warehouse_id=w.wh, context=context).json()
            assert _plain(one) and one["issued"] is None, (code, context, one)
            assert {k: one[k] for k in ("code", "kind", "matches", "location", "warehouses", "items")} == \
                   {k: r[k] for k in ("code", "kind", "matches", "location", "warehouses", "items")}, (code, context)


def test_only_the_parts_a_change_touches_differ(edge):
    rd, _ = edge
    w = rd.w
    before = rd.get("/v1/sync/codes", warehouse_id=w.wh).json()
    assert len(before["buckets"]) == BUCKETS and before["count"] == len(_all(rd))
    b = bucket_of("A-02")
    part = rd.get("/v1/sync/codes", warehouse_id=w.wh, bucket=[b, b]).json()["parts"]
    assert list(part) == [str(b)] and part[str(b)]["hash"] == before["buckets"][b]
    assert "A-02" in {r[0] for r in part[str(b)]["rows"]}
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.location SET code = 'A-02X' WHERE code = 'A-02'")
    try:
        after = rd.get("/v1/sync/codes", warehouse_id=w.wh).json()["buckets"]
        changed = {b for b in range(BUCKETS) if after[b] != before["buckets"][b]}
        # the place and the tags or stock rows naming it as their parent are not there — only its old and new code
        assert changed == {bucket_of("A-02"), bucket_of("A-02X")}
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET code = 'A-02' WHERE code = 'A-02X'")
    assert rd.get("/v1/sync/codes", warehouse_id=w.wh).json()["buckets"] == before["buckets"]


def test_one_reading_serves_the_devices_for_a_while_gzipped(edge, monkeypatch):
    rd, _ = edge
    w = rd.w
    monkeypatch.setattr(scan, "SYNC_TTL", 3600)
    first = rd.get("/v1/sync/codes", warehouse_id=w.wh)
    assert rd.get("/v1/sync/codes", warehouse_id=w.wh, bucket=list(range(BUCKETS))).headers["content-encoding"] == "gzip"
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.location SET code = 'A-02X' WHERE code = 'A-02'")
    try:
        assert rd.get("/v1/sync/codes", warehouse_id=w.wh).json() == first.json()     # the same reading
        monkeypatch.setattr(scan, "SYNC_TTL", 0)
        assert rd.get("/v1/sync/codes", warehouse_id=w.wh).json() != first.json()
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.location SET code = 'A-02' WHERE code = 'A-02X'")


def test_a_part_out_of_range_and_another_warehouse(edge):
    rd, _ = edge
    r = rd.get("/v1/sync/codes", warehouse_id=rd.w.wh, bucket=[BUCKETS])
    assert (r.status_code, r.json()["error"]) == (422, "bad_payload")
    rows = _all(rd, 999)
    assert rows and all(r["kind"] == "item" for r in rows)       # items belong to no warehouse; places to theirs


def test_steps_written_for_this_person(edge):
    """Review run 256: the device asks which of its queued steps are written (a late or lost answer) — a written step
    is; a refused one, one never seen and one of another device are not."""
    rd, _ = edge
    w = rd.w
    done, refused, unseen = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    auth = {"Authorization": f"Bearer {rd.token}"}
    stock = w.received_stock("X100", 1)["stock_id"]
    r = rd.client.post("/v1/commands/putaway", headers=auth,
                       json={"step_id": str(done), "stock_id": stock, "qty": 1, "to_location_id": w.a2})
    assert r.status_code == 200, r.text
    answer = r.json()
    r = rd.client.post("/v1/commands/putaway", headers=auth,
                       json={"step_id": str(refused), "stock_id": stock, "qty": 99, "to_location_id": w.a2})
    assert r.status_code >= 400, r.text
    got = rd.get("/v1/sync/steps", step_id=[str(unseen), str(refused), str(done), str(done).upper()])
    assert got.status_code == 200, got.text
    assert got.json() == {"written": [str(done)]}
    got = rd.get("/v1/sync/steps", step_id=[str(unseen), str(refused), str(done)], results=True).json()
    assert got == {"written": [str(done)], "results": {str(done): answer}}      # review v21 A7: the answer that was lost

    with w.db.begin() as c:
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.device WHERE code = 'RF-SYNC-2'"):
            _insert(c, "device", dict(code="RF-SYNC-2", kind="scanner"))
    other = issue_token(w.db, "RF-SYNC-2")
    login = rd.client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                           headers={"Authorization": f"Bearer {other}"})
    assert login.status_code == 200, login.text
    # Z107: the same person on the scanner connected as another device (another person: test_step_identity.py)
    assert rd.get("/v1/sync/steps", token=login.json()["token"], step_id=[str(done)]).json() == {"written": [str(done)]}
    assert rd.get("/v1/sync/steps", step_id=["no-uuid"]).status_code == 422


def test_a_step_waiting_for_a_replan_is_not_written(edge):
    """Review v20 chapter C: the pick hit goods of another order and waits (202, final = false) — nothing is picked yet,
    so the device must keep the step; the same step after the replan is written."""
    rd, _ = edge
    w = rd.w
    _item(w, "SYNC1")
    here, there = _loc(w, "SY-01", walk=10), _loc(w, "SY-02", walk=20)
    w.received_stock("SYNC1", 10, to=here)
    _order(w, "SYNC1", 10)
    w.received_stock("SYNC1", 1, to=there)
    parcel, allocation = _start_pick(w, _order(w, "SYNC1", 1), "970000000000000002")
    step = str(uuid.uuid4())
    body = {"step_id": step, "task_id": w.task(allocation), "qty": 1, "parcel_id": parcel, "location_id": here}
    auth = {"Authorization": f"Bearer {rd.token}"}
    with w.deferred_replans():
        r = rd.client.post("/v1/commands/pick", headers=auth, json=body)
        assert (r.status_code, r.json()["status"]) == (202, "pending_replan"), r.text
        assert rd.get("/v1/sync/steps", step_id=[step]).json() == {"written": []}
    for rid in r.json()["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    r = rd.client.post("/v1/commands/pick", headers=auth, json=body)
    assert r.status_code == 200, r.text
    assert rd.get("/v1/sync/steps", step_id=[step]).json() == {"written": [step]}
