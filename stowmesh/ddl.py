"""Inštalácia schémy: spustí design/schema.pg.sql, schema.mssql.sql alebo schema.mariadb.sql tak, ako sú napísané.

Všetky tri súbory sú zdroj pravdy a píšu sa ručne; že sa nerozišli, stráži tests/test_schema_parity.py.
"""
import re
from pathlib import Path

from .db import MS, MY, PG

DESIGN = Path(__file__).resolve().parent.parent / "design"
FILES = {PG: DESIGN / "schema.pg.sql", MS: DESIGN / "schema.mssql.sql", MY: DESIGN / "schema.mariadb.sql"}
MARIADB_MIN = (10, 11)


def require_mariadb(conn):
    """Schéma pre MariaDB potrebuje typ UUID (od 10.7) a zostupné indexy (od 10.8); podporovaná je 10.11 LTS a novšia.
    MySQL nie je MariaDB (iný REGEXP, chýba typ UUID ani INVISIBLE stĺpce v tomto tvare)."""
    v = conn.scalar("SELECT VERSION()")
    nums = tuple(int(x) for x in re.findall(r"\d+", v)[:2])
    if "mariadb" not in v.lower() or nums < MARIADB_MIN:
        raise RuntimeError(f"potrebná MariaDB {'.'.join(map(str, MARIADB_MIN))} alebo novšia, server je {v}")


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
    MY: "SELECT check_clause FROM information_schema.check_constraints WHERE constraint_schema = DATABASE() "
        "AND table_name = 'user_role' AND constraint_name = 'user_role_role_check'",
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


HAS_COLUMN = {
    PG: "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'stowmesh' AND table_name = %(t)s "
        "AND column_name = %(c)s",
    MS: "SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID('stowmesh.' + %(t)s) AND name = %(c)s",
    MY: "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %(t)s "
        "AND column_name = %(c)s",
}
HAS_TABLE = {
    PG: "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'stowmesh' AND table_name = %(t)s",
    MS: "SELECT COUNT(*) FROM sys.tables WHERE object_id = OBJECT_ID('stowmesh.' + %(t)s)",
    MY: "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = %(t)s",
}
HAS_ROLE = "SELECT COUNT(*) FROM pg_roles WHERE rolname = %(r)s"


def _statement(text, start):
    """Príkaz zo súboru schémy začínajúci textom start (po ';' alebo GO)."""
    i = text.index(start)
    end = re.search(r";\s*$|^GO\s*$", text[i:], re.M)
    return text[i:i + end.start()].rstrip().rstrip(";")


def upgrade_web(db):
    """Existujúca databáza: app_user.email a tabuľka sso_pass pre web (docs/web-sso.md). Opakovanie nič nemení.
    Vráti zoznam zmien."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "app_user", "c": "email"}):
            typ = "NVARCHAR(254) NULL" if db.dialect == MS else "VARCHAR(254)"
            c.execute(f"ALTER TABLE stowmesh.app_user ADD email {typ}")
            c.execute(_statement(text, "CREATE UNIQUE INDEX app_user_email"))
            done.append("app_user.email")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "sso_pass"}):
            c.execute(_statement(text, "CREATE TABLE stowmesh.sso_pass"))
            done.append("sso_pass")
        if db.dialect == PG and done:
            if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                c.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.sso_pass TO stowmesh_app")
            if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                c.execute("GRANT SELECT ON stowmesh.sso_pass TO stowmesh_read")
                c.execute("GRANT SELECT (email) ON stowmesh.app_user TO stowmesh_read")
    return done


def install(db, roles=True):
    """Vytvorí schému v prázdnej databáze (tabuľky, nemennosť, pohľady, práva, prechody stavov).

    roles=False (iba PostgreSQL): bez rolí stowmesh_app/stowmesh_read — pre hosting, kde vlastník databázy nesmie
    zakladať roly (bez CREATEROLE). API potom beží pod vlastníkom; nemennosť pohybov a histórie strážia triggery.
    MariaDB roly nezakladá nikdy (hosting to vlastníkovi databázy nedovolí) — správa sa vždy ako roles=False.
    MariaDB vykoná každý CREATE/ALTER hneď (bez transakcie): pri chybe ostane databáza napoly — zmazať a znova."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    if not roles:
        if db.dialect == MS:
            raise ValueError("roles=False je iba pre PostgreSQL (na SQL Serveri vlastník databázy roly zakladá)")
        if db.dialect == PG:
            text = without_roles(text)
    with db.begin() as conn:
        if db.dialect == MS:
            require_rcsi(conn)
        elif db.dialect == MY:
            require_mariadb(conn)
        conn.script(text)
