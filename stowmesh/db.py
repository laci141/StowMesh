"""Priamy prístup k databáze — bez ORM a bez generovania SQL.

Čo je napísané v kóde, to ide do databázy. Oba ovládače (psycopg2, pymssql) používajú rovnaký zápis
parametrov %(meno)s, takže ten istý text príkazu funguje na PostgreSQL aj SQL Serveri; kde sa databázy
líšia (zámok, vrátenie id, čas), sú obe verzie napísané v kóde vedľa seba. Na SQL Serveri sa príkaz s parametrami
obalí do sp_executesql (skutočné parametre namiesto hodnôt vložených do textu — jeden plán pre všetky hodnoty).

MariaDB (PyMySQL, rovnaký zápis parametrov): schéma je tam databáza, preto sa „stowmesh.“ v texte príkazu nahradí
menom databázy, ku ktorej je spojenie (na hostingu ho určuje poskytovateľ). Čas sa ukladá v UTC (relácia má
time_zone +00:00): parameter s časovým pásmom sa prevedie na UTC, čas z výsledku dostane tzinfo UTC — ako na PG
a SQL Serveri. Relácia beží v READ COMMITTED (ako PG a SQL Server s READ_COMMITTED_SNAPSHOT).

STOWMESH_SQL_LOG=1 vypíše každý príkaz aj s parametrami na stderr (logger „stowmesh.sql“).

Spojenia sa neotvárajú pre každú transakciu nanovo: Database drží zásobník otvorených spojení (pool), connect()
a begin() si spojenie požičajú a na konci ho vrátia čisté (bez rozrobenej transakcie).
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
if os.environ.get("STOWMESH_SQL_LOG"):
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

psycopg2.extras.register_uuid()


class DatabaseError(Exception):
    """Chyba z databázy; pôvodná výnimka ovládača je v .orig (pgcode / číslo chyby SQL Servera)."""

    def __init__(self, orig):
        super().__init__(str(orig))
        self.orig = orig


class IntegrityError(DatabaseError):
    """Databáza odmietla zápis: cudzí kľúč, unikátnosť alebo CHECK."""


class Overloaded(Exception):
    """Všetky spojenia zásobníka boli obsadené dlhšie, ako dovoľuje pool_timeout."""


_INTEGRITY = (psycopg2.IntegrityError, pymssql.IntegrityError, pymysql.err.IntegrityError)
_DRIVER_ERRORS = (psycopg2.Error, pymssql.Error, pymysql.err.MySQLError)
# MariaDB: porušený CHECK (4025) PyMySQL nehlási ako IntegrityError — na PG a SQL Serveri je to porušené obmedzenie
_MY_INTEGRITY = (4025, 3819)


def _codes(err):
    """(kód PG, číslo chyby SQL Servera, číslo chyby MariaDB) — vyplnený je len ten z databázy, ktorá chybu hlásila."""
    o = getattr(err, "orig", None)
    args = getattr(o, "args", ())
    num = args[0] if args and isinstance(args[0], int) else None
    if isinstance(o, pymysql.err.MySQLError):
        return None, None, num
    return getattr(o, "pgcode", None), num, None


def is_retryable(err):
    """Z14 (N16): deadlock, chyba serializácie a porušenie unikátnosti (súbežné založenie riadku) —
    celá transakcia sa zopakuje v novej transakcii (PostgreSQL po chybe zruší celú transakciu, SQL Server iba príkaz)."""
    pg, ms, my = _codes(err)
    if pg is not None:
        return pg in ("40P01", "40001", "23505")
    if my is not None:
        return my in (1213, 1020, 1062)         # 1020 = riadok sa zmenil od prečítania (ako PG 40001)
    return ms in (1205, 3960, 2601, 2627)       # 3960 = konflikt pri SNAPSHOT (ako PG 40001)


def is_unique_violation(err):
    pg, ms, my = _codes(err)
    return pg == "23505" or ms in (2601, 2627) or my == 1062


# SQL Server: CHECK/cudzí kľúč, NULL, príliš dlhý text, pretečenie a prevod čísla či dátumu
_MS_DATA = (547, 515, 2628, 8152, 8115, 220, 232, 8114, 245, 241, 242, 517)
# MariaDB: NULL, príliš dlhý text, mimo rozsahu, zlá hodnota či dátum, orezané údaje, CHECK, cudzí kľúč, delenie nulou
_MY_DATA = (1048, 1406, 1264, 1690, 1366, 1292, 1265, 1411, 4025, 3819, 1451, 1452, 1216, 1217, 1365)


def is_data_error(err):
    """Trvalá chyba údajov (porušené obmedzenie, zlý typ, príliš dlhá hodnota) — opakovanie nepomôže.
    Porušenie unikátnosti sem nepatrí: môže byť súbeh (is_retryable)."""
    pg, ms, my = _codes(err)
    if pg is not None:
        return pg[:2] in ("22", "23") and pg != "23505"
    if my is not None:
        return my in _MY_DATA
    return ms in _MS_DATA


_PLACEHOLDER = re.compile(r"%\((\w+)\)s|%%")
MS_MAX_PARAMS = 2000


def _ms_type(v):
    """Typ parametra pre sp_executesql; None = hodnota ide do textu ako doteraz (NULL, bajty)."""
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
    """pymssql vkladá hodnoty parametrov priamo do textu príkazu, takže SQL Server dostáva zakaždým iný text,
    kompiluje nový plán a plnú pamäť plánov. Príkaz sa preto pošle cez sp_executesql so skutočnými parametrami:
    text a plán sú pre všetky hodnoty rovnaké a pevné hodnoty v texte (qty > 0) ostanú pevné, takže čiastočné
    indexy fungujú (na rozdiel od PARAMETERIZATION FORCED). Hodnoty sa uvádzajú tak, ako by ich uviedol pymssql."""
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
        # U17: SQL Server berie najviac 2 100 parametrov (dlhý zoznam IN) — hodnoty idú do textu ako pri pymssql
        return _PLACEHOLDER.sub(lambda m: "%" if m.group(1) is None else _quote(params[m.group(1)]), sql), None
    text = ("EXEC sp_executesql N'" + inner.replace("'", "''") + "', N'"
            + ", ".join(f"@{n} {t}" for n, t in decl.items()) + "', "
            + ", ".join(f"@{n} = {a}" for n, a in args.items()))
    return text, None


def _quote(v):
    # čas vlastným textom: pymssql pri UTC a bez tzinfo odreže mikrosekundy (aj posun) a z tzname() iného tzinfo
    # (napr. z pydantic) urobí zlý posun; parameter je DATETIMEOFFSET, čas bez tzinfo = UTC ako doteraz
    if isinstance(v, datetime.datetime):
        return "'" + v.isoformat(sep=" ") + "'"
    return _mssql.quote_simple_value(v).decode()


# relácia MariaDB: čas v UTC, prísne typy (chyba namiesto orezania), "x" = meno ako na PG a SQL Serveri, || = spojenie
# textu ako na PG, READ COMMITTED ako PG a SQL Server s READ_COMMITTED_SNAPSHOT
MY_SESSION = ("SET time_zone = '+00:00', sql_mode = 'ANSI_QUOTES,PIPES_AS_CONCAT,STRICT_ALL_TABLES,NO_ZERO_DATE,"
              "NO_ZERO_IN_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION', tx_isolation = 'READ-COMMITTED'")
_MY_SCHEMA = re.compile(r"\bstowmesh\.")
_UTC = datetime.timezone.utc


def _my_param(v):
    """PyMySQL zapíše čas bez ohľadu na tzinfo (ako miestny čas) — prevedie sa na UTC; čas bez tzinfo = UTC."""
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
_MY_UUID_LEN = 36 * 4          # typ UUID príde ako pevný text 36 znakov utf8mb4 (CHAR(36) v schéme nie je)


def _my_int(v):
    return v if v is None else int(v)


def _my_converters(description):
    """MariaDB: BOOLEAN je TINYINT(1) a UUID prichádza ako text — prevod na bool a uuid.UUID ako na PG a SQL Serveri.
    Vypočítaný stĺpec (CASE … THEN 1) je iný číselný typ a ostane číslom ako na PG. SUM celých čísel vráti DECIMAL
    bez desatinných miest (PG a SQL Server celé číslo) — schéma taký stĺpec nemá, preto ide na int."""
    return [_my_bool if d[1] == _MY_TINY and d[3] == 1 else _my_uuid if d[1] == _MY_CHAR and d[3] == _MY_UUID_LEN
            else _my_int if d[1] == _MY_DECIMAL and d[5] == 0 else _my_value for d in description]


def _my_text(sql, schema):
    return sql if schema == "stowmesh" else _MY_SCHEMA.sub(f"`{schema}`.", sql)


def my_statements(text):
    """Skript pre MariaDB po príkazoch: príkaz končí oddeľovačom na konci riadku (predvolene „;“), riadok
    DELIMITER xx oddeľovač zmení (telá triggerov) — rovnaký zápis ako pre klienta mariadb."""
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
    """Riadok výsledku: r["qty"] aj r.qty."""

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class Conn:
    """Jedno spojenie. execute/all/one/scalar posielajú text príkazu bez zmeny (SQL Server: v sp_executesql)."""

    def __init__(self, raw, dialect, schema="stowmesh"):
        self.raw = raw
        self.dialect = dialect
        self.schema = schema        # MariaDB: databáza, v ktorej sú tabuľky „stowmesh.“
        self.discarded = False

    def discard(self):
        """Na konci bloku spojenie zatvoriť, nevracať do zásobníka — volá ten, kto zmenil nastavenie relácie
        (napr. EXECUTE AS), ktoré by inak zostalo ďalšiemu používateľovi spojenia."""
        self.discarded = True

    def _run(self, sql, params, fetch):
        """Vykoná príkaz a prečíta výsledok. Chyby ovládača sa prekladajú aj pri čítaní výsledku — SQL Server
        ohlási deadlock (1205) často až vo fetchall, a bez prekladu by ho run() neopakoval."""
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
                # pymssql berie params=None ako jeden parameter s hodnotou NULL: '%d' v texte by prepísal na NULL
                cur.execute(sql)
            else:
                cur.execute(sql, params)
            return fetch(cur)
        except _INTEGRITY as e:
            raise IntegrityError(e) from e
        except _DRIVER_ERRORS as e:
            if self.dialect == MY and _codes(DatabaseError(e))[2] in _MY_INTEGRITY:
                raise IntegrityError(e) from e
            raise DatabaseError(e) from e
        finally:
            _close_quietly(cur)

    def _rows(self, cur):
        rows = cur.fetchall()
        if self.dialect == MY:
            conv = _my_converters(cur.description)
            rows = [tuple(f(v) for f, v in zip(conv, r)) for r in rows]
        return rows

    def execute(self, sql, params=None):
        """Príkaz bez výsledku; vráti počet zasiahnutých riadkov."""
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
        """Prvý stĺpec prvého riadku (prípadné ďalšie riadky sa dočítajú, aby spojenie ostalo čisté)."""
        def fetch(cur):
            rows = self._rows(cur)
            return rows[0][0] if rows else None
        return self._run(sql, params, fetch)

    def column(self, sql, params=None):
        return self._run(sql, params, lambda cur: [r[0] for r in self._rows(cur)])

    def script(self, text):
        """Viac príkazov naraz (inštalácia schémy). SQL Server: dávky oddelené riadkom GO; MariaDB: my_statements."""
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
            raise DatabaseError(e) from e

    def rollback(self):
        self.raw.rollback()


class Database:
    """Kam sa pripájať a zásobník otvorených spojení (pool) k tejto databáze.

    connect() a begin() si spojenie požičajú zo zásobníka a na konci ho vrátia čisté (rollback). Naraz je otvorených
    najviac pool_size spojení; keď sú všetky požičané, ďalšie čaká najviac pool_timeout sekúnd, potom Overloaded.
    Spojenie, ktoré sa po chybe nedá vrátiť späť (spadnuté spojenie), sa zahodí; spojenie nečinné dlhšie ako
    idle_check sekúnd sa pred požičaním overí príkazom SELECT 1. connect(autocommit=True) (správa databáz)
    otvorí samostatné spojenie mimo zásobníka.
    """

    def __init__(self, dialect, *, host, port, user, password, dbname, pool_size=20, pool_timeout=5.0,
                 idle_check=30.0):
        if dialect not in (PG, MS, MY):
            raise ValueError(dialect)
        self.dialect = dialect
        self.params = dict(host=host, port=int(port), user=user, password=password, dbname=dbname)
        self.pool_size, self.pool_timeout, self.idle_check = pool_size, pool_timeout, idle_check
        self.opened = 0          # koľko spojení zásobník doteraz otvoril
        self._idle = []          # voľné spojenia: (spojenie, čas vrátenia)
        self._open = 0           # otvorené spojenia zásobníka (voľné aj požičané)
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
            # JSON vráti ako text rovnako ako SQL Server (NVARCHAR) — dekóduje sa explicitne v programe
            psycopg2.extras.register_default_json(raw, loads=str)
            psycopg2.extras.register_default_jsonb(raw, loads=str)
            return raw
        if self.dialect == MY:
            return pymysql.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                                   database=p["dbname"], autocommit=autocommit, charset="utf8mb4",
                                   init_command=MY_SESSION,
                                   # rowcount UPDATE = nájdené riadky ako na PG/SQL Serveri, nie iba zmenené
                                   # (UPDATE … inak INSERT by pri nezmenených hodnotách vložil duplicitu)
                                   client_flag=pymysql.constants.CLIENT.FOUND_ROWS)
        return pymssql.connect(server=p["host"], port=str(p["port"]), user=p["user"], password=p["password"],
                               database=p["dbname"], autocommit=autocommit)

    def _take(self, deadline):
        """Voľné spojenie (spojenie, čas vrátenia), alebo (None, None) = miesto na nové spojenie je rezervované."""
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError("Database.close(): zásobník spojení je zatvorený")
                if self._idle:
                    return self._idle.pop()
                if self._open < self.pool_size:
                    self._open += 1
                    self.opened += 1
                    return None, None
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Overloaded(f"všetkých {self.pool_size} spojení je obsadených dlhšie ako "
                                     f"{self.pool_timeout} s (preťažené)")
                self._cond.wait(left)

    def _acquire(self):
        deadline = time.monotonic() + self.pool_timeout
        while True:
            raw, since = self._take(deadline)
            if raw is None:
                try:
                    return self.raw_connect()
                except BaseException:
                    self._release(None, broken=True)
                    raise
            if time.monotonic() - since < self.idle_check or self._alive(raw):
                return raw
            self._release(raw, broken=True)

    def _alive(self, raw):
        if log.isEnabledFor(logging.INFO):
            log.info("[%s] SELECT 1 | overenie nečinného spojenia", self.dialect)
        try:
            cur = raw.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            cur.close()
            raw.rollback()
            return True
        except Exception:  # noqa: BLE001 — akákoľvek chyba = spojenie sa zahodí
            return False

    def _clean(self, raw):
        """Vráti späť rozrobenú transakciu; False = spojenie je pokazené."""
        try:
            raw.rollback()
        except Exception:  # noqa: BLE001
            return False
        return not ((self.dialect == PG and raw.closed) or (self.dialect == MY and not raw.open))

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
        """Zatvorí voľné spojenia; požičané sa zatvoria pri vrátení. Ďalšie požičanie skončí chybou."""
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._cond.notify_all()
        for raw, _ in idle:
            _close_quietly(raw)

    @contextmanager
    def connect(self, autocommit=False):
        """Spojenie bez automatického potvrdenia — čo sa nepotvrdí cez commit(), na konci sa vráti späť."""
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
        """Jedna transakcia: potvrdí sa na konci bloku, pri výnimke sa vráti späť.
        snapshot=True: všetky príkazy transakcie čítajú jeden stav databázy (PG REPEATABLE READ, SQL Server
        SNAPSHOT — databáza musí mať ALLOW_SNAPSHOT_ISOLATION ON). Na SQL Serveri je úroveň nastavenie relácie
        a pymssql už má otvorenú transakciu: nastaví sa, prázdna transakcia sa potvrdí (ďalšia začne v SNAPSHOT)
        a spojenie sa potom nevráti do zásobníka."""
        raw = self._acquire()
        conn = Conn(raw, self.dialect, self.params["dbname"])
        try:
            if snapshot:
                if self.dialect == PG:
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                elif self.dialect == MY:
                    # úroveň iba pre nasledujúcu transakciu; tá hneď začne s jedným stavom databázy
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    conn.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
                else:
                    conn.discard()
                    conn.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
                    conn.commit()
            yield conn
            conn.commit()                       # chyba pri potvrdení (serializácia na PG) sa tiež dá zopakovať
        except BaseException:
            self._release(raw, broken=conn.discarded or not self._clean(raw))
            raise
        self._release(raw, broken=conn.discarded)


def _close_quietly(raw):
    try:
        raw.close()
    except Exception:  # noqa: BLE001 — zatvára sa aj spadnuté spojenie
        pass
