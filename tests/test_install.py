"""Inštalácia: SQL Server bez READ_COMMITTED_SNAPSHOT sa odmietne (bez neho čítanie blokuje zápis)."""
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
    """Hosting: vlastník databázy bez CREATEROLE — s rolami inštalácia padne, roles=False prejde a triggery ostanú."""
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
    """Staršia databáza bez roly locations (pred Z80): upgrade_roles ju doplní, druhé spustenie nič nemení."""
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
