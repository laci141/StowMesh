"""Direct access to the database — without an ORM and without generating SQL.

What is written in the code goes to the database. The drivers (psycopg2, pymssql) use the same notation of
parameters %(name)s, so the same statement text works on PostgreSQL and SQL Server; where the databases
differ (lock, returning the id, time), both versions are written in the code side by side. On SQL Server a statement
with parameters is wrapped in sp_executesql (real parameters instead of values put into the text — one plan for all values).

MariaDB (PyMySQL, the same parameter notation): a schema is a database there, so "stowmesh." in the statement text is
replaced by the name of the database of the connection (on hosting the provider decides it). Time is stored in UTC (the session
has time_zone +00:00): a parameter with a time zone is converted to UTC, a time from a result gets tzinfo UTC — as on PG
and SQL Server. The session runs in READ COMMITTED (like PG and SQL Server with READ_COMMITTED_SNAPSHOT).

STOWMESH_SQL_LOG=1 prints every statement with its parameters to stderr (logger "stowmesh.sql").

Connections are not opened anew for every transaction: Database holds a pool of open connections, connect()
and begin() borrow a connection and at the end return it clean (without a transaction in progress).
"""
import datetime
import logging
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal

import psycopg2
import psycopg2.extensions
import psycopg2.extras
import pymssql
import pymysql
import pymysql.constants
import pymysql.err
from pymssql import _mssql

PG, MS, MY = "postgresql", "mssql", "mariadb"

log = logging.getLogger("stowmesh.sql")
if os.environ.get("STOWMESH_SQL_LOG") == "1":
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False
else:                           # a program that logs at INFO (serve) gets no statements unless asked
    log.setLevel(logging.WARNING)

psycopg2.extras.register_uuid()


class DatabaseError(Exception):
    """An error from the database; the original exception of the driver is in .orig (pgcode / SQL Server error number)."""

    def __init__(self, orig):
        super().__init__(str(orig))
        self.orig = orig


class IntegrityError(DatabaseError):
    """The database refused a write: foreign key, uniqueness or CHECK."""


class Unavailable(DatabaseError):
    """The connection to the database cannot be made or dropped (a restart of the database, the network). Nothing was
    decided: the transaction was rolled back, or — when the answer to COMMIT got lost — it may be written; the same
    step sent again finds out (review v20 A6)."""


class Overloaded(Exception):
    """All connections of the pool were taken longer than pool_timeout allows."""


_INTEGRITY = (psycopg2.IntegrityError, pymssql.IntegrityError, pymysql.err.IntegrityError)
_DRIVER_ERRORS = (psycopg2.Error, pymssql.Error, pymysql.err.MySQLError)
# MariaDB: PyMySQL does not report a violated CHECK (4025) as IntegrityError — on PG and SQL Server it is a violated constraint
_MY_INTEGRITY = (4025, 3819)


def _codes(err):
    """(PG code, SQL Server error number, MariaDB error number) — only the one of the database that reported the error is filled."""
    o = getattr(err, "orig", None)
    args = getattr(o, "args", ())
    num = args[0] if args and isinstance(args[0], int) else None
    if isinstance(o, pymysql.err.MySQLError):
        return None, None, num
    return getattr(o, "pgcode", None), num, None


# SQL Server: DB-Library (connection failed, dead, timed out) and the server going down
_MS_LOST = (20002, 20003, 20004, 20006, 20009, 20047, 596, 6005)
# MariaDB: cannot connect, gone away, lost during a query, server shutting down, connection killed
_MY_LOST = (0, 2002, 2003, 2006, 2013, 2055, 1053, 1927)


def _is_lost(raw, dialect, e):
    """The driver's error e means the connection is gone, not that the database refused the statement."""
    pg, ms, my = _codes(DatabaseError(e))
    if dialect == PG:
        return bool(raw.closed) or (pg or "")[:2] == "08" or pg in ("57P01", "57P02", "57P03")
    if dialect == MY:
        return my in _MY_LOST or not raw.open
    if ms in _MS_LOST:
        return True
    try:
        return not raw._conn.connected
    except Exception:  # noqa: BLE001 — a closed pymssql connection has no inner connection any more
        return True


