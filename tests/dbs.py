"""Test databases in Docker (tools/test_dbs.cmd): PostgreSQL 17, SQL Server 2022 with READ_COMMITTED_SNAPSHOT
and ALLOW_SNAPSHOT_ISOLATION, and MariaDB 10.11 (schema = database)."""
import os

from stowmesh.core import NOW
from stowmesh.db import MS, MY, PG, Database
from stowmesh.ddl import FILES

DB = "stowmesh_test"
SERVERS = {
    PG: Database(PG, host=os.environ.get("STOWMESH_PG_HOST", "127.0.0.1"),
                 port=os.environ.get("STOWMESH_PG_PORT", 55432), user="postgres",
                 password=os.environ.get("STOWMESH_PG_PASSWORD", "stowmesh"), dbname="postgres"),
    MS: Database(MS, host=os.environ.get("STOWMESH_MSSQL_HOST", "127.0.0.1"),
                 port=os.environ.get("STOWMESH_MSSQL_PORT", 51433), user="sa",
                 password=os.environ.get("STOWMESH_MSSQL_PASSWORD", "Stowmesh_Test_2026"), dbname="master"),
    MY: Database(MY, host=os.environ.get("STOWMESH_MARIADB_HOST", "127.0.0.1"),
                 port=os.environ.get("STOWMESH_MARIADB_PORT", 53306), user="root",
                 password=os.environ.get("STOWMESH_MARIADB_PASSWORD", "stowmesh"), dbname="mysql"),
}


_UNIT = {"second": ("secs", "SECOND"), "minute": ("mins", "MINUTE"), "hour": ("hours", "HOUR"), "day": ("days", "DAY")}


def shifted(dialect, base, n, unit):
    """SQL expression: base (column or 'now') shifted by n units; n may also be a parameter ('-%(m)s')."""
    base = NOW[dialect] if base == "now" else base
    if dialect == PG:
        return f"{base} + make_interval({_UNIT[unit][0]} => {n})"
    if dialect == MY:
        return f"{base} + INTERVAL {n} {_UNIT[unit][1]}"
    return f"DATEADD({unit}, {n}, {base})"


_TRIGGER_TOGGLE = {PG: "ALTER TABLE stowmesh.{t} {op} TRIGGER {t}_immutable",
                   MS: "{op} TRIGGER stowmesh.{t}_immutable ON stowmesh.{t}"}


def immutable(c, table, enabled):
    """Turns table immutability (stock_movement, status_history) off or on in the test database — the test shifts time
    in history. MariaDB has no DISABLE TRIGGER: triggers are dropped and recreated exactly per schema (DDL in MariaDB
    also commits the open transaction)."""
    if c.dialect != MY:
        c.execute(_TRIGGER_TOGGLE[c.dialect].format(t=table, op="ENABLE" if enabled else "DISABLE"))
        return
    if not enabled:
        for suffix in ("", "_delete"):
            c.execute(f"DROP TRIGGER IF EXISTS stowmesh.{table}_immutable{suffix}")
        return
    for line in FILES[MY].read_text(encoding="utf-8").splitlines():
        if line.startswith(f"CREATE TRIGGER {table}_immutable"):
            c.execute(line.rstrip().rstrip(";"))


def mssql_server():
    """(major version, full version, server collation) of the SQL Server the suite runs on (review v17 N1)."""
    with SERVERS[MS].connect(autocommit=True) as c:
        r = c.one("SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major, "
                  "CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS version, "
                  "CAST(SERVERPROPERTY('Collation') AS nvarchar(128)) AS collation")
    return r.major, r.version, r.collation


CREATED = set()   # (dialect, db) made by fresh_db in this process; the test session drops them at its end (conftest)


def drop_db(dialect, db):
    with SERVERS[dialect].connect(autocommit=True) as c:
        _drop(c, dialect, db)


def _drop(c, dialect, db):
    if dialect == PG:
        c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    elif dialect == MY:
        c.execute(f"DROP DATABASE IF EXISTS {db}")
    else:
        c.execute(f"IF DB_ID('{db}') IS NOT NULL BEGIN "
                  f"ALTER DATABASE {db} SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE {db}; END")


def fresh_db(dialect, db=DB):
    """Drops and recreates an empty database; returns a Database for it."""
    CREATED.add((dialect, db))
    with SERVERS[dialect].connect(autocommit=True) as c:
        _drop(c, dialect, db)
        if dialect == PG:
            c.execute(f"CREATE DATABASE {db}")
        elif dialect == MY:
            c.execute(f"CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_bin")
        else:
            c.execute(f"CREATE DATABASE {db}")
            c.execute(f"ALTER DATABASE {db} SET READ_COMMITTED_SNAPSHOT ON")
            c.execute(f"ALTER DATABASE {db} SET ALLOW_SNAPSHOT_ISOLATION ON")
    return SERVERS[dialect].with_db(db)


if __name__ == "__main__":   # python -m tests.dbs: the SQL Server of the run, written to the CI log
    major, version, collation = mssql_server()
    print(f"SQL Server {version} (major {major}), collation {collation}")
