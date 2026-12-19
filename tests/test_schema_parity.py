"""All three schemas are written by hand (design/schema.pg.sql, schema.mssql.sql, schema.mariadb.sql). After install
the catalogs are compared: tables, views, columns (type, length, NULL), constraints by name and kind, indexes, state
transitions, immutability. Any difference = a change made in only one file."""
import re

import pytest

from stowmesh.db import MS, MY, PG
from stowmesh.ddl import FILES, install
from tests.dbs import fresh_db

SCHEMA = "stowmesh"
# MariaDB: CHECK must not use an AUTO_INCREMENT column — trigger <constraint name>_insert/_update guards it instead
MY_CHECK_TRIGGER = re.compile(r"^(\w+_ck\d+)_(insert|update)$")


def _type(dialect, r):
    """Column type into a common form (PG, SQL Server and MariaDB name it differently)."""
    t = r.data_type.lower()
    same = {"smallint": "int16", "integer": "int32", "int": "int32", "bigint": "int64", "date": "date",
            "boolean": "bool", "bit": "bool", "tinyint": "bool", "uuid": "uuid", "uniqueidentifier": "uuid",
            "timestamp with time zone": "timestamptz", "datetimeoffset": "timestamptz", "datetime": "timestamptz",
            "jsonb": "text_or_json", "longtext": "text_or_json",
            "bytea": "binary", "varbinary": "binary", "longblob": "binary"}
    if t in same:
        return same[t]
    if t in ("numeric", "decimal"):
        return f"numeric({r.numeric_precision},{r.numeric_scale})"
    if t in ("character", "char", "nchar"):
        return f"char({r.character_maximum_length})"
    if t in ("character varying", "nvarchar", "varchar", "text"):
        n = r.character_maximum_length
        if dialect == MS and t == "nvarchar" and n == -1:
            return "text_or_json"
        return "text_or_json" if n is None else f"varchar({n})"
    return t


def catalog(db):
    my = db.dialect == MY
    # MariaDB: schema = database (the name is set by hosting)
    where = "table_schema = DATABASE()" if my else "table_schema = %(s)s"
    with db.connect() as c:
        p = None if my else {"s": SCHEMA}
        # MariaDB shows sequences (wave_no_seq, tag_code_seq) among tables
        all_tables = c.all(f"SELECT table_name, table_type FROM information_schema.tables WHERE {where}", p)
        sequences = {r.table_name for r in all_tables if r.table_type == "SEQUENCE"}
        tables = {(r.table_name, r.table_type) for r in all_tables if r.table_name not in sequences}
        views = {t for t, kind in tables if kind == "VIEW"}
        cols = {}
        # MariaDB: generated invisible columns replace PG partial unique indexes — not part of the model
        gen = " AND is_generated = 'NEVER'" if my else ""
        for r in c.all("SELECT table_name, column_name, data_type, character_maximum_length, numeric_precision, "
                       f"numeric_scale, is_nullable FROM information_schema.columns WHERE {where}{gen}", p):
            if r.table_name in sequences:
                continue
            # views: each database derives the type of a computed column differently — only the name is compared
            cols[(r.table_name, r.column_name)] = (
                "view" if r.table_name in views else (_type(db.dialect, r), r.is_nullable))
        # *_not_null: PG shows NOT NULL as CHECK; *_json: SQL Server has no JSON type, CHECK ISJSON guards it
        cons = {(r.table_name, r.constraint_name, r.constraint_type) for r in c.all(
            "SELECT table_name, constraint_name, constraint_type FROM information_schema.table_constraints "
            f"WHERE {where.replace('table_schema', 'constraint_schema')}", p)
            if not r.constraint_name.endswith(("_not_null", "_json"))}
        if my:
            # the primary key in MariaDB is always called PRIMARY; CREATE UNIQUE INDEX looks like a UNIQUE constraint
            unique_idx = set(re.findall(r"^CREATE UNIQUE INDEX (\w+)", FILES[MY].read_text(encoding="utf-8"), re.M))
            cons = {(t, f"{t}_pkey" if k == "PRIMARY KEY" else n, k) for t, n, k in cons if n not in unique_idx}
            idx = c.all("SELECT DISTINCT table_name AS t, index_name AS i FROM information_schema.statistics "
                        f"WHERE {where} AND index_name <> 'PRIMARY'")
            trig = []
            for r in c.all("SELECT trigger_name, event_object_table FROM information_schema.triggers "
                           "WHERE trigger_schema = DATABASE()"):
                m = MY_CHECK_TRIGGER.match(r.trigger_name)
                if m:
                    cons.add((r.event_object_table, m.group(1), "CHECK"))
                else:
                    trig.append(r.event_object_table)
        elif db.dialect == PG:
            idx = c.all("SELECT tablename AS t, indexname AS i FROM pg_indexes WHERE schemaname = %(s)s", p)
            trig = c.column("SELECT DISTINCT event_object_table FROM information_schema.triggers "
                            "WHERE trigger_schema = %(s)s", p)
        else:
            idx = c.all("SELECT o.name AS t, i.name AS i FROM sys.indexes i JOIN sys.objects o ON o.object_id = "
                        "i.object_id WHERE SCHEMA_NAME(o.schema_id) = %(s)s AND i.name IS NOT NULL", p)
            trig = c.column("SELECT DISTINCT OBJECT_NAME(parent_id) FROM sys.triggers WHERE parent_class = 1")
        con_names = {n for _, n, _ in cons}
        indexes = {(r.t, r.i) for r in idx if r.i not in con_names}
        transitions = {(r.entity, r.from_status, r.to_status) for r in c.all(
            f"SELECT entity, from_status, to_status FROM {SCHEMA}.status_transition")}
    return dict(tables=tables, columns=cols, constraints=cons, indexes=indexes, immutable=set(trig),
                transitions=transitions)


@pytest.fixture(scope="module")
def catalogs():
    """Catalog of a dialect, made on first use — a run with only some servers (sql-server-2017 CI) needs only those."""
    out = {}

    def get(d):
        if d not in out:
            db = fresh_db(d, db="sm_parity")
            install(db)
            out[d] = catalog(db)
            db.close()
        return out[d]
    return get


@pytest.mark.parametrize("other", [MS, MY])
@pytest.mark.parametrize("part", ["tables", "columns", "constraints", "indexes", "immutable", "transitions"])
def test_same_schema(catalogs, part, other):
    pg, ot = catalogs(PG)[part], catalogs(other)[part]
    if isinstance(pg, dict):
        diff = {k: (pg.get(k), ot.get(k)) for k in pg.keys() | ot.keys() if pg.get(k) != ot.get(k)}
    else:
        diff = {"only_pg": sorted(pg - ot), f"only_{other}": sorted(ot - pg)} if pg != ot else {}
    assert not diff, diff
    assert pg and ot, f"{part}: prázdny katalóg"
