"""Schema installation: runs design/schema.pg.sql, schema.mssql.sql or schema.mariadb.sql as they are written.

All three files are the source of truth and are written by hand; tests/test_schema_parity.py guards that they do not diverge.
"""
import json
import re
from pathlib import Path

from .db import MS, MY, PG

DESIGN = Path(__file__).resolve().parent.parent / "design"
FILES = {PG: DESIGN / "schema.pg.sql", MS: DESIGN / "schema.mssql.sql", MY: DESIGN / "schema.mariadb.sql"}
MARIADB_MIN = (10, 11)


def require_mariadb(conn):
    """The MariaDB schema needs the UUID type (from 10.7) and descending indexes (from 10.8); 10.11 LTS and newer is supported.
    MySQL is not MariaDB (another REGEXP, no UUID type and no INVISIBLE columns in this form)."""
    v = conn.scalar("SELECT VERSION()")
    nums = tuple(int(x) for x in re.findall(r"\d+", v)[:2])
    if "mariadb" not in v.lower() or nums < MARIADB_MIN:
        raise RuntimeError(f"MariaDB {'.'.join(map(str, MARIADB_MIN))} or newer is needed, the server is {v}")


def require_rcsi(conn):
    """SQL Server without READ_COMMITTED_SNAPSHOT = reading blocks writing (a frequent cause of deadlocks);
    without ALLOW_SNAPSHOT_ISOLATION db.begin(snapshot=True) does not work — reading from one state of the database (R2)."""
    r = conn.one("SELECT is_read_committed_snapshot_on AS rcsi, snapshot_isolation_state AS snap "
                 "FROM sys.databases WHERE name = DB_NAME()")
    if not r.rcsi:
        raise RuntimeError("The SQL Server database must have READ_COMMITTED_SNAPSHOT ON "
                           "(ALTER DATABASE … SET READ_COMMITTED_SNAPSHOT ON)")
    if r.snap != 1:
        raise RuntimeError("The SQL Server database must have ALLOW_SNAPSHOT_ISOLATION ON "
                           "(ALTER DATABASE … SET ALLOW_SNAPSHOT_ISOLATION ON)")


ROLES_START = "DO $$ BEGIN\n    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stowmesh_app')"
ROLES_END = "INSERT INTO stowmesh.status_transition"


def without_roles(text):
    """PostgreSQL schema without the roles stowmesh_app/stowmesh_read and their grants."""
    start, end = text.index(ROLES_START), text.index(ROLES_END)
    out = text[:start] + text[end:]
    if "stowmesh_app" in out or "stowmesh_read" in out:
        raise RuntimeError("schema.pg.sql: roles are outside the block of grants too")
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
    """An existing database: user roles by today's schema (e.g. locations, Z80) — the constraint user_role
    is replaced by the one from the schema if it lacks a role. Repeating changes nothing. Returns the added roles."""
    m = ROLE_CHECK.search(FILES[db.dialect].read_text(encoding="utf-8"))
    check, want = m.group(1), re.findall(r"'([a-z_]+)'", m.group(2))
    with db.begin() as conn:
        have = conn.scalar(ROLE_CHECK_NOW[db.dialect]) or ""
        missing = [r for r in want if f"'{r}'" not in have]
        if missing:
            if have:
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
HAS_INDEX = {
    PG: "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'stowmesh' AND tablename = %(t)s AND indexname = %(i)s",
    MS: "SELECT COUNT(*) FROM sys.indexes WHERE object_id = OBJECT_ID('stowmesh.' + %(t)s) AND name = %(i)s",
    MY: "SELECT COUNT(*) FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name = %(t)s "
        "AND index_name = %(i)s",
}
HAS_ROLE = "SELECT COUNT(*) FROM pg_roles WHERE rolname = %(r)s"


def _statement(text, start):
    """A statement from the schema file starting with the text start (after ';' or GO)."""
    i = text.index(start)
    end = re.search(r";\s*$|^GO\s*$", text[i:], re.M)
    return text[i:i + end.start()].rstrip().rstrip(";")


