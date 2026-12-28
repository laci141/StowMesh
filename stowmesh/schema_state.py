"""Is the database at the version of this code? (review v20 A11, A27)

The schema file of the database (design/schema.*.sql) is compared with what the database has: columns, values allowed by
the constraints "column IN (...)", indexes and state transitions - what the code needs to run. missing() names what lacks;
`serve` then refuses to start and GET /v1/health answers 503. upgrade_all() runs every upgrade of ddl.py and complete()
adds what is still missing, constraints and indexes too - MariaDB commits every ALTER at once, so an interrupted upgrade
leaves a part of it.
"""
import re

from . import ddl
from .db import MS, MY, PG

_TABLE = re.compile(r"^CREATE TABLE stowmesh\.(\w+) \(\n(.*?)\n\)", re.M | re.S)
_INDEX = re.compile(r"^CREATE (?:UNIQUE )?INDEX (\w+)\s+ON stowmesh\.(\w+)", re.M)
_IN = re.compile(r"CHECK \(\w+ IN \(([^)]*)\)\)")
_TRANSITION = re.compile(r"\(N?'(\w+)', N?'([\w*]+)', N?'(\w+)'\)")

COLUMNS = {
    PG: "SELECT r.relname AS t, a.attname AS c FROM pg_attribute a JOIN pg_class r ON r.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = r.relnamespace WHERE n.nspname = 'stowmesh' AND r.relkind IN ('r', 'p') "
        "AND a.attnum > 0 AND NOT a.attisdropped",
    MS: "SELECT t.name AS t, c.name AS c FROM sys.columns c JOIN sys.tables t ON t.object_id = c.object_id "
        "WHERE t.schema_id = SCHEMA_ID('stowmesh')",
    MY: "SELECT table_name AS t, column_name AS c FROM information_schema.columns WHERE table_schema = DATABASE()",
}
CHECKS = {
    PG: "SELECT k.conname AS k, pg_get_constraintdef(k.oid) AS d FROM pg_constraint k "
        "JOIN pg_namespace n ON n.oid = k.connamespace WHERE n.nspname = 'stowmesh' AND k.contype = 'c'",
    MS: "SELECT name AS k, definition AS d FROM sys.check_constraints WHERE schema_id = SCHEMA_ID('stowmesh')",
    MY: "SELECT constraint_name AS k, check_clause AS d FROM information_schema.check_constraints "
        "WHERE constraint_schema = DATABASE()",
}
CONSTRAINTS = {
    PG: "SELECT k.conname FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace WHERE n.nspname = 'stowmesh'",
    MS: "SELECT name FROM sys.objects WHERE schema_id = SCHEMA_ID('stowmesh') AND type IN ('C', 'F', 'PK', 'UQ')",
    MY: "SELECT constraint_name FROM information_schema.table_constraints WHERE table_schema = DATABASE()",
}
INDEXES = {
    PG: "SELECT indexname FROM pg_indexes WHERE schemaname = 'stowmesh'",
    MS: "SELECT i.name FROM sys.indexes i JOIN sys.tables t ON t.object_id = i.object_id "
        "WHERE t.schema_id = SCHEMA_ID('stowmesh') AND i.name IS NOT NULL",
    MY: "SELECT DISTINCT index_name FROM information_schema.statistics WHERE table_schema = DATABASE()",
}


def _parts(body):
    """The columns and constraints of a CREATE TABLE, each on one line without the comma at its end."""
    out = []
    for line in body.split("\n"):
        line = re.sub(r"\s+-- .*$", "", line)
        if not line.strip() or line.strip().startswith("--"):
            continue
        if re.match(r" {4}\w", line):
            out.append(line.strip())
        else:                                                   # a constraint written on more lines
            out[-1] += " " + line.strip()
    return [x.rstrip(",") for x in out]


