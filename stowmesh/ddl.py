"""Inštalácia schémy: spustí design/schema.pg.sql alebo design/schema.mssql.sql tak, ako sú napísané.

Oba súbory sú zdroj pravdy a píšu sa ručne; že sa nerozišli, stráži tests/test_schema_parity.py.
"""
from pathlib import Path

from .db import MS, PG

DESIGN = Path(__file__).resolve().parent.parent / "design"
FILES = {PG: DESIGN / "schema.pg.sql", MS: DESIGN / "schema.mssql.sql"}


def require_rcsi(conn):
    """SQL Server bez READ_COMMITTED_SNAPSHOT = čítanie blokuje zápis (častá príčina deadlockov);
    bez ALLOW_SNAPSHOT_ISOLATION nejde db.begin(snapshot=True) — čítanie z jedného stavu databázy (R2)."""
    r = conn.one("SELECT is_read_committed_snapshot_on AS rcsi, snapshot_isolation_state AS snap "
                 "FROM sys.databases WHERE name = DB_NAME()")
    if not r.rcsi:
        raise RuntimeError("SQL Server databáza musí mať READ_COMMITTED_SNAPSHOT ON "
                           "(ALTER DATABASE … SET READ_COMMITTED_SNAPSHOT ON)")
    if r.snap != 1:
        raise RuntimeError("SQL Server databáza musí mať ALLOW_SNAPSHOT_ISOLATION ON "
                           "(ALTER DATABASE … SET ALLOW_SNAPSHOT_ISOLATION ON)")


ROLES_START = "DO $$ BEGIN\n    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stowmesh_app')"
ROLES_END = "INSERT INTO stowmesh.status_transition"


def without_roles(text):
    """PostgreSQL schéma bez rolí stowmesh_app/stowmesh_read a ich práv."""
    start, end = text.index(ROLES_START), text.index(ROLES_END)
    out = text[:start] + text[end:]
    if "stowmesh_app" in out or "stowmesh_read" in out:
        raise RuntimeError("schema.pg.sql: roly sú aj mimo bloku práv")
    return out


def install(db, roles=True):
    """Vytvorí schému v prázdnej databáze (tabuľky, nemennosť, pohľady, práva, prechody stavov).

    roles=False (iba PostgreSQL): bez rolí stowmesh_app/stowmesh_read — pre hosting, kde vlastník databázy nesmie
    zakladať roly (bez CREATEROLE). API potom beží pod vlastníkom; nemennosť pohybov a histórie strážia triggery."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    if not roles:
        if db.dialect != PG:
            raise ValueError("roles=False je iba pre PostgreSQL (na SQL Serveri vlastník databázy roly zakladá)")
        text = without_roles(text)
    with db.begin() as conn:
        if db.dialect == MS:
            require_rcsi(conn)
        conn.script(text)