def upgrade_web(db):
    """An existing database: app_user.email and the table sso_pass for the web (docs/web-sso.md); the table user_warehouse
    (B3.4: the warehouses of a person); e-mail notifications (B3.9) — the table notice_sent and the settings
    notify_emails, notify_events, notify_new_goods_hours; the profile of a warehouse (B4) — the settings profile,
    loans_enabled, batch_move, receipt_location_shelf; the capacity of a place (B1 variant 4) — location.max_qty,
    max_volume_l, max_weight_kg; the steps waiting on a device (Z102) — device.queue_steps, queue_since; refused steps
    (Z104) — the table refused_step; the number of the installation (Z107); the settings receipt_part_min, notify_erp_wait_hours and the transition of a receipt
    closed -> receiving, an opening balance taken back before go-live (review v20). Repeating changes nothing. Returns a list of changes."""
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
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "user_warehouse"}):
            c.execute(_statement(text, "CREATE TABLE stowmesh.user_warehouse"))
            done.append("user_warehouse")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "notice_sent"}):
            c.execute(_statement(text, "CREATE TABLE stowmesh.notice_sent"))
            done.append("notice_sent")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "refused_step"}):                              # Z104
            c.execute(_statement(text, "CREATE TABLE stowmesh.refused_step"))
            c.execute(_statement(text, "CREATE INDEX refused_step_time"))
            done.append("refused_step")
        elif c.scalar(HAS_COLUMN[db.dialect], {"t": "refused_step", "c": "dropped_at"}) and c.execute(
                "UPDATE stowmesh.refused_step SET late = %(y)s WHERE dropped_at IS NOT NULL AND late = %(n)s",
                {"y": True, "n": False}):                                                           # review v22 A8
            done.append("refused_step.late")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "refused_step", "c": "step_lines"}):          # Z115
            col = re.search(r"\n    step_lines ([^\n]*?),?\r?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.refused_step ADD step_lines {col}")
            done.append("refused_step.step_lines")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "installation"}):                              # Z107
            c.execute(_statement(text, "CREATE TABLE stowmesh.installation"))
            done.append("installation")
        if not c.scalar("SELECT COUNT(*) FROM stowmesh.installation"):
            c.execute(_statement(text, "INSERT INTO stowmesh.installation"))
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "outbox_message", "c": "put_off_at"}):        # review v22 A14
            col = re.search(r"\n    put_off_at ([^\n]*?),?\r?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.outbox_message ADD put_off_at {col}")
            done.append("outbox_message.put_off_at")
        if not c.scalar(HAS_INDEX[db.dialect], {"t": "count_location", "i": "count_location_tags"}):    # review v22 A16
            c.execute(_statement(text, "CREATE INDEX count_location_tags"))
            done.append("count_location_tags")
        if c.scalar(HAS_INDEX[db.dialect], {"t": "count_location", "i": "count_location_parent"}):
            c.execute("DROP INDEX stowmesh.count_location_parent" if db.dialect == PG
                      else "DROP INDEX count_location_parent ON stowmesh.count_location")
        capacity = []                                                               # B1 variant 4: capacity
        for col, typ in (("max_qty", "NUMERIC(12, 3)"), ("max_volume_l", "NUMERIC(10, 3)"),
                         ("max_weight_kg", "NUMERIC(10, 3)")):
            if not c.scalar(HAS_COLUMN[db.dialect], {"t": "location", "c": col}):
                c.execute(f"ALTER TABLE stowmesh.location ADD {col} {typ}")
                capacity.append(f"location.{col}")
            if not c.scalar(CHECK_NOW[db.dialect], {"t": "location", "k": f"location_{col}_check"}):
                body = re.search(rf"CONSTRAINT location_{col}_check ([^\n]*?),?\r?\n", text).group(1)
                c.execute(f"ALTER TABLE stowmesh.location ADD CONSTRAINT location_{col}_check {body}")
        if capacity:
            done.append(", ".join(capacity))
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "device", "c": "queue_steps"}):               # Z102
            c.execute("ALTER TABLE stowmesh.device ADD queue_steps INTEGER")
            done.append("device.queue_steps")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "device", "c": "queue_since"}):
            c.execute("ALTER TABLE stowmesh.device ADD queue_since "
                      + {PG: "TIMESTAMP WITH TIME ZONE", MS: "DATETIMEOFFSET NULL", MY: "DATETIME(6)"}[db.dialect])
        p = {"e": "inbound_order", "f": "closed", "t": "receiving"}
        if not c.scalar("SELECT COUNT(*) FROM stowmesh.status_transition "
                        "WHERE entity = %(e)s AND from_status = %(f)s AND to_status = %(t)s", p):
            c.execute("INSERT INTO stowmesh.status_transition (entity, from_status, to_status) "
                      "VALUES (%(e)s, %(f)s, %(t)s)", p)
            done.append("inbound_order: closed -> receiving")
        ck9 = c.scalar(CHECK_NOW[db.dialect], {"t": "stock_movement", "k": "stock_movement_ck9"})
        if "to_location_id" not in (ck9 or ""):                                     # Z106: undo_opening
            body = re.search(r"CONSTRAINT stock_movement_ck9 ([^\n]*?),?\r?\n", text).group(1)
            if ck9:
                c.execute("ALTER TABLE stowmesh.stock_movement DROP CONSTRAINT stock_movement_ck9")
            c.execute(f"ALTER TABLE stowmesh.stock_movement ADD CONSTRAINT stock_movement_ck9 {body}")
            done.append("stock_movement_ck9")
        for name in ("notify_emails", "notify_events", "notify_new_goods_hours", "loans_enabled", "batch_move",
                     "receipt_location_shelf", "profile",                        # B4: the profile of a warehouse
                     "receipt_part_min", "notify_erp_wait_hours"):               # review v20 A14, A15
            if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", name):
                done.append(f"setting.{name}")
        if db.dialect == MS and c.scalar(NO_VIEW_DEFINITION):                                      # review v21
            c.execute("GRANT VIEW DEFINITION ON SCHEMA::stowmesh TO stowmesh_app")
            done.append("stowmesh_app: VIEW DEFINITION")
        if db.dialect == PG and done:
            for table in ("sso_pass", "user_warehouse", "notice_sent", "refused_step", "installation"):
                if table in done and c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                if table in done and c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
            if "app_user.email" in done and c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                c.execute("GRANT SELECT (email) ON stowmesh.app_user TO stowmesh_read")
    return done


