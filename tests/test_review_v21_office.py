"""Review v21, the office: a conversion taken back (A4), messages the ERP does not process (A11), work given to people of the
warehouse, refused steps shown at the batch of differences (B2), a step of an older server (fifo_date), the check of the
schema with the rights of the application."""
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh import alerts, ddl, outbox, schema_state
from stowmesh.api.auth import issue_token, register_device
from stowmesh.core import DomainError, S, insert
from stowmesh.db import MS
from stowmesh.domain import COMMANDS, fingerprint, step_fingerprints
from tests.dbs import fresh_db
from tests.test_late_refused import _count
from tests.test_putaway import _client
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import _web, get, limited, two  # noqa: F401


def _office(w):
    web = _web(w)
    ac = web.client()
    assert web.login(ac, "web_kancel", "246810").status_code == 303
    return ac


# ------------------------------------------------------------------ a conversion taken back

@pytest.fixture(scope="module")
def conv(world):
    with world.db.begin() as c:
        insert(c, "user_role", dict(user_id=world.boss, role="admin"), returning=False)
    world.mig = 7000
    return world


def _open(w, loc, item, qty):
    w.mig += 1
    return w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig)["stock_id"]


def _undo(w, loc, item, mig=None):
    return w.do("undo_opening", ctx=w.boss_ctx, location_id=loc, item_id=item, migration_id=mig or w.mig)


def test_a_conversion_moved_on_is_not_taken_back(conv):
    """10 written, 4 moved on: taking back the 6 and writing 10 again would leave 14."""
    w = conv
    a, b = _loc(w, "UO-01"), _loc(w, "UO-02")
    st = _open(w, a, w.y, 10)
    moved = w.do("putaway", stock_id=st, to_location_id=b, qty=4)["to_stock_id"]
    with pytest.raises(DomainError) as e:
        _undo(w, a, w.y)
    assert e.value.code == "bad_state" and "UO-02" in str(e.value)
    assert (w.stock(a, w.y)[0], w.stock(b, w.y)[0]) == (6, 4)
    w.do("putaway", stock_id=moved, to_location_id=a, qty=4)                    # back: it can be taken
    assert Decimal(_undo(w, a, w.y)["qty"]) == 10 and w.stock(a, w.y)[0] == 0
    with pytest.raises(DomainError) as e:
        _undo(w, a, w.y)
    assert e.value.code == "not_found"


def test_only_what_the_conversion_wrote_on_the_place_is_taken(conv):
    """Goods of the same conversion brought from another place stay."""
    w = conv
    a, b = _loc(w, "UO-03"), _loc(w, "UO-04")
    _open(w, a, w.y, 5)
    st = w.do("opening", ctx=w.boss_ctx, location_id=b, item_id=w.y, qty=7, migration_id=w.mig)["stock_id"]
    w.do("putaway", stock_id=st, to_location_id=a, qty=7)
    assert Decimal(_undo(w, a, w.y)["qty"]) == 5 and w.stock(a, w.y)[0] == 7


def test_a_conversion_counted_meanwhile_is_not_taken_back(conv):
    w = conv
    a = _loc(w, "UO-05")
    _open(w, a, w.y, 10)
    _count(w, a, w.y, 8)
    with pytest.raises(DomainError) as e:
        _undo(w, a, w.y)
    assert e.value.code == "bad_state" and w.stock(a, w.y)[0] == 8


def test_an_opening_written_by_an_older_server_is_known():
    kw = dict(location_id=1, item_id=2, qty=Decimal(5), migration_id=3, tag_code=None, best_before=None)
    today, older = step_fingerprints("opening", COMMANDS["opening"], {**kw, "fifo_date": None})
    assert fingerprint("opening", kw) in {today, *older}
    today, older = step_fingerprints("opening", COMMANDS["opening"], {**kw, "fifo_date": date(2020, 1, 1)})
    assert fingerprint("opening", kw) not in {today, *older}


