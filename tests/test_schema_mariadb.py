"""MariaDB schéma (design/schema.mariadb.sql) sa správa ako PostgreSQL tam, kde MariaDB nemá rovnaký prostriedok:
čiastočné unikátne indexy (generované neviditeľné stĺpce), UNIQUE NULLS NOT DISTINCT, JSON objekt, REGEXP s
rozlišovaním veľkých písmen aj v databáze s predvoleným porovnávaním bez rozlíšenia (hosting), nemennosť triggermi
a CHECK na stĺpci AUTO_INCREMENT (trigger)."""
import uuid

import pytest

from stowmesh.db import MY, DatabaseError, IntegrityError
from stowmesh.ddl import install, require_mariadb
from tests.dbs import SERVERS

DB = "sm_my_schema"


@pytest.fixture(scope="module")
def db():
    # hosting zakladá databázy s utf8mb4_general_ci — schéma si porovnávanie textov určí sama (utf8mb4_bin)
    with SERVERS[MY].connect(autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {DB}")
        c.execute(f"CREATE DATABASE {DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    d = SERVERS[MY].with_db(DB)
    install(d)
    with d.begin() as c:
        c.execute("INSERT INTO stowmesh.warehouse (code, name) VALUES ('W1', 'Sklad')")
        c.execute("INSERT INTO stowmesh.owner (code, name) VALUES ('O1', 'Vlastník')")
        c.execute("INSERT INTO stowmesh.zone (warehouse_id, code, name) VALUES (1, 'Z', 'Zóna')")
        c.execute("INSERT INTO stowmesh.item (owner_id, sku, name) VALUES (1, 'A1', 'Artikel')")
        c.execute("INSERT INTO stowmesh.location (warehouse_id, zone_id, code, kind) VALUES (1, 1, 'L1', 'storage')")
        c.execute("INSERT INTO stowmesh.lot (item_id) VALUES (1)")
        c.execute("INSERT INTO stowmesh.app_user (login, display_name) VALUES ('jana', 'Jana')")
        c.execute("INSERT INTO stowmesh.device (code, kind) VALUES ('D1', 'scanner')")
    yield d
    d.close()
    with SERVERS[MY].connect(autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {DB}")


def run(db, sql, params=None):
    with db.begin() as c:
        c.execute(sql, params)


def test_regexp_check_is_case_sensitive_in_ci_database(db):
    with pytest.raises(IntegrityError, match="warehouse_ck1"):
        run(db, "INSERT INTO stowmesh.warehouse (code, name) VALUES ('w2', 'x')")


def test_unique_text_is_case_sensitive_like_postgresql(db):
    run(db, "INSERT INTO stowmesh.app_user (login, display_name) VALUES ('Jana', 'Iná Jana')")


@pytest.mark.parametrize("value", ["[1]", "{", "5"])
def test_json_column_must_be_object(db, value):
    """Neplatný JSON aj JSON, ktorý nie je objekt, = porušené obmedzenie (ako ISJSON na SQL Serveri), nie chyba funkcie."""
    with pytest.raises(IntegrityError, match="space_inner_params_json"):
        run(db, "INSERT INTO stowmesh.space (warehouse_id, code, name, level_name, inner_params) "
                "VALUES (1, 'SJ', 'n', 'l', %(v)s)", {"v": value})


def test_space_cannot_be_its_own_parent(db):
    run(db, "INSERT INTO stowmesh.space (warehouse_id, code, name, level_name) VALUES (1, 'S1', 'n', 'l')")
    with pytest.raises(IntegrityError, match="space_ck2"):
        run(db, "UPDATE stowmesh.space SET parent_id = id WHERE code = 'S1'")


def test_open_session_unique_per_device_only_while_open(db):
    """work_session_open: PG čiastočný index WHERE ended_at IS NULL."""
    ins = "INSERT INTO stowmesh.work_session (user_id, device_id, ended_at) VALUES (1, 1, %(e)s)"
    run(db, ins, {"e": None})
    run(db, ins, {"e": "2099-01-01 10:00:00"})   # ended_at >= started_at (now) — pevný dátum v minulosti test časom zhodí
    run(db, ins, {"e": "2099-01-01 11:00:00"})
    with pytest.raises(IntegrityError) as e:
        run(db, ins, {"e": None})
    assert "work_session_open" in str(e.value)


def test_stock_place_key_treats_null_as_equal(db):
    """stock_place_key: PG UNIQUE NULLS NOT DISTINCT — druhý riadok s rovnakým miestom bez blokovania nevznikne."""
    ins = "INSERT INTO stowmesh.stock (warehouse_id, item_id, lot_id, location_id, qty) VALUES (1, 1, 1, 1, 5)"
    run(db, ins)
    with pytest.raises(IntegrityError) as e:
        run(db, ins)
    assert "stock_place_key" in str(e.value)


def test_helper_columns_are_invisible(db):
    with db.connect() as c:
        row = c.one("SELECT * FROM stowmesh.stock")
        sess = c.all("SELECT * FROM stowmesh.work_session")
    assert not any(k.startswith("place_") for k in row)
    assert all("open_device_id" not in r for r in sess)


@pytest.mark.parametrize("sql", ["UPDATE stowmesh.{t} SET {c} = {c}", "DELETE FROM stowmesh.{t}"])
@pytest.mark.parametrize("table,col", [("stock_movement", "qty"), ("status_history", "reason")])
def test_movements_and_history_are_immutable(db, sql, table, col):
    with db.begin() as c:
        c.execute("INSERT INTO stowmesh.status_history (entity, entity_id, to_status) VALUES ('wave', 1, 'open')")
        c.execute("INSERT INTO stowmesh.stock_movement (warehouse_id, kind, item_id, lot_id, stock_to_id, qty, "
                  "to_location_id, migration_id, user_id, client_step_id) "
                  "VALUES (1, 'opening', 1, 1, 1, 5, 1, 1, 1, %(u)s)", {"u": uuid.uuid4()})
    with pytest.raises(DatabaseError, match="nemenná"):
        run(db, sql.format(t=table, c=col))


@pytest.mark.parametrize("version", ["10.6.18-MariaDB", "8.0.36", "8.4.0-MySQL Community"])
def test_old_mariadb_or_mysql_is_refused(version):
    class Fake:
        def scalar(self, sql):
            return version
    with pytest.raises(RuntimeError, match="10.11"):
        require_mariadb(Fake())


def test_views_answer(db):
    with db.connect() as c:
        assert c.one("SELECT on_hand, available FROM stowmesh.item_stock WHERE item_id = 1") == {
            "on_hand": 5, "available": 5}
        assert c.scalar("SELECT effective_code FROM stowmesh.location_effective WHERE id = 1") == "L1"
        assert c.scalar("SELECT COUNT(*) FROM stowmesh.location_last_count") == 1
