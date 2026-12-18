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


CHECK_NOW = {
    PG: "SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace "
        "WHERE n.nspname = 'stowmesh' AND k.conname = %(k)s",
    MS: "SELECT definition FROM sys.check_constraints WHERE name = %(k)s AND parent_object_id = OBJECT_ID('stowmesh.' + %(t)s)",
    MY: "SELECT check_clause FROM information_schema.check_constraints WHERE constraint_schema = DATABASE() "
        "AND table_name = %(t)s AND constraint_name = %(k)s",
}


def _widen_check(c, dialect, text, table, name, column, need):
    """Obmedzenie „column IN (…)“ sa nahradí tým zo schémy, ak v ňom chýba hodnota need. Vráti, či sa menilo."""
    if f"'{need}'" in (c.scalar(CHECK_NOW[dialect], {"t": table, "k": name}) or ""):
        return False
    check = re.search(rf"CONSTRAINT {name} (CHECK \({column} IN \([^)]*\)\))", text).group(1)
    c.execute(f"ALTER TABLE stowmesh.{table} DROP CONSTRAINT {name}")
    c.execute(f"ALTER TABLE stowmesh.{table} ADD CONSTRAINT {name} {check}")
    return True


def upgrade_count(db):
    """Existujúca databáza: inventúra s kontrolou (Z81) — count_entry.check_qty/check_by/outcome/recount_location_id,
    režimy check a not_found v count_entry_log, nastavenie count_check. Opakovanie nič nemení. Vráti zoznam zmien."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    typ = "NVARCHAR(10)" if db.dialect == MS else "VARCHAR(10)"
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "count_entry", "c": "check_qty"}):
            for col in ("check_qty NUMERIC(15, 3)", "check_by INTEGER", f"outcome {typ}", "recount_location_id BIGINT"):
                c.execute(f"ALTER TABLE stowmesh.count_entry ADD {col}")
            for name in ("count_entry_check_qty_check", "count_entry_outcome_check", "count_entry_ck2",
                         "count_entry_ck3", "count_entry_check_by_fkey", "count_entry_recount_location_id_fkey"):
                body = re.search(rf"CONSTRAINT {name} ([^\n]*?),?\n", text).group(1)
                c.execute(f"ALTER TABLE stowmesh.count_entry ADD CONSTRAINT {name} {body}")
            done.append("count_entry.check_qty")
        if _widen_check(c, db.dialect, text, "count_entry_log", "count_entry_log_mode_check", "mode", "not_found"):
            done.append("count_entry_log.mode")
        if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", "count_check"):
            done.append("setting.count_check")
    return done


def upgrade_tag_return(db):
    """Existujúca databáza: vrátenie vydanej nálepky (Z82) — tabuľky tag_issued a tag_return, druh pohybu
    tag_return a jeho obmedzenie. Opakovanie nič nemení. Vráti zoznam zmien."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        for table, indexes in (("tag_issued", ()), ("tag_return", ("tag_return_tag", "tag_return_time"))):
            if not c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
                for name in indexes:
                    c.execute(_statement(text, f"CREATE INDEX {name} "))
                done.append(table)
        if _widen_check(c, db.dialect, text, "stock_movement", "stock_movement_kind_check", "kind", "tag_return"):
            done.append("stock_movement.kind")
        if not c.scalar(CHECK_NOW[db.dialect], {"t": "stock_movement", "k": "stock_movement_ck19"}):
            body = re.search(r"CONSTRAINT stock_movement_ck19 ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.stock_movement ADD CONSTRAINT stock_movement_ck19 {body}")
            done.append("stock_movement_ck19")
        if db.dialect == PG:
            for table in ("tag_issued", "tag_return"):
                if table not in done:
                    continue
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
    return done


def upgrade_prefs(db):
    """Existujúca databáza: app_user.prefs — vlastné nastavenia aplikácie človeka (zvuky, V-Z4/Z5).
    Opakovanie nič nemení. Vráti zoznam zmien."""
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "app_user", "c": "prefs"}):
            typ = "NVARCHAR(2000) NULL" if db.dialect == MS else "VARCHAR(2000)"
            c.execute(f"ALTER TABLE stowmesh.app_user ADD prefs {typ}")
            done.append("app_user.prefs")
            if db.dialect == PG and c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                c.execute("GRANT SELECT (prefs) ON stowmesh.app_user TO stowmesh_read")
    return done


TRANSITIONS_PICK17 = (("parcel", "cancelled", "open"),)     # V-B5: štítok zrušeného balíka znova