# the role of the application does not see the text of the constraints yet (schema_state reads it)
NO_VIEW_DEFINITION = """SELECT CASE WHEN DATABASE_PRINCIPAL_ID('stowmesh_app') IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM sys.database_permissions WHERE class = 3 AND major_id = SCHEMA_ID('stowmesh') AND permission_name = 'VIEW DEFINITION'
 AND state IN ('G', 'W') AND grantee_principal_id = DATABASE_PRINCIPAL_ID('stowmesh_app')) THEN 1 ELSE 0 END"""

CHECK_NOW = {
    PG: "SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace "
        "WHERE n.nspname = 'stowmesh' AND k.conname = %(k)s",
    MS: "SELECT definition FROM sys.check_constraints WHERE name = %(k)s AND parent_object_id = OBJECT_ID('stowmesh.' + %(t)s)",
    MY: "SELECT check_clause FROM information_schema.check_constraints WHERE constraint_schema = DATABASE() "
        "AND table_name = %(t)s AND constraint_name = %(k)s",
}


def _widen_check(c, dialect, text, table, name, column, need):
    """A constraint "column IN (…)" is replaced by the one from the schema if it lacks the value need. Returns whether it changed."""
    now = c.scalar(CHECK_NOW[dialect], {"t": table, "k": name})
    if f"'{need}'" in (now or ""):
        return False
    check = re.search(rf"CONSTRAINT {name} (CHECK \({column} IN \([^)]*\)\))", text).group(1)
    if now:                                    # MariaDB: an upgrade interrupted here left the table without it (A27)
        c.execute(f"ALTER TABLE stowmesh.{table} DROP CONSTRAINT {name}")
    c.execute(f"ALTER TABLE stowmesh.{table} ADD CONSTRAINT {name} {check}")
    return True


def upgrade_count(db):
    """An existing database: count with a check (Z81) — count_entry.check_qty/check_by/outcome/recount_location_id,
    modes check and not_found in count_entry_log, the setting count_check. Repeating changes nothing. Returns a list of changes."""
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
    """An existing database: returning an issued tag (Z82) — tables tag_issued and tag_return, the movement kind
    tag_return and its constraint. Repeating changes nothing. Returns a list of changes."""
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
    """An existing database: app_user.prefs — a person's own settings of the app (sounds, V-Z4/Z5).
    Repeating changes nothing. Returns a list of changes."""
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "app_user", "c": "prefs"}):
            typ = "NVARCHAR(2000) NULL" if db.dialect == MS else "VARCHAR(2000)"
            c.execute(f"ALTER TABLE stowmesh.app_user ADD prefs {typ}")
            done.append("app_user.prefs")
            if db.dialect == PG and c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                c.execute("GRANT SELECT (prefs) ON stowmesh.app_user TO stowmesh_read")
    return done


