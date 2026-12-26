"""Review v22, the server and the office: a step that says its item (A5), the messages put off (A14), indexes (A16, A18), a tag
bound to a wrong item by the opening balance (A23)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts, ddl, outbox, schema_state
from stowmesh.core import S, insert
from stowmesh.db import MS, MY, PG
from stowmesh.invariants import check
from tests.dbs import fresh_db
from tests.test_putaway import _client
from tests.test_review_v4e import _loc


# ------------------------------------------------------------------ A5

def _send(client, h, name, **args):
    body = {"step_id": str(uuid.uuid4()), "client_time": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(), **args}
    return body, client.post(f"/v1/commands/{name}", headers=h, json=body)


def test_a_step_does_not_move_other_goods_than_it_was_done_with(world):
    """The stock row had item X when it was scanned; after a restore its number belongs to Y."""
    w = world
    a, b = _loc(w, "I22-A"), _loc(w, "I22-B")
    st = w.received_stock("Y200", 5, to=a)["to_stock_id"]
    client, h = _client(w)
    assert client.get("/v1/auth/me", headers=h).json()["step_item"] is True
    body, r = _send(client, h, "putaway", stock_id=st, to_location_id=b, qty=2, step_item_id=w.x)
    assert (r.status_code, r.json()["error"]) == (409, "wrong_item"), r.text
    assert w.stock(b, w.y)[0] == 0
    with w.db.connect() as c:                               # the office sees what the person carried
        assert f'"item_id": {w.x}' in c.scalar(f"SELECT args FROM {S}.refused_step WHERE client_step_id = %(s)s",
                                               {"s": uuid.UUID(body["step_id"])})
    body, r = _send(client, h, "putaway", stock_id=st, to_location_id=b, qty=2, step_item_id=w.y)
    assert r.status_code == 200 and w.stock(b, w.y)[0] == 2, r.text
    # the item is no part of the data: the same step from an app that does not say it, or says it only now
    r = client.post("/v1/commands/putaway", headers=h, json={k: v for k, v in body.items() if k != "step_item_id"})
    assert r.status_code == 200 and r.json()["replayed"] is True and w.stock(b, w.y)[0] == 2


def test_a_receipt_line_of_another_item(world):
    w = world
    line = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="I22", erp_doc_no="I22",
                lines=[("1", "Y200", 5)])["lines"][0]["line_id"]
    client, h = _client(w)
    before = w.stock(w.dock, w.y)[0]
    _, r = _send(client, h, "receive", inbound_line_id=line, qty=1, location_id=w.dock, step_item_id=w.x)
    assert (r.status_code, r.json()["error"]) == (409, "wrong_item") and w.stock(w.dock, w.y)[0] == before
    _, r = _send(client, h, "receive", inbound_line_id=line, qty=1, location_id=w.dock, step_item_id=w.y)
    assert r.status_code == 200 and w.stock(w.dock, w.y)[0] == before + 1, r.text
    # "take back" names only the stock row of the last receipt
    row = r.json()["stock_id"]
    _, r = _send(client, h, "correct_receipt", stock_id=row, qty=1, reason="scan_error", step_item_id=w.x)
    assert (r.status_code, r.json()["error"]) == (409, "wrong_item") and w.stock(w.dock, w.y)[0] == before + 1, r.text
    with w.db.connect() as c:
        assert c.scalar(f"SELECT qty_received FROM {S}.inbound_line WHERE id = %(i)s", {"i": line}) == 1
    _, r = _send(client, h, "correct_receipt", stock_id=row, qty=1, reason="scan_error", step_item_id=w.y)
    assert r.status_code == 200 and w.stock(w.dock, w.y)[0] == before, r.text


def test_a_tag_printed_again_is_neither_moved_nor_counted_as_other_goods(world):
    """The codes of printed tags come from a sequence, so a restored backup gives them out again too; a move and a count of a
    tag name the goods by nothing else. The tag has not moved since it was made: no later move tells the step is old."""
    w = world
    b, (tag, other) = _loc(w, "I22-T"), w.tags(2)
    for t in (tag, other):
        w.received_stock("Y200", 5, tag_code=t)

    def lies(code):
        with w.db.connect() as c:
            return c.scalar(f"SELECT parent_id FROM {S}.location WHERE code = %(c)s", {"c": code})
    client, h = _client(w)
    _, r = _send(client, h, "tag_move", tag_code=tag.lower(), to_location_id=b, step_item_id=w.x)
    assert (r.status_code, r.json().get("error")) == (409, "wrong_item") and lies(tag) == w.dock, r.text
    _, r = _send(client, h, "tag_move", tag_code=tag, to_location_id=b, step_item_id=w.y)
    assert r.status_code == 200 and r.json()["moved"] is True and lies(tag) == b, r.text
    _, r = _send(client, h, "tag_move", tag_code=other, to_location_id=b)                # an app that does not say it
    assert r.status_code == 200 and lies(other) == b, r.text

    count = {"count_id": w.do("create_count", warehouse_id=w.wh, location_ids=[b])["count_id"], "location_id": b, "tag_code": tag}
    _, r = _send(client, h, "count_scan", **count, qty=1, step_item_id=w.x)
    assert (r.status_code, r.json().get("error")) == (409, "wrong_item"), r.text
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.count_entry e JOIN {S}.count_location l ON l.id = e.count_location_id "
                            "WHERE l.count_id = %(c)s AND e.entries > 0", {"c": count["count_id"]})
    _, r = _send(client, h, "count_scan", **count, qty=5, step_item_id=w.y)
    assert r.status_code == 200 and float(r.json()["qty_counted"]) == 5, r.text


# ------------------------------------------------------------------ A14

def _message(w, no, hours):
    """A message written so many hours ago, never taken."""
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=no, erp_doc_no=no, lines=[("1", "Y200", 5)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked'")
    w.do("close_receipt_part", order_id=o["order_id"])
    with w.db.begin() as c:
        t = outbox.LATER[c.dialect]
        c.execute(f"UPDATE {S}.outbox_message SET created_at = {t}, next_attempt_at = {t} WHERE status <> 'acked'", {"sec": -hours * 3600})


def _told(w, later=0, **kw):
    with w.db.connect() as c:
        return [k.split(":")[0] for kind, k, _ in alerts.due(c, w.wh, datetime.now(timezone.utc) + timedelta(hours=later), **kw)
                if kind == "erp"]


def test_only_a_message_put_off_for_a_day_is_not_processed_by_the_erp(world):
    w = world
    _message(w, "P22-1", 60)
    assert _told(w) == ["erp_wait"]
    taken = outbox.fetch(w.db, w.erp)["messages"]
    assert taken and _told(w) == []                                 # the adapter runs again, nothing was put off yet
    outbox.defer(w.db, w.erp, taken, 30 * 3600)
    assert _told(w) == [] and _told(w, later=25) == ["erp_put_off"]
    _message(w, "P22-2", 30)
    assert _told(w, erp_hours=48) == []                             # nobody took it: not "the ERP has it"


# ------------------------------------------------------------------ A16, A18

@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_a_missing_index_stops_the_start_and_the_upgrade_adds_it(dialect):
    db = fresh_db(dialect, "sm_test_v22_index")
    where = "" if dialect == MY else " WHERE parent_id IS NOT NULL"
    try:
        ddl.install(db)
        with db.begin() as c:                                       # as the version before
            c.execute(f"CREATE INDEX count_location_parent ON {S}.count_location (parent_id){where}")
            for name, table in (("count_location_tags", "count_location"), ("refused_step_step", "refused_step")):
                c.execute(f"DROP INDEX {S}.{name}" if dialect == PG else f"DROP INDEX {name} ON {S}.{table}")
            c.execute(f"ALTER TABLE {S}.refused_step DROP COLUMN step_lines")
        assert {"count_location_tags", "refused_step_step", "refused_step.step_lines"} <= set(schema_state.missing(db))
        assert schema_state.upgrade_all(db)
        with db.connect() as c:
            assert "count_location_parent" not in c.column(schema_state.INDEXES[dialect])
        assert schema_state.missing(db) == [] and schema_state.upgrade_all(db) == []
    finally:
        db.close()


# ------------------------------------------------------------------ A23

def test_a_tag_written_with_a_wrong_item_takes_the_right_one(world):
    w = world
    with w.db.begin() as c:
        p = {"u": w.boss_ctx.user_id, "r": "admin"}
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role = %(r)s", p):
            insert(c, "user_role", dict(user_id=p["u"], role="admin"), returning=False)
    a, tag = _loc(w, "T22-A"), w.tags()[0]

    def opening(item, qty):
        return w.do("opening", ctx=w.boss_ctx, location_id=a, item_id=item, qty=qty, migration_id=2201, tag_code=tag)["location_id"]
    wrong = opening(w.y, 5)
    with pytest.raises(Exception) as e:
        opening(w.x, 5)
    assert e.value.code == "wrong_item"                             # goods still lie in it
    w.do("undo_opening", ctx=w.boss_ctx, location_id=wrong, item_id=w.y, migration_id=2201)
    right = opening(w.x, 5)
    assert w.stock(right, w.x)[0] == 5 and w.stock(wrong, w.y)[0] == 0
    w.do("undo_opening", ctx=w.boss_ctx, location_id=right, item_id=w.x, migration_id=2201)
    assert opening(w.x, 7) == right                                 # the same item: the same tag
    with w.db.connect() as c:
        assert not {k: v for k, v in check(c).items() if v}
