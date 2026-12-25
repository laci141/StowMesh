"""The server is updated or its database restarts while people work (review v20 A5, A6, A11, A27, B4)."""
import inspect
import json
import uuid
from pathlib import Path

import pymssql
import pymysql
import pytest
from fastapi.testclient import TestClient

from stowmesh import ddl, domain, schema_state
from stowmesh.api import create_app
from stowmesh.api.app import require_schema
from stowmesh.core import DomainError, emit
from stowmesh.db import MS, MY, PG, Conn, Database, DatabaseError, Overloaded, Unavailable
from stowmesh.domain import COMMANDS, S, _insert, fingerprint, step_fingerprints
from tests.dbs import fresh_db

# written by the code of 13a3bd8 for the arguments below
OLD_RECEIVE = "23db515b408be9d844769566935bdd09b4bc41c46361515eaf45241206a9ea71"
OLD = dict(inbound_line_id=7, qty="2", location_id=3, fifo_date=None, best_before=None, tag_code=None, condition="sellable")


def test_a_step_of_an_older_server_is_recognized():
    now, older = step_fingerprints("receive", COMMANDS["receive"], {**OLD, "adopt": False})
    assert OLD_RECEIVE in older and now not in older
    assert fingerprint("receive", {**OLD, "adopt": False}) in older          # a131abb: the same with adopt


def test_a_default_argument_does_not_change_the_step_but_a_value_does():
    fn = COMMANDS["receive"]
    short = {k: OLD[k] for k in ("inbound_line_id", "qty", "location_id")}
    assert step_fingerprints("receive", fn, short)[0] == step_fingerprints("receive", fn, {**OLD, "adopt": False})[0]
    now, older = step_fingerprints("receive", fn, {**OLD, "adopt": True})
    assert OLD_RECEIVE not in {now, *older}
    now, older = step_fingerprints("receive", fn, {**OLD, "qty": "3", "adopt": False})
    assert OLD_RECEIVE not in {now, *older}


@pytest.mark.parametrize("rev", ["13a3bd8", "a131abb"])
def test_a_step_of_every_command_of_an_older_server_is_recognized(rev):
    """Parameters of the commands of that version (tests/old_schema/command_params.json): one added since must be in
    ADDED_PARAMS, otherwise a step whose answer was lost during the update is refused as step_conflict."""
    old = json.loads((Path(__file__).parent / "old_schema" / "command_params.json").read_text(encoding="utf-8"))[rev]
    unknown = []
    for command, names in old.items():
        fn = COMMANDS[command]
        kw = {p.name: 1 if p.default is inspect.Parameter.empty else p.default
              for p in list(inspect.signature(fn).parameters.values())[2:]}
        now, older = step_fingerprints(command, fn, kw)
        if fingerprint(command, {k: kw[k] for k in names}) not in {now, *older}:
            unknown.append(command)
    assert len(old) > 100 and unknown == []


def test_a_step_written_before_the_update_is_not_written_again(world):
    w = world
    step, st = uuid.uuid4(), w.received_stock("Y200", 5)["stock_id"]
    args = {p.name: p.default for p in list(inspect.signature(COMMANDS["putaway"]).parameters.values())[2:]}    # as the API
    args |= dict(stock_id=st, to_location_id=w.a1, qty=2)
    w.step("putaway", step, **args)
    old = fingerprint("putaway", {k: v for k, v in args.items() if k != "adopt"})
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.client_command SET fingerprint = %(f)s WHERE client_step_id = %(s)s", {"f": old, "s": step})
    before = w.stock(w.a1, w.y)
    assert w.step("putaway", step, **args)["replayed"] is True
    with pytest.raises(DomainError) as e:
        w.step("putaway", step, **{**args, "qty": 3})
    assert e.value.code == "step_conflict" and w.stock(w.a1, w.y) == before


def test_a_deadlock_that_does_not_end_is_no_refusal(world, monkeypatch):
    """Nothing was decided: 503, the scanner keeps the step and sends it again."""
    class PgDeadlock(Exception):
        pgcode = "40P01"

    error = {PG: PgDeadlock(), MS: pymssql.OperationalError(1205, b"deadlocked"),
             MY: pymysql.err.OperationalError(1213, "Deadlock found")}[world.dialect]
    tries = []

    def stuck(c, ctx, **kw):
        tries.append(1)
        raise DatabaseError(error)
    monkeypatch.setitem(COMMANDS, "print_tags", stuck)
    monkeypatch.setattr(domain, "_pause", lambda attempt: None)
    with pytest.raises(Overloaded):
        world.do("print_tags", warehouse_id=world.wh, count=1)
    assert len(tries) == domain.MAX_TRIES


