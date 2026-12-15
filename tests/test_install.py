"""Inštalácia: SQL Server bez READ_COMMITTED_SNAPSHOT sa odmietne (bez neho čítanie blokuje zápis)."""
import pytest

from stowmesh.db import MS, PG, Database, DatabaseError
from stowmesh.ddl import install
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