def is_retryable(err):
    """Z14 (N16): deadlock, serialization failure and unique violation (concurrent creation of a row) —
    the whole transaction is repeated in a new transaction (PostgreSQL cancels the whole transaction after an error, SQL Server only the statement)."""
    pg, ms, my = _codes(err)
    if pg is not None:
        return pg in ("40P01", "40001", "23505")
    if my is not None:
        return my in (1213, 1020, 1062)         # 1020 = the row changed since it was read (like PG 40001)
    return ms in (1205, 3960, 2601, 2627)       # 3960 = conflict under SNAPSHOT (like PG 40001)


def is_unique_violation(err):
    pg, ms, my = _codes(err)
    return pg == "23505" or ms in (2601, 2627) or my == 1062


# SQL Server: CHECK/foreign key, NULL, too long text, overflow and conversion of a number or date
_MS_DATA = (547, 515, 2628, 8152, 8115, 220, 232, 8114, 245, 241, 242, 517)
# MariaDB: NULL, too long text, out of range, bad value or date, truncated data, CHECK, foreign key, division by zero
_MY_DATA = (1048, 1406, 1264, 1690, 1366, 1292, 1265, 1411, 4025, 3819, 1451, 1452, 1216, 1217, 1365)


def is_data_error(err):
    """A permanent data error (violated constraint, bad type, too long value) — repeating does not help.
    A unique violation does not belong here: it may be a race (is_retryable)."""
    pg, ms, my = _codes(err)
    if pg is not None:
        return pg[:2] in ("22", "23") and pg != "23505"
    if my is not None:
        return my in _MY_DATA
    return ms in _MS_DATA


_PLACEHOLDER = re.compile(r"%\((\w+)\)s|%%")
MS_MAX_PARAMS = 2000


def _ms_type(v):
    """Parameter type for sp_executesql; None = the value goes into the text as before (NULL, bytes)."""
    if isinstance(v, bool):
        return "BIT"
    if isinstance(v, int):
        return "BIGINT"
    if isinstance(v, Decimal):
        return "DECIMAL(28,6)"
    if isinstance(v, float):
        return "FLOAT"
    if isinstance(v, str):
        return "NVARCHAR(4000)" if len(v) <= 4000 else "NVARCHAR(MAX)"
    if isinstance(v, datetime.datetime):
        return "DATETIMEOFFSET"
    if isinstance(v, datetime.date):
        return "DATE"
    if isinstance(v, uuid.UUID):
        return "UNIQUEIDENTIFIER"
    return None


def _ms_parameterized(sql, params):
    """pymssql puts parameter values straight into the statement text, so SQL Server gets a different text every time,
    compiles a new plan and fills the plan cache. The statement is therefore sent through sp_executesql with real parameters:
    the text and plan are the same for all values and fixed values in the text (qty > 0) stay fixed, so partial
    indexes work (unlike PARAMETERIZATION FORCED). Values are given the way pymssql would give them."""
    decl, args = {}, {}

    def sub(m):
        name = m.group(1)
        if name is None:
            return "%"
        v = params[name]
        t = _ms_type(v)
        if t is None:
            return _quote(v)
        if name not in decl:
            decl[name] = t
            args[name] = _quote(v)
        return "@" + name

    inner = _PLACEHOLDER.sub(sub, sql)
    if not decl:
        return inner, None
    if len(decl) > MS_MAX_PARAMS:
        # U17: SQL Server takes at most 2,100 parameters (a long IN list) — the values go into the text as with pymssql
        return _PLACEHOLDER.sub(lambda m: "%" if m.group(1) is None else _quote(params[m.group(1)]), sql), None
    text = ("EXEC sp_executesql N'" + inner.replace("'", "''") + "', N'"
            + ", ".join(f"@{n} {t}" for n, t in decl.items()) + "', "
            + ", ".join(f"@{n} = {a}" for n, a in args.items()))
    return text, None


def _quote(v):
    # time by own text: pymssql with UTC and without tzinfo cuts off microseconds (and the offset) and from tzname() of another tzinfo
    # (e.g. from pydantic) makes a bad offset; the parameter is DATETIMEOFFSET, a time without tzinfo = UTC as before
    if isinstance(v, datetime.datetime):
        return "'" + v.isoformat(sep=" ") + "'"
    return _mssql.quote_simple_value(v).decode()


# MariaDB session: time in UTC, strict types (an error instead of truncation), "x" = a name as on PG and SQL Server, || = text
# concatenation as on PG, READ COMMITTED like PG and SQL Server with READ_COMMITTED_SNAPSHOT
MY_SESSION = ("SET time_zone = '+00:00', sql_mode = 'ANSI_QUOTES,PIPES_AS_CONCAT,STRICT_ALL_TABLES,NO_ZERO_DATE,"
              "NO_ZERO_IN_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION', tx_isolation = 'READ-COMMITTED'")