def test_no_database_is_503_and_the_same_step_goes_later(world):
    gone = Database(world.dialect, **{**world.db.params, "host": "127.0.0.1", "port": 1}, pool_size=2)
    with pytest.raises(Unavailable):
        with gone.connect():
            pass
    http = TestClient(create_app(gone), raise_server_exceptions=False)
    r = http.get("/v1/health")
    assert (r.status_code, r.json()["error"], r.headers["retry-after"]) == (503, "unavailable", "1")
    require_schema(gone)                                    # the start does not fail, health says it


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_an_older_database_stops_the_start_and_one_command_upgrades_it(dialect):
    db = fresh_db(dialect, "sm_test_update")
    try:
        ddl.install(db)
        assert schema_state.missing(db) == [] and schema_state.upgrade_all(db) == []
        with db.begin() as c:
            c.execute(f"ALTER TABLE {S}.tag_print DROP COLUMN batch_id")
            c.execute(f"DROP TABLE {S}.putaway_full")
            c.execute(f"ALTER TABLE {S}.setting DROP CONSTRAINT setting_ck1")
            c.execute(f"ALTER TABLE {S}.setting ADD CONSTRAINT setting_ck1 CHECK (name IN ('live', 'label_sheet'))")
            c.execute(f"DELETE FROM {S}.status_transition WHERE entity = 'parcel' AND from_status = 'cancelled'")
        lacks = schema_state.missing(db)
        assert {"tag_print.batch_id", "putaway_full", "setting_ck1: profile", "parcel: cancelled -> open"} <= set(lacks)
        with pytest.raises(RuntimeError, match="stowmesh.api upgrade"):
            require_schema(db)
        http = TestClient(create_app(db), raise_server_exceptions=False)
        assert (http.get("/v1/health").status_code, http.get("/v1/health").json()["status"]) == (503, "upgrade_needed")
        assert schema_state.upgrade_all(db)
        assert schema_state.missing(db) == [] and schema_state.upgrade_all(db) == []
        assert http.get("/v1/health").json()["status"] == "ok"
    finally:
        db.close()


def test_an_upgrade_interrupted_anywhere_is_finished(monkeypatch):
    """MariaDB commits every ALTER at once: the connection drops before each of the changes in turn."""
    db = fresh_db(MY, "sm_test_update")
    real = Conn.execute
    try:
        ddl.install(db)
        with db.begin() as c:
            for col in ("max_qty", "max_volume_l", "max_weight_kg"):
                c.execute(f"ALTER TABLE {S}.location DROP CONSTRAINT location_{col}_check")
                c.execute(f"ALTER TABLE {S}.location DROP COLUMN {col}")
            c.execute(f"ALTER TABLE {S}.count_entry DROP CONSTRAINT count_entry_ck2")
            c.execute(f"ALTER TABLE {S}.count_entry DROP CONSTRAINT count_entry_ck3")
            c.execute(f"DROP INDEX tag_return_tag ON {S}.tag_return")
            c.execute(f"ALTER TABLE {S}.setting DROP CONSTRAINT setting_ck1")
            c.execute(f"ALTER TABLE {S}.setting ADD CONSTRAINT setting_ck1 CHECK (name IN ('live', 'label_sheet'))")
        rounds = 0
        while True:
            left = [1]

            def dropped(self, sql, params=None):
                if sql.startswith(("ALTER", "CREATE")):
                    if not left:
                        raise ConnectionError("the connection dropped")
                    left.pop()
                return real(self, sql, params)

            monkeypatch.setattr(Conn, "execute", dropped)
            try:
                schema_state.upgrade_all(db)
                break
            except ConnectionError:
                rounds += 1
                assert rounds < 40
        monkeypatch.setattr(Conn, "execute", real)
        assert rounds > 5 and schema_state.missing(db) == [] and schema_state.complete(db) == []
    finally:
        monkeypatch.setattr(Conn, "execute", real)
        db.close()


def test_message_keys_do_not_come_back_after_a_restore(world):
    """B4: the same id written again (the backup was older) is another message for the adapter."""
    keys = []
    for _ in range(2):
        with world.db.begin() as c:
            erp = _insert(c, "erp_system", dict(
                code=f"RST{uuid.uuid4().hex[:6]}", adapter="test",
                owner_id=c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": world.erp})))
            emit(c, erp, "pick.confirmed", "outbound_order", 1, {})
            m = c.one(f"SELECT id, idempotency_key FROM {S}.outbox_message WHERE erp_system_id = %(e)s", {"e": erp})
            assert m.idempotency_key != str(m.id)
            keys.append(m.idempotency_key)
    assert len(set(keys)) == 2