# ------------------------------------------------------------------ messages the ERP does not process

def test_messages_put_off_for_more_than_a_day_are_told(world):
    w = world
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="PO-1", erp_doc_no="PO-1",
             lines=[("1", "Y200", 5)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.a1)
    w.do("close_receipt_part", order_id=o["order_id"])
    now = datetime.now(timezone.utc)

    def told(hours):
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.outbox_message SET next_attempt_at = {outbox.NOW[c.dialect]}")
        assert outbox.defer(w.db, w.erp, outbox.fetch(w.db, w.erp)["messages"], 3600)["deferred"]
        with w.db.begin() as c:
            t = outbox.LATER[c.dialect]
            c.execute(f"UPDATE {S}.outbox_message SET created_at = {t}, put_off_at = {t}", {"sec": -hours * 3600})
        with w.db.connect() as c:
            keys = [k.split(":")[0] for kind, k, _ in alerts.due(c, w.wh, now) if kind == "erp"]
            assert alerts.erp_waiting(c, now, 2) == []             # the adapter itself runs
        return keys
    assert told(14) == []                                          # a night
    assert told(30) == ["erp_put_off"]
    with w.db.connect() as c:                                      # once a day
        key = f"erp_put_off:{w.erp}:{now:%Y-%m-%d}"
        assert [k for _, k, _ in alerts.due(c, w.wh, now, known={key}) if k.startswith("erp_put_off")] == []
    ac = _office(w)
    page = ac.get("/web/picking").text
    assert f'id="erp-put-off-{w.erp}"' in page and f'id="erp-stopped-{w.erp}"' not in page


# ------------------------------------------------------------------ the people of a warehouse

def test_work_goes_to_the_people_of_its_warehouse(limited):
    w = limited
    with w.db.connect() as c:
        cecil = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = 'cecil'")
    scope = dict(user_id=cecil, warehouse_id=w.wh)
    r = w.api.cmd("set_work_scope", w.anna, zone_codes=["A"], **scope)
    assert (r.status_code, r.json()["error"]) == (409, "forbidden") or r.status_code == 403, r.text
    assert w.api.cmd("set_work_scope", w.anna, zone_codes=[], **scope).status_code == 200    # an old one is taken away
    w.received_stock("X100", 5, to=w.a1)
    order = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="WP-1", erp_doc_no="WP-1",
                 lines=[["1", "X100", "1"]])["order_id"]
    w.do("allocate", ctx=w.boss_ctx, order_id=order)
    wave = w.do("create_wave", ctx=w.boss_ctx, warehouse_id=w.wh, order_ids=[order], release=True)["wave_id"]
    with w.db.connect() as c:
        run = c.scalar(f"SELECT MIN(id) FROM {S}.pick_run WHERE wave_id = %(w)s", {"w": wave})
    assert w.api.cmd("assign_run", w.anna, run_id=run, user_id=cecil).status_code in (403, 409)
    assert w.api.cmd("assign_run", w.anna, run_id=run, user_id=w.only_a).status_code == 200
    assert get(w, w.boris, "/v1/work/pick", order_id=order).status_code == 404
    assert get(w, w.anna, "/v1/work/pick", order_id=order).status_code == 200


def test_next_work_ignores_a_scope_left_in_another_warehouse(limited):
    from stowmesh.waves import _my_warehouse
    w = limited
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = 'BZ'", {"w": w.wh2})
        insert(c, "work_scope", dict(user_id=w.only_a, warehouse_id=w.wh2, zone_id=zone))
        try:
            assert _my_warehouse(c, w.only_a) == w.wh
        finally:
            c.execute(f"DELETE FROM {S}.work_scope WHERE user_id = %(u)s AND warehouse_id = %(w)s", {"u": w.only_a, "w": w.wh2})