def read_schema(dialect):
    """(text, {table: ({column: definition}, {constraint: body})}, {index: table}, {(entity, from, to)}) of the file."""
    text = ddl.FILES[dialect].read_text(encoding="utf-8")
    tables = {}
    for name, body in _TABLE.findall(text):
        cols, cons = {}, {}
        for part in _parts(body):
            first, rest = part.split(None, 1)
            if first == "CONSTRAINT":
                k, what = rest.split(None, 1)
                cons[k] = what
            elif first.islower():
                cols[first] = rest
                m = re.search(r"CONSTRAINT (\w+) (CHECK \(.*\))$", rest)
                if m:
                    cons[m.group(1)] = m.group(2)
        tables[name] = (cols, cons)
    moves = set()
    for m in re.finditer(r"INSERT INTO stowmesh\.status_transition .*?(?:;\s*$|^GO\s*$)", text, re.M | re.S):
        moves |= set(_TRANSITION.findall(m.group(0)))
    return text, tables, dict(_INDEX.findall(text)), moves


def _columns(c):
    have = {}
    for r in c.all(COLUMNS[c.dialect]):
        have.setdefault(r.t, set()).add(r.c)
    return have


def _moves(c):
    return {(r.entity, r.from_status, r.to_status)
            for r in c.all("SELECT entity, from_status, to_status FROM stowmesh.status_transition")}


def missing(db):
    """What the database lacks for this code: names for the log, [] = up to date."""
    _, tables, indexes, moves = read_schema(db.dialect)
    out = []
    with db.connect() as c:
        have = _columns(c)
        checks = {r.k: r.d for r in c.all(CHECKS[db.dialect])}
        for t, (cols, cons) in tables.items():
            if t not in have:
                out.append(t)
                continue
            out += [f"{t}.{x}" for x in cols if x not in have[t]]
            for k, body in cons.items():
                m = _IN.fullmatch(body)
                if m and checks.get(k):              # SQL Server hides the text from a user without VIEW DEFINITION
                    out += [f"{k}: {v}" for v in re.findall(r"'([^']*)'", m.group(1)) if f"'{v}'" not in checks[k]]
        there = set(c.column(INDEXES[db.dialect]))           # without them the server runs, but slowly (review v22 A18)
        out += [name for name, t in indexes.items() if t in have and name not in there]
        if "status_transition" in have:
            out += [f"{e}: {f} -> {t}" for e, f, t in sorted(moves - _moves(c))]
    return out


def complete(db):
    """Adds the columns, constraints, indexes and state transitions an interrupted upgrade left out. Returns their names."""
    text, tables, indexes, moves = read_schema(db.dialect)
    done = []
    with db.begin() as c:
        have = _columns(c)
        for t, (cols, _) in tables.items():
            for col in [x for x in cols if t in have and x not in have[t]]:
                c.execute(f"ALTER TABLE stowmesh.{t} ADD {col} {cols[col]}")
                done.append(f"{t}.{col}")
        named = set(c.column(CONSTRAINTS[db.dialect]))
        for t, (_, cons) in tables.items():
            for k in [x for x in cons if t in have and x not in named and not cons[x].startswith("PRIMARY KEY")]:
                c.execute(f"ALTER TABLE stowmesh.{t} ADD CONSTRAINT {k} {cons[k]}")
                done.append(k)
        there = set(c.column(INDEXES[db.dialect]))
        for name, t in indexes.items():
            if t in have and name not in there:
                c.execute(ddl._statement(text, re.search(rf"CREATE (?:UNIQUE )?INDEX {name}\b", text).group(0)))
                done.append(name)
        for e, f, t in sorted(moves - _moves(c)):
            c.execute("INSERT INTO stowmesh.status_transition (entity, from_status, to_status) "
                      "VALUES (%(e)s, %(f)s, %(t)s)", {"e": e, "f": f, "t": t})
            done.append(f"{e}: {f} -> {t}")
    return done


UPGRADES = (ddl.upgrade_roles, ddl.upgrade_count, ddl.upgrade_tag_return, ddl.upgrade_prefs, ddl.upgrade_pick17,
            ddl.upgrade_new_goods, ddl.upgrade_short_release, ddl.upgrade_labels, ddl.upgrade_erp_versions,
            ddl.upgrade_dispatch_queue, ddl.upgrade_putaway, ddl.upgrade_web)


def upgrade_all(db):
    """The one command after installing newer code (python -m stowmesh.api upgrade). Repeating changes nothing."""
    done = []
    for fn in UPGRADES:
        done += fn(db)
    return done + complete(db)