_MY_SCHEMA = re.compile(r"\bstowmesh\.")
_UTC = datetime.timezone.utc


def _my_param(v):
    """PyMySQL writes a time regardless of tzinfo (as local time) — it is converted to UTC; a time without tzinfo = UTC."""
    if isinstance(v, datetime.datetime) and v.tzinfo is not None:
        return v.astimezone(_UTC).replace(tzinfo=None)
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def _my_value(v):
    return v.replace(tzinfo=_UTC) if type(v) is datetime.datetime else v


def _my_bool(v):
    return v if v is None else bool(v)


def _my_uuid(v):
    return v if v is None else uuid.UUID(v)


_MY_TINY, _MY_CHAR = pymysql.constants.FIELD_TYPE.TINY, pymysql.constants.FIELD_TYPE.STRING
_MY_DECIMAL = pymysql.constants.FIELD_TYPE.NEWDECIMAL
_MY_UUID_LEN = 36 * 4          # the UUID type comes as a fixed text of 36 utf8mb4 characters (CHAR(36) is not in the schema)


def _my_int(v):
    return v if v is None else int(v)


def _my_converters(description):
    """MariaDB: BOOLEAN is TINYINT(1) and UUID comes as text — converted to bool and uuid.UUID as on PG and SQL Server.
    A computed column (CASE … THEN 1) is another numeric type and stays a number as on PG. SUM of whole numbers returns DECIMAL
    without decimals (PG and SQL Server a whole number) — the schema has no such column, so it goes to int."""
    return [_my_bool if d[1] == _MY_TINY and d[3] == 1 else _my_uuid if d[1] == _MY_CHAR and d[3] == _MY_UUID_LEN
            else _my_int if d[1] == _MY_DECIMAL and d[5] == 0 else _my_value for d in description]


def _my_text(sql, schema):
    return sql if schema == "stowmesh" else _MY_SCHEMA.sub(f"`{schema}`.", sql)


def my_statements(text):
    """A script for MariaDB by statements: a statement ends with the delimiter at the end of a line (by default ";"), a line
    DELIMITER xx changes the delimiter (trigger bodies) — the same notation as for the mariadb client."""
    def code(lines):
        return any(x.strip() and not x.strip().startswith("--") for x in lines)

    out, cur, delim = [], [], ";"
    for line in text.splitlines():
        s = line.strip()
        if not code(cur) and s.upper().startswith("DELIMITER "):
            delim = s.split(None, 1)[1]
            cur = []
            continue
        cur.append(line)
        if s.endswith(delim) and not s.startswith("--"):
            if code(cur):
                out.append("\n".join(cur).rstrip()[:-len(delim)].strip())
            cur = []
    if code(cur):
        out.append("\n".join(cur).strip())
    return out