def upgrade_pick17(db):
    """Existujúca databáza: vychystávanie na čítačke (docs/decisions.md, kap. 6) (štítok zrušeného balíka znova, V-B5; názvy artikla v iných
    jazykoch a fotky, V-K6; kusy v balení a kritická položka, V-P1/V-P2; poznámka výdajky a riadka, P1.2/P1.4; ďalšie kódy, P3.3; dôvod manka, P4.2; ručná priorita, P9.1; časti výdajky, V-D1–V-D3; kontrola balíka, V-C1).
    Opakovanie nič nemení. Vráti zoznam zmien."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        for table in ("item_text", "item_image", "item_code", "short_reason"):
            if not c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
                if table == "item_code":                                        # P3.3: hľadanie podľa kódu
                    c.execute(_statement(text, "CREATE INDEX item_code_code "))
                done.append(table)
                if db.dialect == PG:
                    if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                        c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                    if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                        c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "item", "c": "pack_qty"}):    # V-P1, V-P2
            c.execute("ALTER TABLE stowmesh.item ADD pack_qty NUMERIC(12, 3)")
            body = re.search(r"CONSTRAINT item_pack_qty_check ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.item ADD CONSTRAINT item_pack_qty_check {body}")
            c.execute("ALTER TABLE stowmesh.item ADD critical " +
                      ("BIT NOT NULL DEFAULT 0" if db.dialect == MS else "BOOLEAN DEFAULT false NOT NULL"))
            done.append("item.pack_qty, item.critical")
        for table, size in (("outbound_order", 4000), ("outbound_line", 1000)):        # P1.2, P1.4: poznámka z ERP
            if not c.scalar(HAS_COLUMN[db.dialect], {"t": table, "c": "note"}):
                c.execute(f"ALTER TABLE stowmesh.{table} ADD note {'NVARCHAR' if db.dialect == MS else 'VARCHAR'}({size})")
                done.append(f"{table}.note")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "outbound_line", "c": "short_reason"}):  # P4.2: dôvod manka
            c.execute(f"ALTER TABLE stowmesh.outbound_line ADD short_reason {'NVARCHAR' if db.dialect == MS else 'VARCHAR'}(20)")
            body = re.search(r"CONSTRAINT outbound_line_short_reason_fkey ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.outbound_line ADD CONSTRAINT outbound_line_short_reason_fkey {body}")
            done.append("outbound_line.short_reason")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "outbound_order", "c": "priority_set_by"}):  # P9.1: kto, kedy
            when = {MS: "DATETIMEOFFSET", PG: "TIMESTAMP WITH TIME ZONE"}.get(db.dialect, "DATETIME(6)")
            c.execute("ALTER TABLE stowmesh.outbound_order ADD priority_set_by INTEGER")
            c.execute(f"ALTER TABLE stowmesh.outbound_order ADD priority_set_at {when}")
            body = re.search(r"CONSTRAINT outbound_order_priority_set_by_fkey ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.outbound_order ADD CONSTRAINT outbound_order_priority_set_by_fkey {body}")
            done.append("outbound_order.priority_set_by")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "outbound_order", "c": "erp_priority"}):  # P9.6: priorita z ERP
            col = re.search(r"\n    erp_priority ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.outbound_order ADD erp_priority {col}")
            ck = re.search(r"\n    CONSTRAINT outbound_order_erp_priority_check ([^\n]*?),?\n", text)
            if ck:
                c.execute(f"ALTER TABLE stowmesh.outbound_order ADD CONSTRAINT outbound_order_erp_priority_check "
                          f"{ck.group(1)}")
            c.execute("UPDATE stowmesh.outbound_order SET erp_priority = priority WHERE priority_set_by IS NULL")
            done.append("outbound_order.erp_priority")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "zone", "c": "pick_area"}):     # V-D1: celok vychystávania
            c.execute(f"ALTER TABLE stowmesh.zone ADD pick_area {'NVARCHAR' if db.dialect == MS else 'VARCHAR'}(40)")
            body = re.search(r"CONSTRAINT zone_ck2 ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.zone ADD CONSTRAINT zone_ck2 {body}")
            done.append("zone.pick_area")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "order_part"}):                   # V-D2: časť výdajky
            c.execute(_statement(text, "CREATE TABLE stowmesh.order_part "))
            c.execute(_statement(text, "CREATE INDEX order_part_order "))
            done.append("order_part")
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.order_part TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute("GRANT SELECT ON stowmesh.order_part TO stowmesh_read")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "parcel", "c": "order_part_id"}):  # V-D3: balík časti
            c.execute("ALTER TABLE stowmesh.parcel ADD order_part_id BIGINT")
            body = re.search(r"CONSTRAINT parcel_order_part_id_fkey ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.parcel ADD CONSTRAINT parcel_order_part_id_fkey {body}")
            done.append("parcel.order_part_id")
        if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", "pick_help_places"):   # V-D5
            done.append("setting.pick_help_places")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "parcel_check"}):                 # V-C1: kontrola balíka
            c.execute(_statement(text, "CREATE TABLE stowmesh.parcel_check "))
            c.execute(_statement(text, "CREATE INDEX parcel_check_parcel "))
            c.execute(_statement(text, "CREATE INDEX parcel_check_open "))
            done.append("parcel_check")
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.parcel_check TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute("GRANT SELECT ON stowmesh.parcel_check TO stowmesh_read")
        if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", "parcel_check_block"):   # V-C1
            done.append("setting.parcel_check_block")
        for e, f, t in TRANSITIONS_PICK17:
            p = {"e": e, "f": f, "t": t}
            if not c.scalar("SELECT COUNT(*) FROM stowmesh.status_transition "
                            "WHERE entity = %(e)s AND from_status = %(f)s AND to_status = %(t)s", p):
                c.execute("INSERT INTO stowmesh.status_transition (entity, from_status, to_status) "
                          "VALUES (%(e)s, %(f)s, %(t)s)", p)
                done.append(f"{e}: {f} -> {t}")
    return done


def upgrade_new_goods(db):
    """Existujúca databáza: front nového tovaru (Z86). Opakovanie nič nemení. Vráti zoznam zmien."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        for table in ("new_goods", "new_goods_photo"):
            if c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                continue
            c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
            if table == "new_goods":
                c.execute(_statement(text, "CREATE INDEX new_goods_open "))
            done.append(table)
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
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