TRANSITIONS_PICK17 = (("parcel", "cancelled", "open"),)     # V-B5: the label of a cancelled parcel again


def upgrade_pick17(db):
    """An existing database: picking on the scanner (docs/decisions.md, ch. 6) (the label of a cancelled parcel again, V-B5; item names in other
    languages and photos, V-K6; pieces in a pack and a critical item, V-P1/V-P2; note of an order and a line, P1.2/P1.4; further codes, P3.3; shortage reason, P4.2; manual priority, P9.1; order parts, V-D1–V-D3; parcel check, V-C1).
    Repeating changes nothing. Returns a list of changes."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        for table in ("item_text", "item_image", "item_code", "short_reason"):
            if not c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
                if table == "item_code":                                        # P3.3: search by code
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
        for table, size in (("outbound_order", 4000), ("outbound_line", 1000)):        # P1.2, P1.4: note from the ERP
            if not c.scalar(HAS_COLUMN[db.dialect], {"t": table, "c": "note"}):
                c.execute(f"ALTER TABLE stowmesh.{table} ADD note {'NVARCHAR' if db.dialect == MS else 'VARCHAR'}({size})")
                done.append(f"{table}.note")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "outbound_line", "c": "short_reason"}):  # P4.2: shortage reason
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
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "zone", "c": "pick_area"}):     # V-D1: picking area
            c.execute(f"ALTER TABLE stowmesh.zone ADD pick_area {'NVARCHAR' if db.dialect == MS else 'VARCHAR'}(40)")
            body = re.search(r"CONSTRAINT zone_ck2 ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.zone ADD CONSTRAINT zone_ck2 {body}")
            done.append("zone.pick_area")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "order_part"}):                   # V-D2: order part
            c.execute(_statement(text, "CREATE TABLE stowmesh.order_part "))
            c.execute(_statement(text, "CREATE INDEX order_part_order "))
            done.append("order_part")
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.order_part TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute("GRANT SELECT ON stowmesh.order_part TO stowmesh_read")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "parcel", "c": "order_part_id"}):  # V-D3: parcel of a part
            c.execute("ALTER TABLE stowmesh.parcel ADD order_part_id BIGINT")
            body = re.search(r"CONSTRAINT parcel_order_part_id_fkey ([^\n]*?),?\n", text).group(1)
            c.execute(f"ALTER TABLE stowmesh.parcel ADD CONSTRAINT parcel_order_part_id_fkey {body}")
            done.append("parcel.order_part_id")
        if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", "pick_help_places"):   # V-D5
            done.append("setting.pick_help_places")
        if not c.scalar(HAS_TABLE[db.dialect], {"t": "parcel_check"}):                 # V-C1: parcel check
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
    """An existing database: the queue of new goods (Z86). Repeating changes nothing. Returns a list of changes."""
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
        # review v19 T14: a row processed by an older version without a place keeps none although its receipt put the goods
        # on a place — the row gets the place of its receipt movement
        fixed = c.execute("""UPDATE stowmesh.new_goods SET location_id = (
    SELECT MIN(CASE WHEN x.kind = 'tag' THEN x.parent_id ELSE x.id END) FROM stowmesh.stock_movement m
      JOIN stowmesh.inbound_line l ON l.id = m.inbound_line_id JOIN stowmesh.location x ON x.id = m.to_location_id
     WHERE l.order_id = new_goods.receipt_id AND m.item_id = new_goods.item_id AND m.kind = 'receipt')
 WHERE status = 'done' AND location_id IS NULL AND receipt_id IS NOT NULL""")
        if fixed:
            done.append(f"new_goods.location_id: {fixed}")
    return done


def upgrade_short_release(db):
    """An existing database: releasing an order shortened (Z87) — the setting short_release and the transition
    outbound_order short -> released. Repeating changes nothing. Returns a list of changes."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", "short_release"):
            done.append("setting.short_release")
        p = {"e": "outbound_order", "f": "short", "t": "released"}
        if not c.scalar("SELECT COUNT(*) FROM stowmesh.status_transition "
                        "WHERE entity = %(e)s AND from_status = %(f)s AND to_status = %(t)s", p):
            c.execute("INSERT INTO stowmesh.status_transition (entity, from_status, to_status) "
                      "VALUES (%(e)s, %(f)s, %(t)s)", p)
            done.append("outbound_order: short -> released")
    return done