class Row(dict):
    """A result row: r["qty"] and r.qty."""

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class Conn:
    """One connection. execute/all/one/scalar send the statement text unchanged (SQL Server: in sp_executesql)."""

    def __init__(self, raw, dialect, schema="stowmesh"):
        self.raw = raw
        self.dialect = dialect
        self.schema = schema        # MariaDB: the database with the tables "stowmesh."
        self.discarded = False

    def discard(self):
        """At the end of the block close the connection, do not return it to the pool — called by whoever changed a session
        setting (e.g. EXECUTE AS) that would otherwise stay for the next user of the connection."""
        self.discarded = True

    def _run(self, sql, params, fetch):
        """Executes a statement and reads the result. Driver errors are translated when reading the result too — SQL Server
        reports a deadlock (1205) often only in fetchall, and without the translation run() would not repeat it."""
        if log.isEnabledFor(logging.INFO):
            log.info("[%s] %s | %r", self.dialect, " ".join(sql.split()), params)
        cur = self.raw.cursor()
        try:
            if self.dialect == MS and isinstance(params, dict) and params:
                sql, params = _ms_parameterized(sql, params)
            elif self.dialect == MY:
                sql = _my_text(sql, self.schema)
                if isinstance(params, dict):
                    params = {k: _my_param(v) for k, v in params.items()}
            if params is None:
                # pymssql takes params=None as one parameter with value NULL: '%d' in the text would be rewritten to NULL
                cur.execute(sql)
            else:
                cur.execute(sql, params)
            return fetch(cur)
        except _INTEGRITY as e:
            raise IntegrityError(e) from e
        except _DRIVER_ERRORS as e:
            if self.dialect == MY and _codes(DatabaseError(e))[2] in _MY_INTEGRITY:
                raise IntegrityError(e) from e
            raise self._error(e) from e
        finally:
            _close_quietly(cur)

    def _rows(self, cur):
        rows = cur.fetchall()
        if self.dialect == MY:
            conv = _my_converters(cur.description)
            rows = [tuple(f(v) for f, v in zip(conv, r)) for r in rows]
        return rows

    def execute(self, sql, params=None):
        """A statement without a result; returns the number of affected rows."""
        return self._run(sql, params, lambda cur: cur.rowcount)

    def executemany(self, sql, seq):
        for params in seq:
            self.execute(sql, params)

    def all(self, sql, params=None):
        def fetch(cur):
            names = [d[0] for d in cur.description]
            return [Row(zip(names, r)) for r in self._rows(cur)]
        return self._run(sql, params, fetch)

    def one(self, sql, params=None):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql, params=None):
        """The first column of the first row (any further rows are read to the end so that the connection stays clean)."""
        def fetch(cur):
            rows = self._rows(cur)
            return rows[0][0] if rows else None
        return self._run(sql, params, fetch)

    def column(self, sql, params=None):
        return self._run(sql, params, lambda cur: [r[0] for r in self._rows(cur)])

    def script(self, text):
        """More statements at once (schema installation). SQL Server: batches separated by a GO line; MariaDB: my_statements."""
        if self.dialect == PG:
            self.execute(text)
            return
        if self.dialect == MY:
            for stmt in my_statements(text):
                self.execute(stmt)
            return
        batch = []
        for line in text.splitlines():
            if line.strip().upper() == "GO":
                if "".join(batch).strip():
                    self.execute("\n".join(batch))
                batch = []
            else:
                batch.append(line)
        if "".join(batch).strip():
            self.execute("\n".join(batch))

    def commit(self):
        try:
            self.raw.commit()
        except _INTEGRITY as e:
            raise IntegrityError(e) from e
        except _DRIVER_ERRORS as e:
            raise self._error(e) from e

    def _error(self, e):
        return (Unavailable if _is_lost(self.raw, self.dialect, e) else DatabaseError)(e)

    def rollback(self):
        self.raw.rollback()


