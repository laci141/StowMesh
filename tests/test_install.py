"""Installation: SQL Server without READ_COMMITTED_SNAPSHOT is rejected (without it reads block writes)."""
import pytest

from stowmesh.db import MS, MY, PG, Database, DatabaseError
from stowmesh.ddl import install, upgrade_roles
from tests.dbs import SERVERS, fresh_db


def test_mssql_requires_rcsi():
    db = fresh_db(MS, db="sm_no_rcsi")
    with SERVERS[MS].connect(autocommit=True) as c:
        c.execute("ALTER DATABASE sm_no_rcsi SET READ_COMMITTED_SNAPSHOT OFF WITH ROLLBACK IMMEDIATE")
    with pytest.raises(RuntimeError, match="READ_COMMITTED_SNAPSHOT"):
        install(db)
    db.close()


def test_pg_owner_without_createrole_installs_without_roles():
    """Hosting: DB owner without CREATEROLE — installation with roles fails, roles=False passes and triggers remain."""
    with SERVERS[PG].connect(autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS sm_hosted WITH (FORCE)")
        c.execute("DROP ROLE IF EXISTS sm_hosted_owner")
        c.execute("CREATE ROLE sm_hosted_owner LOGIN PASSWORD 'hosted' NOCREATEROLE")
        c.execute("CREATE DATABASE sm_hosted OWNER sm_hosted_owner")
    db = Database(PG, **{**SERVERS[PG].params, "user": "sm_hosted_owner", "password": "hosted", "dbname": "sm_hosted"})
    try:
        with db.connect() as c:
            had_roles = c.scalar("SELECT COUNT(*) FROM pg_roles WHERE rolname IN ('stowmesh_app', 'stowmesh_read')")
        if had_roles < 2:
            with pytest.raises(DatabaseError):
                install(db)
        install(db, roles=False)
        with db.connect() as c:
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.status_transition") > 0
            assert c.scalar("SELECT COUNT(*) FROM pg_trigger WHERE tgname = 'stock_movement_immutable'") == 1
    finally:
        db.close()
        with SERVERS[PG].connect(autocommit=True) as c:
            c.execute("DROP DATABASE IF EXISTS sm_hosted WITH (FORCE)")
            c.execute("DROP ROLE IF EXISTS sm_hosted_owner")


def test_without_roles_is_postgresql_only():
    with pytest.raises(ValueError):
        install(SERVERS[MS], roles=False)


def test_mssql_requires_snapshot_isolation():
    db = fresh_db(MS, db="sm_no_snap")
    with SERVERS[MS].connect(autocommit=True) as c:
        c.execute("ALTER DATABASE sm_no_snap SET ALLOW_SNAPSHOT_ISOLATION OFF")
    with pytest.raises(RuntimeError, match="ALLOW_SNAPSHOT_ISOLATION"):
        install(db)
    db.close()


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_upgrade_roles_adds_missing_role_once(dialect):
    """Older database without the locations role (before Z80): upgrade_roles adds it, a second run changes nothing."""
    db = fresh_db(dialect, db="sm_roles_up")
    try:
        install(db)
        old = ("CHECK (role IN ('picker', 'receiver', 'counter', 'packer', 'supervisor', 'office', 'admin', "
               "'integration', 'lender'))")
        with db.begin() as c:
            c.execute("ALTER TABLE stowmesh.user_role DROP CONSTRAINT user_role_role_check")
            c.execute(f"ALTER TABLE stowmesh.user_role ADD CONSTRAINT user_role_role_check {old}")
            c.execute("INSERT INTO stowmesh.app_user (login, display_name) VALUES ('x', 'X')")
            uid = c.scalar("SELECT id FROM stowmesh.app_user WHERE login = 'x'")
        add = f"INSERT INTO stowmesh.user_role (user_id, role) VALUES ({uid}, %(r)s)"
        with pytest.raises(DatabaseError), db.begin() as c:
            c.execute(add, {"r": "locations"})
        assert upgrade_roles(db) == ["locations"]
        assert upgrade_roles(db) == []
        with db.begin() as c:
            c.execute(add, {"r": "locations"})
        with pytest.raises(DatabaseError), db.begin() as c:
            c.execute(add, {"r": "nobody"})
    finally:
        db.close()


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_upgrade_web_adds_email_and_sso_pass_once(dialect):
    """DB from before the web (no app_user.email, sso_pass, user_warehouse, notice_sent and its settings): upgrade_web adds
    them, a second run changes nothing."""
    from stowmesh.ddl import upgrade_web
    db = fresh_db(dialect, db="sm_web_up")
    try:
        install(db)
        with db.begin() as c:
            c.execute("DROP TABLE stowmesh.sso_pass")
            c.execute("DROP TABLE stowmesh.user_warehouse")
            c.execute("DROP TABLE stowmesh.notice_sent")
            c.execute("DROP TABLE stowmesh.refused_step")
            c.execute("DELETE FROM stowmesh.status_transition WHERE entity = 'inbound_order' AND from_status = 'closed'")
            c.execute("ALTER TABLE stowmesh.setting DROP CONSTRAINT setting_ck1")
            c.execute("ALTER TABLE stowmesh.setting ADD CONSTRAINT setting_ck1 CHECK (name IN ('live'))")
            c.execute("DROP INDEX app_user_email ON stowmesh.app_user" if dialect != PG
                      else "DROP INDEX stowmesh.app_user_email")
            c.execute("ALTER TABLE stowmesh.app_user DROP COLUMN email")
            c.execute("ALTER TABLE stowmesh.stock_movement DROP CONSTRAINT stock_movement_ck9")
            c.execute("ALTER TABLE stowmesh.stock_movement ADD CONSTRAINT stock_movement_ck9 CHECK (kind <> 'opening' OR "
                      "(migration_id IS NOT NULL AND from_location_id IS NULL AND from_parcel_id IS NULL))")
        assert upgrade_web(db) == ["app_user.email", "sso_pass", "user_warehouse", "notice_sent", "refused_step",
                                   "inbound_order: closed -> receiving", "stock_movement_ck9",
                                   "setting.notify_emails"]
        assert upgrade_web(db) == []
        with db.begin() as c:
            c.execute("INSERT INTO stowmesh.app_user (login, display_name, email) VALUES ('a', 'A', 'a@example.com')")
            c.execute("INSERT INTO stowmesh.sso_pass (jti, issuer) VALUES ('j' , 'i')")
            c.execute("INSERT INTO stowmesh.warehouse (code, name) VALUES ('W1', 'W')")
            c.execute("INSERT INTO stowmesh.user_warehouse (user_id, warehouse_id) SELECT u.id, w.id "
                      "FROM stowmesh.app_user u, stowmesh.warehouse w WHERE u.login = 'a'")
            c.execute("INSERT INTO stowmesh.setting (warehouse_id, name, value) SELECT id, 'notify_new_goods_hours', '8' "
                      "FROM stowmesh.warehouse")
            c.execute("INSERT INTO stowmesh.notice_sent (warehouse_id, event_key) SELECT id, '_start' FROM stowmesh.warehouse")
        with pytest.raises(DatabaseError), db.begin() as c:
            c.execute("INSERT INTO stowmesh.app_user (login, display_name, email) VALUES ('b', 'B', 'a@example.com')")
    finally:
        db.close()


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_upgrade_count_adds_check_columns_once(dialect):
    """Database from before Z81 (no count check): upgrade_count adds the columns, modes and setting, a second run
    changes nothing; the constraints hold as after a clean installation."""
    from stowmesh.ddl import upgrade_count
    db = fresh_db(dialect, db="sm_count_up")
    try:
        install(db)
        with db.begin() as c:
            for k in ("count_entry_check_qty_check", "count_entry_outcome_check", "count_entry_ck2", "count_entry_ck3",
                      "count_entry_check_by_fkey", "count_entry_recount_location_id_fkey"):
                kind = "FOREIGN KEY" if k.endswith("fkey") and dialect == MY else "CONSTRAINT"
                c.execute(f"ALTER TABLE stowmesh.count_entry DROP {kind} {k}")
            if dialect == MY:                        # MariaDB leaves an index behind after a foreign key
                c.execute("ALTER TABLE stowmesh.count_entry DROP INDEX count_entry_check_by_fkey")
            c.execute("DROP INDEX " + ("stowmesh." if dialect == PG else "") + "count_entry_recount"
                      + ("" if dialect == PG else " ON stowmesh.count_entry"))
            for col in ("check_qty", "check_by", "outcome", "recount_location_id"):
                c.execute(f"ALTER TABLE stowmesh.count_entry DROP COLUMN {col}")
            c.execute("ALTER TABLE stowmesh.count_entry_log DROP CONSTRAINT count_entry_log_mode_check")
            c.execute("ALTER TABLE stowmesh.count_entry_log ADD CONSTRAINT count_entry_log_mode_check "
                      "CHECK (mode IN ('add', 'set', 'recount'))")
            c.execute("ALTER TABLE stowmesh.setting DROP CONSTRAINT setting_ck1")
            c.execute("ALTER TABLE stowmesh.setting ADD CONSTRAINT setting_ck1 CHECK (name IN ('live'))")
            c.execute("INSERT INTO stowmesh.warehouse (code, name) VALUES ('W', 'W')")
        assert upgrade_count(db) == ["count_entry.check_qty", "count_entry_log.mode", "setting.count_check"]
        assert upgrade_count(db) == []
        with db.begin() as c:
            wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'W'")
            c.execute(f"INSERT INTO stowmesh.setting (warehouse_id, name, value) VALUES ({wh}, 'count_check', '0')")
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.count_entry WHERE check_qty IS NULL "
                            "AND outcome IS NULL AND recount_location_id IS NULL AND check_by IS NULL") == 0
        with pytest.raises(DatabaseError), db.begin() as c:
            c.execute(f"INSERT INTO stowmesh.setting (warehouse_id, name, value) VALUES ({wh}, 'nothing', '0')")
    finally:
        db.close()


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_upgrade_prefs_adds_column_once(dialect):
    """Database from before sound settings: upgrade_prefs adds app_user.prefs; a second run changes nothing."""
    from stowmesh.ddl import upgrade_prefs
    db = fresh_db(dialect, db="sm_prefs_up")
    try:
        install(db)
        with db.begin() as c:
            c.execute("ALTER TABLE stowmesh.app_user DROP COLUMN prefs")
        assert upgrade_prefs(db) == ["app_user.prefs"]
        assert upgrade_prefs(db) == []
        with db.connect() as c:
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.app_user WHERE prefs IS NOT NULL") == 0
    finally:
        db.close()


@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_upgrade_tag_return_adds_tables_once(dialect):
    """Database from before Z82: upgrade_tag_return adds tables tag_issued, tag_return, movement type tag_return and its
    constraint; a second run changes nothing."""
    from stowmesh.ddl import upgrade_tag_return
    db = fresh_db(dialect, db="sm_tagret_up")
    try:
        install(db)
        with db.begin() as c:
            c.execute("DROP TABLE stowmesh.tag_return")
            c.execute("DROP TABLE stowmesh.tag_issued")
            c.execute("ALTER TABLE stowmesh.stock_movement DROP CONSTRAINT stock_movement_ck19")
            c.execute("ALTER TABLE stowmesh.stock_movement DROP CONSTRAINT stock_movement_kind_check")
            c.execute("ALTER TABLE stowmesh.stock_movement ADD CONSTRAINT stock_movement_kind_check "
                      "CHECK (kind IN ('receipt', 'issue'))")
        assert upgrade_tag_return(db) == ["tag_issued", "tag_return", "stock_movement.kind", "stock_movement_ck19"]
        assert upgrade_tag_return(db) == []
        with db.connect() as c:
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.tag_return") == 0
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.tag_issued") == 0
    finally:
        db.close()