def test_a_scanner_of_another_warehouse_is_not_disconnected(limited):
    w = limited
    web = _web(w)
    ac = web.client()
    assert web.login(ac, "adam", "141421").status_code == 303

    def act(action, code):
        page = ac.get("/web/devices").text
        step = re.search(r'name="step" value="([0-9a-f-]{36})"', page)
        return ac.post("/web/devices", data={"csrf": ac.cookies.get("sm_csrf"), "action": action, "code": code,
                                             "server": "https://wms.example.invalid", "newest": "0",
                                             "step": step.group(1) if step else str(uuid.uuid4())})
    for action in ("revoke", "reconnect"):
        assert act(action, "RF-02").status_code == 400                          # Boris of B works on it
    assert get(w, w.boris, "/v1/auth/me").status_code == 200
    register_device(w.db, "RF-NEW", "scanner")
    issue_token(w.db, "RF-NEW")
    assert act("revoke", "RF-NEW").status_code == 303                           # nobody worked on it yet


# ------------------------------------------------------------------ refused steps at the batch of differences

def test_the_batch_of_differences_names_places_with_a_refused_step(world):
    w = world
    a, b, d = _loc(w, "BR-01"), _loc(w, "BR-02"), _loc(w, "BR-03")
    st = w.received_stock("Y200", 6, to=a)["to_stock_id"]
    w.received_stock("Y200", 6, to=d)
    _count(w, a, w.y, 5)
    _count(w, d, w.y, 5)
    batch = w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)["batch_id"]
    ac = _office(w)
    page = ac.get(f"/web/differences?warehouse={w.wh}").text
    assert "čaká tu odmietnutý krok" not in page and f'id="batch-{batch}"' in page
    client, h = _client(w)
    late = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    r = client.post("/v1/commands/putaway", headers=h, json={"step_id": str(uuid.uuid4()), "client_time": late,
                                                             "stock_id": st, "to_location_id": b, "qty": 99})
    assert r.status_code == 409
    page = ac.get(f"/web/differences?warehouse={w.wh}").text
    assert page.count("čaká tu odmietnutý krok") == 1                           # the line of BR-01, not of BR-03
    draft = page[page.index(f'id="batch-{batch}"'):page.index('id="free"')]
    assert "BR-03" in draft and "BR-01" not in draft                            # A1: it left the batch, the place is checked
    _count(w, a, w.y, 5)                                                        # counted again; the step still waits
    w.do("cancel_difference_batch", ctx=w.boss_ctx, batch_id=batch, reason="x")
    w.do("create_difference_batch", ctx=w.boss_ctx, warehouse_id=w.wh)
    page = ac.get(f"/web/differences?warehouse={w.wh}").text
    notice = re.search(r"čakajú kroky čítačiek, ktoré server odmietol: ([^.]*)\.", page)
    assert notice and notice.group(1) == "BR-01"


# ------------------------------------------------------------------ the rights of the application

def test_the_application_reads_the_constraints_on_sql_server():
    db = fresh_db(MS, "sm_view_def")
    try:
        ddl.install(db)
        with db.begin() as c:
            c.execute("CREATE USER sm_app_probe WITHOUT LOGIN")
            c.execute("ALTER ROLE stowmesh_app ADD MEMBER sm_app_probe")

        def seen():
            with db.connect() as c:
                c.execute("EXECUTE AS USER = 'sm_app_probe'")
                try:
                    return [r.d for r in c.all(schema_state.CHECKS[MS])]
                finally:
                    c.execute("REVERT")
        assert seen() and all(seen())
        with db.begin() as c:
            c.execute("REVOKE VIEW DEFINITION ON SCHEMA::stowmesh FROM stowmesh_app")       # a database from before
        assert not any(seen())
        assert ddl.upgrade_web(db) == ["stowmesh_app: VIEW DEFINITION"]
        assert all(seen()) and ddl.upgrade_web(db) == []
    finally:
        db.close()