class Database:
    """Where to connect and the pool of open connections to this database.

    connect() and begin() borrow a connection from the pool and at the end return it clean (rollback). At most
    pool_size connections are open at once; when all are borrowed, the next one waits at most pool_timeout seconds, then Overloaded.
    A connection that cannot be rolled back after an error (a dropped connection) is discarded; a connection idle longer than
    idle_check seconds is checked with SELECT 1 before it is borrowed. connect(autocommit=True) (database administration)
    opens a separate connection outside the pool.
    """

    def __init__(self, dialect, *, host, port, user, password, dbname, pool_size=20, pool_timeout=5.0,
                 idle_check=30.0):
        if dialect not in (PG, MS, MY):
            raise ValueError(dialect)
        self.dialect = dialect
        self.params = dict(host=host, port=int(port), user=user, password=password, dbname=dbname)
        self.pool_size, self.pool_timeout, self.idle_check = pool_size, pool_timeout, idle_check
        self.opened = 0          # how many connections the pool has opened so far
        self._idle = []          # free connections: (connection, time returned)
        self._open = 0           # open connections of the pool (free and borrowed)
        self._cond = threading.Condition()
        self._closed = False

    def with_db(self, dbname):
        return Database(self.dialect, **{**self.params, "dbname": dbname}, pool_size=self.pool_size,
                        pool_timeout=self.pool_timeout, idle_check=self.idle_check)

    def raw_connect(self, autocommit=False):
        p = self.params
        if self.dialect == PG:
            raw = psycopg2.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                                   dbname=p["dbname"])
            raw.autocommit = autocommit
            # returns JSON as text the same as SQL Server (NVARCHAR) — it is decoded explicitly in the program
            psycopg2.extras.register_default_json(raw, loads=str)
            psycopg2.extras.register_default_jsonb(raw, loads=str)
            return raw
        if self.dialect == MY:
            return pymysql.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                                   database=p["dbname"], autocommit=autocommit, charset="utf8mb4",
                                   init_command=MY_SESSION,
                                   # rowcount of UPDATE = found rows as on PG/SQL Server, not only changed ones
                                   # (UPDATE … otherwise INSERT would insert a duplicate with unchanged values)
                                   client_flag=pymysql.constants.CLIENT.FOUND_ROWS)
        return pymssql.connect(server=p["host"], port=str(p["port"]), user=p["user"], password=p["password"],
                               database=p["dbname"], autocommit=autocommit)

    def _take(self, deadline):
        """A free connection (connection, time returned), or (None, None) = a place for a new connection is reserved."""
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError("Database.close(): the connection pool is closed")
                if self._idle:
                    return self._idle.pop()
                if self._open < self.pool_size:
                    self._open += 1
                    self.opened += 1
                    return None, None
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Overloaded(f"all {self.pool_size} connections have been taken longer than "
                                     f"{self.pool_timeout} s (overloaded)")
                self._cond.wait(left)

    def _acquire(self):
        deadline = time.monotonic() + self.pool_timeout
        while True:
            raw, since = self._take(deadline)
            if raw is None:
                try:
                    return self.raw_connect()
                except BaseException as e:
                    self._release(None, broken=True)
                    if isinstance(e, (*_DRIVER_ERRORS, OSError)):
                        raise Unavailable(e) from e
                    raise
            if time.monotonic() - since < self.idle_check or self._alive(raw):
                return raw
            self._release(raw, broken=True)

    def _alive(self, raw):
        if log.isEnabledFor(logging.INFO):
            log.info("[%s] SELECT 1 | check of an idle connection", self.dialect)
        try:
            cur = raw.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            cur.close()
            raw.rollback()
            return True
        except Exception:  # noqa: BLE001 — any error = the connection is discarded
            return False

    def _clean(self, raw):
        """Rolls back a transaction in progress; False = the connection is broken."""
        try:
            raw.rollback()
            ok = not ((self.dialect == PG and raw.closed) or (self.dialect == MY and not raw.open))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:                       # the others probably dropped with it: each is checked before it is borrowed
            with self._cond:
                self._idle = [(r, float("-inf")) for r, _ in self._idle]
        return ok

    def _release(self, raw, broken):
        with self._cond:
            if raw is not None and not broken and not self._closed:
                self._idle.append((raw, time.monotonic()))
                raw = None
            else:
                self._open -= 1
            self._cond.notify()
        if raw is not None:
            _close_quietly(raw)

    def close(self):
        """Closes free connections; borrowed ones are closed when returned. A further borrowing ends with an error."""
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._cond.notify_all()
        for raw, _ in idle:
            _close_quietly(raw)

    @contextmanager
    def connect(self, autocommit=False):
        """A connection without autocommit — what is not committed with commit() is rolled back at the end."""
        if autocommit:
            raw = self.raw_connect(autocommit=True)
            try:
                yield Conn(raw, self.dialect, self.params["dbname"])
            finally:
                raw.close()
            return
        raw = self._acquire()
        conn = Conn(raw, self.dialect, self.params["dbname"])
        try:
            yield conn
        finally:
            self._release(raw, broken=conn.discarded or not self._clean(raw))

    @contextmanager
    def begin(self, snapshot=False):
        """One transaction: committed at the end of the block, rolled back on an exception.
        snapshot=True: all statements of the transaction read one state of the database (PG REPEATABLE READ, SQL Server
        SNAPSHOT — the database must have ALLOW_SNAPSHOT_ISOLATION ON). On SQL Server the level is a session setting
        and pymssql already has an open transaction: it is set, the empty transaction is committed (the next one starts in SNAPSHOT)
        and the connection is then not returned to the pool."""
        raw = self._acquire()
        conn = Conn(raw, self.dialect, self.params["dbname"])
        try:
            if snapshot:
                if self.dialect == PG:
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                elif self.dialect == MY:
                    # the level only for the next transaction; that one starts at once with one state of the database
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    conn.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
                else:
                    conn.discard()
                    conn.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
                    conn.commit()
            yield conn
            conn.commit()                       # an error at commit (serialization on PG) can be repeated too
        except BaseException:
            self._release(raw, broken=conn.discarded or not self._clean(raw))
            raise
        self._release(raw, broken=conn.discarded)


def _close_quietly(raw):
    try:
        raw.close()
    except Exception:  # noqa: BLE001 — a dropped connection is closed too
        pass