def upgrade_putaway(db):
    """An existing database: suggested places of a move (Z91) — the table putaway_full; the setting receipt_location
    and no table putaway_cart (Z92: a cart is an ordinary location of a move); the setting foreign_tag_pattern (Z93); the setting label_sheet (Z94);
    the table putaway_reserve and the setting putaway_reserve_min (review v19 M3); putaway zones — the table
    putaway_zone_rule and the settings putaway_new_item, abc_days, abc_split (B1 variant 3); the settings
    offline_max_steps, offline_max_hours (B2 offline).
    Repeating changes nothing. Returns a list of changes."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        if c.scalar(HAS_TABLE[db.dialect], {"t": "putaway_cart"}):
            c.execute("DROP TABLE stowmesh.putaway_cart")
            done.append("-putaway_cart")
        for table in ("putaway_full", "putaway_reserve", "putaway_zone_rule"):            # Z91, review v19 M3, B1 var. 3
            if c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                continue
            c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
            done.append(table)
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "putaway_zone_rule", "c": "space_id"}):   # a rule to an area
            t = "stowmesh.putaway_zone_rule"
            c.execute(f"ALTER TABLE {t} ADD space_id INTEGER{' NULL' if db.dialect == MS else ''}")
            c.execute({PG: f"ALTER TABLE {t} ALTER COLUMN zone_id DROP NOT NULL",
                       MS: f"ALTER TABLE {t} ALTER COLUMN zone_id INTEGER NULL",
                       MY: f"ALTER TABLE {t} MODIFY zone_id INTEGER NULL"}[db.dialect])
            for name in ("putaway_zone_rule_target_check", "putaway_zone_rule_space_id_warehouse_id_fkey"):
                body = re.search(rf"CONSTRAINT {name} ([^\n]*?),?\r?\n", text).group(1)
                c.execute(f"ALTER TABLE {t} ADD CONSTRAINT {name} {body}")
            done.append("putaway_zone_rule.space_id")
        for name in ("receipt_location", "foreign_tag_pattern", "label_sheet", "putaway_reserve_min",  # Z92–Z94, M3
                     "putaway_new_item", "abc_days", "abc_split",                                     # B1 variant 3
                     "offline_max_steps", "offline_max_hours"):                                       # B2 offline
            if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", name):
                done.append(f"setting.{name}")
    return done


HAS_SEQUENCE = {
    PG: "SELECT COUNT(*) FROM information_schema.sequences WHERE sequence_schema = 'stowmesh' AND sequence_name = %(t)s",
    MS: "SELECT COUNT(*) FROM sys.sequences WHERE object_id = OBJECT_ID('stowmesh.' + %(t)s)",
    MY: "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = %(t)s",
}
LABEL_TABLES = (("printer", ()), ("label_template", ()), ("print_job", ("print_job_status", "print_job_order")),
                ("parcel_label", ("parcel_label_order",)), ("carrier", ()),
                ("carrier_request", ("carrier_request_status", "carrier_request_order")))


def upgrade_labels(db):
    """An existing database: printing labels from the server (Z88) — tables printer, label_template, print_job,
    parcel_label, the sequence sscc_seq and the settings sscc_prefix, release_labels, label_printer; carriers (Z89) —
    tables carrier, carrier_request, parcel.carrier_code and the print job kind carrier.
    Repeating changes nothing. Returns a list of changes."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_SEQUENCE[db.dialect], {"t": "sscc_seq"}):
            c.execute(_statement(text, "CREATE SEQUENCE stowmesh.sscc_seq"))
            done.append("sscc_seq")
        for table, indexes in LABEL_TABLES:
            if c.scalar(HAS_TABLE[db.dialect], {"t": table}):
                continue
            c.execute(_statement(text, f"CREATE TABLE stowmesh.{table} "))
            for name in indexes:
                c.execute(_statement(text, f"CREATE INDEX {name} "))
            done.append(table)
            if db.dialect == PG:
                if c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
                    c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON stowmesh.{table} TO stowmesh_app")
                if c.scalar(HAS_ROLE, {"r": "stowmesh_read"}):
                    c.execute(f"GRANT SELECT ON stowmesh.{table} TO stowmesh_read")
        if db.dialect == PG and "sscc_seq" in done and c.scalar(HAS_ROLE, {"r": "stowmesh_app"}):
            c.execute("GRANT USAGE ON SEQUENCE stowmesh.sscc_seq TO stowmesh_app")
        for name in ("sscc_prefix", "release_labels", "label_printer"):
            if _widen_check(c, db.dialect, text, "setting", "setting_ck1", "name", name):
                done.append(f"setting.{name}")
        if _widen_check(c, db.dialect, text, "print_job", "print_job_kind_check", "kind", "carrier"):
            done.append("print_job.kind")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "parcel", "c": "carrier_code"}):
            c.execute(f"ALTER TABLE stowmesh.parcel ADD carrier_code {'NVARCHAR(20) NULL' if db.dialect == MS else 'VARCHAR(20)'}")
            done.append("parcel.carrier_code")
    return done


