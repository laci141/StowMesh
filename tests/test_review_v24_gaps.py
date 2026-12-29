"""Review v24: server fixes since review v23 that no other test holds (each of them was switched off and the tests passed)."""
import uuid

import pytest

from stowmesh import counting, outbox
from stowmesh.admin import _set_warehouses
from stowmesh.core import insert
from stowmesh.domain import Ctx, run

from tests.test_late_moves import _now
from tests.test_putaway import _client
from tests.test_review_v23 import _refused, _words, page  # noqa: F401
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import two  # noqa: F401

S = "stowmesh"


@pytest.mark.parametrize("worked_here", [True, False])
def test_a_late_count_after_a_refused_step_of_a_person_moved_elsewhere(world, monkeypatch, worked_here):
    """The person carried three of ten pieces away, was moved to another warehouse while the scanner was offline and the step
    is refused. The count scanned before the refusal and sent after it sees seven: counted again, not a difference. A step of
    a person who never worked in this warehouse says nothing of the place."""
    w = world
    w.set("count_check", "0")
    a, b = _loc(w, f"MU-A{worked_here:d}"), _loc(w, f"MU-B{worked_here:d}")
    st = w.received_stock("Y200", 10, to=a)["to_stock_id"]
    client, h = _client(w)
    if not worked_here:
        with w.db.begin() as c:
            other = insert(c, "warehouse", dict(code=f"MU{worked_here:d}", name="Other"))
            insert(c, "user_warehouse", dict(user_id=w.worker, warehouse_id=other), returning=False)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": st, "to_location_id": b, "qty": 3}
    cid = w.do("create_count", w.boss_ctx, warehouse_id=w.wh, location_ids=[a])["count_id"]
    scanned = _now(w)
    try:
        if worked_here:
            with w.db.begin() as c:
                other = insert(c, "warehouse", dict(code=f"MU{worked_here:d}", name="Other"))
                _set_warehouses(c, w.worker, [other])
        r = client.post("/v1/commands/putaway", headers=h, json=body)
        assert r.status_code == 403, r.text
        boss = w.boss_ctx
        with w.db.begin() as c:
            device = insert(c, "device", dict(code=f"MU-{worked_here:d}", kind="scanner"))
        monkeypatch.setattr(counting, "LATE_S", 0)
        run(w.db, Ctx(user_id=boss.user_id, device_id=device, client_step_id=uuid.uuid4(), client_time=scanned),
            "count_scan", count_id=cid, location_id=a, item_id=w.y, qty=7)
        with w.db.connect() as c:
            again = c.scalar(f"SELECT needs_recount FROM {S}.count_entry e JOIN {S}.count_location l "
                             "ON l.id = e.count_location_id WHERE l.count_id = %(c)s", {"c": cid})
        assert bool(again) is worked_here
    finally:
        with w.db.begin() as c:                                  # the world is shared by the tests of the module
            c.execute(f"DELETE FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": w.worker})


def test_the_adapter_of_one_erp_says_nothing_of_another(world):
    """Two systems, two adapters: the one that runs must not hide the other one that stopped."""
    w = world
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
        other = insert(c, "erp_system", dict(code="ERPV24", adapter="test", owner_id=owner))
    outbox.adapter_seen(w.db, other)
    with w.db.connect() as c:
        seen = {r.id: r.adapter_seen_at for r in c.all(f"SELECT id, adapter_seen_at FROM {S}.erp_system")}
    assert seen[other] is not None and seen[w.erp] is None


def test_the_places_of_an_issue_of_many_lines_are_marked_in_the_counts(page):  # noqa: F811
    """An issue without a document waits for the office: the count differences of its places may not be true. The page of the
    counts warns of each of them, the places are named in the lines only."""
    from stowmesh.web import refused
    w = page
    _refused(w, "issue_stock", warehouse_id=w.wh, reason="NONE",
             issue_lines=[{"location_id": w.a1, "item_id": w.x, "qty": "7"}, {"location_id": w.a2, "item_id": w.y, "qty": "3"}])
    with w.db.connect() as c:
        places = refused.places_of(c, None, w.wh)
    assert {w.a1, w.a2} <= set(places)
