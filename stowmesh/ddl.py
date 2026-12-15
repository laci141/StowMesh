"""Inštalácia schémy: spustí design/schema.pg.sql alebo design/schema.mssql.sql tak, ako sú napísané.

Oba súbory sú zdroj pravdy a píšu sa ručne; že sa nerozišli, stráži tests/test_schema_parity.py.
"""
import re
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


ROLE_CHECK = re.compile(r"CONSTRAINT user_role_role_check (CHECK \(role IN \(([^)]*)\)\))")
ROLE_CHECK_NOW = {
    PG: "SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace "
        "WHERE n.nspname = 'stowmesh' AND k.conname = 'user_role_role_check'",
    MS: "SELECT definition FROM sys.check_constraints "
        "WHERE name = 'user_role_role_check' AND parent_object_id = OBJECT_ID('stowmesh.user_role')",
}


def upgrade_roles(db):
    """Existujúca databáza: roly používateľov podľa dnešnej schémy (napr. locations, Z80) — obmedzenie user_role
    sa nahradí tým zo schémy, ak mu niektorá rola chýba. Opakovanie nič nemení. Vráti pridané roly."""
    m = ROLE_CHECK.search(FILES[db.dialect].read_text(encoding="utf-8"))
    check, want = m.group(1), re.findall(r"'([a-z_]+)'", m.group(2))
    with db.begin() as conn:
        have = conn.scalar(ROLE_CHECK_NOW[db.dialect]) or ""
        missing = [r for r in want if f"'{r}'" not in have]
        if missing:
            conn.execute("ALTER TABLE stowmesh.user_role DROP CONSTRAINT user_role_role_check")
            conn.execute(f"ALTER TABLE stowmesh.user_role ADD CONSTRAINT user_role_role_check {check}")
    return missing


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