def upgrade_erp_versions(db):
    """An existing database: the applied version of an item message on its binding erp_item_ref (review v17 V1).
    Repeating changes nothing. Returns a list of changes."""
    done = []
    with db.begin() as c:
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "erp_item_ref", "c": "erp_version"}):
            c.execute(f"ALTER TABLE stowmesh.erp_item_ref ADD erp_version {'INTEGER NULL' if db.dialect == MS else 'INTEGER'}")
            done.append("erp_item_ref.erp_version")
    return done


def upgrade_dispatch_queue(db):
    """An existing database: who took a print job or a carrier request and when (claimed_at, claimed_by), and the
    handover list a shipped parcel is on (parcel.handover_request_id, filled from the lists made so far) — review v18;
    the resolution a print job was made in (print_job.dpi, AI review v19 S8; NULL = before, 203 dpi) and the one print
    the number runs of new tags belong to (tag_print.batch_id, S10; NULL = a run before, a print of its own).
    Repeating changes nothing. Returns a list of changes."""
    ts = {PG: "TIMESTAMP WITH TIME ZONE", MS: "DATETIMEOFFSET NULL", MY: "DATETIME(6)"}[db.dialect]
    vc = "NVARCHAR(100) NULL" if db.dialect == MS else "VARCHAR(100)"
    done = []
    with db.begin() as c:
        for table in ("print_job", "carrier_request"):
            for col, kind in (("claimed_at", ts), ("claimed_by", vc)):
                if not c.scalar(HAS_COLUMN[db.dialect], {"t": table, "c": col}):
                    c.execute(f"ALTER TABLE stowmesh.{table} ADD {col} {kind}")
                    done.append(f"{table}.{col}")
        for table, col, kind in (("print_job", "dpi", "INTEGER"),          # AI review v19 S8
                                 ("tag_print", "batch_id", "BIGINT")):     # AI review v19 S10
            if not c.scalar(HAS_COLUMN[db.dialect], {"t": table, "c": col}):
                c.execute(f"ALTER TABLE stowmesh.{table} ADD {col} {kind}{' NULL' if db.dialect == MS else ''}")
                done.append(f"{table}.{col}")
        if not c.scalar(HAS_COLUMN[db.dialect], {"t": "parcel", "c": "handover_request_id"}):
            c.execute(f"ALTER TABLE stowmesh.parcel ADD handover_request_id {'BIGINT NULL' if db.dialect == MS else 'BIGINT'}")
            done.append("parcel.handover_request_id")
            # a list that did not fail first, a failed one only for parcels on no other list
            for r in c.all("SELECT id, parcels FROM stowmesh.carrier_request WHERE action = 'close_day' "
                           "ORDER BY CASE WHEN status = 'failed' THEN 1 ELSE 0 END, id"):
                for pid in json.loads(r.parcels):
                    c.execute("UPDATE stowmesh.parcel SET handover_request_id = %(r)s WHERE id = %(p)s "
                              "AND handover_request_id IS NULL", {"r": r.id, "p": pid})
    return done


def install(db, roles=True):
    """Creates the schema in an empty database (tables, immutability, views, grants, state transitions).

    roles=False (PostgreSQL only): without the roles stowmesh_app/stowmesh_read — for hosting where the database owner must not
    create roles (without CREATEROLE). The API then runs under the owner; immutability of movements and history is guarded by triggers.
    MariaDB never creates roles (hosting does not allow it to the database owner) — it always behaves as roles=False.
    MariaDB executes every CREATE/ALTER at once (without a transaction): on an error the database stays half done — drop it and start again."""
    text = FILES[db.dialect].read_text(encoding="utf-8")
    if not roles:
        if db.dialect == MS:
            raise ValueError("roles=False is only for PostgreSQL (on SQL Server the database owner creates roles)")
        if db.dialect == PG:
            text = without_roles(text)
    with db.begin() as conn:
        if db.dialect == MS:
            require_rcsi(conn)
        elif db.dialect == MY:
            require_mariadb(conn)
        conn.script(text)
